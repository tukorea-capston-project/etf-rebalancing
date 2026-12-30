""" "위주", "조금"처럼 숫자 없이 말한 비중을 숫자로 바꾼다. 설계는 docs/strategy-schema.md 숫자 없이 말한 비중.

숫자로 말한 비중을 먼저 지키고 남은 몫 안에서 정한다. 값은 config/policy.yaml의 sizes다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from app.portfolio.construction import EtfChoice, GroupChoice, WeightLimits
from app.portfolio.weights import largest_remainder
from app.strategy.config import SizePolicy
from app.strategy.schema import Area, AssetClass, Group, HoldingSource, Size, SlotSource


@dataclass
class Plan:
    """포트폴리오를 만들 재료. 조정하며 바꿔 간다."""

    cash: int
    asset_classes: dict[AssetClass, int]
    groups: list[GroupChoice]
    etfs: list[EtfChoice]


@dataclass(frozen=True)
class SaidSizes:
    etfs: Mapping[str, Size] = field(default_factory=dict)
    groups: Mapping[Group, Size] = field(default_factory=dict)
    classes: Mapping[AssetClass, Size] = field(default_factory=dict)
    main_areas: Sequence[Area] = ()  # "미국 주식 위주로". 모두 같은 자산군이다


@dataclass(frozen=True)
class SizeResult:
    done: list[tuple[Size, str | Group | AssetClass | Area]]  # 비중을 정한 대상
    unmet: bool = False  # "조금"이라고 했지만 나머지를 채울 ETF가 없다


@dataclass(eq=False)
class _Part:
    """담을 ETF 하나. code가 없으면 아직 고르지 않은 묶음이다."""

    group: Group
    percent: int | None
    size: Size | None
    code: str | None = None
    default: bool = False

    @property
    def asset_class(self) -> AssetClass:
        return self.group.asset_class


def apply_sizes(
    plan: Plan, said: SaidSizes, limits: WeightLimits, policy: SizePolicy
) -> SizeResult:
    """plan의 ETF, 묶음, 자산군에 비중을 채운다."""
    if not (said.etfs or said.groups or said.classes or said.main_areas):
        return SizeResult([])
    return _Sizing(plan, said, limits, policy).run()


class _Sizing:
    def __init__(
        self, plan: Plan, said: SaidSizes, limits: WeightLimits, policy: SizePolicy
    ) -> None:
        self.plan, self.said, self.limits, self.policy = plan, said, limits, policy
        fixed = {e.group for e in plan.etfs}
        self.parts = [
            _Part(
                e.group,
                e.percent,
                said.etfs.get(e.code) if e.percent is None else None,
                e.code,
            )
            for e in plan.etfs
        ] + [
            _Part(
                g.group,
                None,
                said.groups.get(g.group),
                default=g.source is SlotSource.DEFAULT,
            )
            for g in plan.groups
            if g.group not in fixed
        ]
        self.given = set(plan.asset_classes)  # 사용자가 숫자로 정한 자산군
        self.done: list[tuple[Size, str | Group | AssetClass | Area]] = []
        self.area_parts: list[_Part] = []  # "미국 주식 위주"의 비중을 받을 ETF

    def run(self) -> SizeResult:
        classes = {ac: s for ac, s in self.said.classes.items() if ac not in self.given}
        main_classes = [ac for ac, s in classes.items() if s is Size.MAIN]
        small_classes = [ac for ac, s in classes.items() if s is Size.SMALL]
        self._read_areas(main_classes)
        for p in self.parts:
            # 자산군에 한 말이 그 안의 ETF에 한 같은 말을 대신한다. "주식 위주로, 인도는 조금"의
            # 인도는 그대로 둔다
            if p.asset_class in small_classes or (
                p.asset_class in main_classes and p.size is Size.MAIN
            ):
                p.size = None
        mains = [p for p in self.parts if p.size is Size.MAIN]
        self._drop_defaults(main_classes, mains)

        self._give_small(small_classes)
        for ac in self.given:
            self._give_main([], [p for p in mains if p.asset_class is ac], ac)
        rest = [p for p in mains if p.asset_class not in self.given]
        self._give_main(main_classes, rest, None)
        unmet = self._release()
        self._write()
        return SizeResult(self.done, unmet)

    # --- 누구에게 줄지 ---

    def _read_areas(self, main_classes: list[AssetClass]) -> None:
        """ "미국 주식 위주"를 자산군 전체나 그 지역의 ETF로 바꾼다."""
        areas = self.said.main_areas
        if not areas or areas[0].asset_class is None:
            return
        ac = areas[0].asset_class
        free = [
            p
            for p in self.parts
            if p.asset_class is ac and p.percent is None and p.size is None
        ]
        inside = [p for p in free if self._in_area(p)]
        if ac in self.given or not inside:
            return
        self.area_parts = inside
        if len(inside) < len(free):
            for p in inside:
                p.size = Size.MAIN
        elif ac not in main_classes:
            # 비중을 정할 다른 지역이 없으면 자산군 비중으로 정하고 안에서는 HRP로 나눈다
            main_classes.append(ac)

    def _in_area(self, p: _Part) -> bool:
        return any(a.covers(p.group) for a in self.said.main_areas)

    def _drop_defaults(
        self, main_classes: Sequence[AssetClass], mains: Sequence[_Part]
    ) -> None:
        """ "채권 위주로 하고 S&P500 조금"이면, 말하지 않은 국내 주식이 S&P500보다 커지지 않게 뺀다."""
        big = {*main_classes, *(p.asset_class for p in mains)}
        if not big:
            return
        small = {p.asset_class for p in self.parts if p.size is Size.SMALL}
        gone = {
            p.group
            for p in self.parts
            if p.default and p.asset_class in small - big - self.given
        }
        self.parts = [p for p in self.parts if p.group not in gone]
        self.plan.groups = [g for g in self.plan.groups if g.group not in gone]

    # --- 얼마를 줄지 ---

    def _pool(self, scope: AssetClass | None) -> list[_Part]:
        """함께 몫을 나누는 ETF. scope가 None이면 비중을 정하지 않은 자산군 전체다."""
        if scope is not None:
            return [p for p in self.parts if p.asset_class is scope]
        return [p for p in self.parts if p.asset_class not in self.plan.asset_classes]

    def _room(self, scope: AssetClass | None) -> int:
        """그 몫에서 아직 정하지 않은 비중(%p)."""
        used = sum(p.percent or 0 for p in self._pool(scope))
        if scope is not None:
            return self.plan.asset_classes[scope] - used
        return 100 - self.plan.cash - sum(self.plan.asset_classes.values()) - used

    def _give_small(self, classes: Sequence[AssetClass]) -> None:
        for ac in classes:
            inside = sum(p.percent or 0 for p in self._pool(ac))
            percent = min(self.policy.small, self._room(None) + inside)
            if percent > inside and percent >= self.limits.min_pct:
                self.plan.asset_classes[ac] = percent
                self.done.append((Size.SMALL, ac))
        for p in self.parts:
            if p.size is not Size.SMALL:
                continue
            scope = p.asset_class if p.asset_class in self.given else None
            percent = min(self.policy.small, self._room(scope))
            if percent >= self.limits.min_pct:
                p.percent = percent

    def _give_main(
        self,
        classes: Sequence[AssetClass],
        parts: Sequence[_Part],
        scope: AssetClass | None,
    ) -> None:
        """말한 것들이 "위주"의 비중을 고르게 나눠 갖는다."""
        if not classes and not parts:
            return
        # 자산군은 그 안에서 아직 비중이 없는 ETF 수만큼 몫을 센다
        counts = {
            ac: sum(p.percent is None for p in self._pool(ac)) or 1 for ac in classes
        }
        others = [
            p
            for p in self._pool(scope)
            if p.percent is None and p not in parts and p.asset_class not in classes
        ]
        reserved = self.limits.min_pct * sum(not p.default for p in others)
        room = self._room(scope) - reserved
        units = sum(counts.values()) + len(parts)
        # "주식 위주로 하고 나스닥 20%"의 20%는 "위주"의 60%에 든다
        counted = sum(
            p.percent or 0
            for ac in classes
            for p in self._pool(ac)
            if p.size is not Size.SMALL
            and (ac in self.said.classes or self._in_area(p))
        )
        wanted = max(self.policy.main - counted, self.limits.min_pct * units)
        # 남은 몫을 채울 ETF가 없으면 "위주"가 모두 갖는다
        wanted = min(wanted, room) if others else room
        total = min(wanted, self.limits.max_pct * units)
        if total < self.limits.min_pct * units:
            return
        shares = largest_remainder({str(i): total / units for i in range(units)}, total)
        percents = iter(shares.values())
        for p in parts:
            p.percent = next(percents)
        for ac, count in counts.items():
            inside = sum(p.percent or 0 for p in self._pool(ac))
            share = sum(next(percents) for _ in range(count))
            self.plan.asset_classes[ac] = inside + share
            if ac in self.said.classes:
                self.done.append((Size.MAIN, ac))
        left = room - total
        if not others and left and scope is None:
            # ETF 하나의 최대 비중을 넘는 몫은 어디에 담을지 묻게 그 자산군에 얹는다
            ac = classes[0] if classes else parts[0].asset_class
            inside = sum(p.percent or 0 for p in self._pool(ac))
            now = self.plan.asset_classes.get(ac, inside)
            self.plan.asset_classes[ac] = now + left

    def _release(self) -> bool:
        """나머지를 채울 ETF가 없으면 "조금"을 풀어 합계 100%를 맞춘다."""
        unmet = False
        for scope in (None, *self.given):
            pool = self._pool(scope)
            sized = [p for p in pool if p.size is Size.SMALL]
            if self._room(scope) <= 0 or any(p.percent is None for p in pool):
                continue
            for p in sized:
                p.percent, unmet = None, True
            if scope is None and not sized:
                for size, ac in list(self.done):
                    if size is Size.SMALL and isinstance(ac, AssetClass):
                        del self.plan.asset_classes[ac]
                        self.done.remove((size, ac))
                        unmet = True
        return unmet

    # --- 옮겨 적기 ---

    def _write(self) -> None:
        by_code = {p.code: p for p in self.parts if p.code}
        by_group = {p.group: p for p in self.parts if not p.code}
        self.plan.etfs = [
            replace(e, percent=p.percent, source=HoldingSource.USER_WEIGHT)
            if (p := by_code[e.code]).size and p.percent is not None
            else e
            for e in self.plan.etfs
        ]
        self.plan.groups = [
            replace(g, percent=p.percent)
            if (p := by_group.get(g.group)) and p.size
            else g
            for g in self.plan.groups
        ]
        for p in self.parts:
            if p.size and p.percent is not None and p not in self.area_parts:
                self.done.append((p.size, p.code or p.group))
        if any(
            p.percent is not None or p.asset_class in self.plan.asset_classes
            for p in self.area_parts
        ):
            self.done += [(Size.MAIN, a) for a in self.said.main_areas]
