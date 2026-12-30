"""포트폴리오 생성: minimax로 종목을 고르고 HRP로 비중을 나눈다.

설계는 docs/strategy-schema.md 포트폴리오 생성. 전략을 만들 때(오늘)와 시작 비중을 다시 계산할 때
(운용 시작일, 백테스트 시작일)가 같은 함수를 쓰고, 기준일(`t`)만 다르다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from app.market_data.panel import PricePanel
from app.portfolio.hrp import correlation, hrp_weights
from app.portfolio.minimax import select_representatives
from app.portfolio.weights import fit_weights
from app.strategy.schema import AssetClass, Group, HoldingSource, SlotSource
from app.strategy.universe import Universe

WEEKS_PER_YEAR = 52


@dataclass(frozen=True)
class GroupChoice:
    """대표를 고를 묶음. percent가 있으면 비중은 고정하고 종목만 고른다."""

    group: Group
    source: SlotSource = SlotSource.DEFAULT
    percent: int | None = None


@dataclass(frozen=True)
class EtfChoice:
    """고정할 ETF. percent가 있으면 비중도 고정한다."""

    code: str
    group: Group
    percent: int | None = None
    source: HoldingSource = HoldingSource.USER_ETF


@dataclass(frozen=True)
class WeightLimits:
    min_pct: int = 5
    max_pct: int = 50
    max_etfs: int = 10


@dataclass(frozen=True)
class ConstructionRequest:
    groups: Sequence[GroupChoice]
    etfs: Sequence[EtfChoice] = ()
    cash_pct: int = 0
    asset_classes: Mapping[AssetClass, int] = field(default_factory=dict)
    limits: WeightLimits = WeightLimits()
    selection_weeks: int = 104


@dataclass(frozen=True)
class ConstructedHolding:
    code: str
    group: Group
    percent: int
    source: HoldingSource


@dataclass(frozen=True)
class ConstructionResult:
    holdings: list[ConstructedHolding]
    cash_pct: int
    candidates: dict[Group, list[str]]  # 같은 기초지수를 줄인 뒤의 후보
    max_correlation: tuple[float, str, str] | None
    hrp: dict[str, float]  # 제한을 적용하기 전 비중(전체 대비)
    volatility: dict[str, float]
    correlations: dict[tuple[str, str], float]
    dropped_groups: list[Group]  # 최소 비중을 맞추려고 뺀 기본 묶음
    dropped_etfs: list[str]  # 최대 종목 수를 맞추려고 뺀 ETF

    def weights(self) -> dict[str, float]:
        return {h.code: h.percent / 100 for h in self.holdings}


class ConstructionError(Exception):
    """포트폴리오를 만들 수 없다."""


class NoCandidateError(ConstructionError):
    def __init__(self, groups: Sequence[Group]) -> None:
        super().__init__(
            "선정 조건을 통과한 ETF가 없는 묶음: " + ", ".join(g.label for g in groups)
        )
        self.groups = list(groups)


class MaxWeightError(ConstructionError):
    """최대 비중 때문에 몫을 다 나눌 수 없다. 묶음을 더해야 한다(weight_infeasible)."""

    def __init__(self, scope: AssetClass | None, excess: int) -> None:
        name = scope or "전체"
        super().__init__(f"{name} 비중 중 {excess}%p를 담을 ETF가 없다")
        self.scope = scope
        self.excess = excess


class MinWeightError(ConstructionError):
    """최소 비중 때문에 나눌 수 없다. 묶음을 빼야 한다(weight_min_infeasible)."""

    def __init__(self, scope: AssetClass | None, codes: Sequence[str]) -> None:
        name = scope or "전체"
        super().__init__(
            f"{name}에 담을 ETF가 많아 최소 비중을 줄 수 없다: {list(codes)}"
        )
        self.scope = scope
        self.codes = list(codes)  # HRP 비중이 작은 순


def dedupe_same_index(
    panel: PricePanel, codes: Sequence[str], t: int, weeks: int
) -> list[str]:
    """같은 기초지수를 따르는 ETF는 보유 비용이 가장 작은 하나만 남긴다."""
    net_assets = panel.net_assets_on(t)
    by_index: dict[str, list[str]] = {}
    kept: list[str] = []
    for code in codes:
        index_name = panel.label(code, t)[1]
        if index_name is None:
            kept.append(code)
        else:
            by_index.setdefault(index_name, []).append(code)
    for same in by_index.values():
        kept.append(
            same[0]
            if len(same) == 1
            else min(
                same,
                key=lambda c: (
                    -round(panel.nav_return(c, t, weeks), 12),
                    -net_assets[panel.index[c]],
                    c,
                ),
            )
        )
    return sorted(kept)


def pick_representatives(
    panel: PricePanel,
    t: int,
    weeks: int,
    fixed: Sequence[str],
    candidates: Sequence[Sequence[str]],
) -> list[str]:
    """고정된 ETF를 두고, 묶음마다 후보에서 하나씩 minimax로 고른다."""
    codes = list(dict.fromkeys([*fixed, *(c for g in candidates for c in g)]))
    position = {c: i for i, c in enumerate(codes)}
    corr = correlation(panel.weekly_returns(codes, t, weeks))
    net_assets = np.nan_to_num(panel.net_assets_on(t))
    assets = [float(net_assets[panel.index[c]]) for c in codes]
    picked = select_representatives(
        corr,
        [position[c] for c in fixed],
        [[position[c] for c in g] for g in candidates],
        assets,
        codes,
    )
    return [codes[i] for i in picked]


@dataclass(frozen=True)
class _Item:
    code: str
    group: Group
    percent: int | None
    source: HoldingSource
    group_source: SlotSource


def construct(
    panel: PricePanel, universe: Universe, request: ConstructionRequest
) -> ConstructionResult:
    """기준일(universe.t)까지의 데이터로 포트폴리오를 만든다."""
    fixed_groups = {e.group for e in request.etfs}
    free = [
        g
        for g in dict.fromkeys(request.groups)
        if g.group not in fixed_groups
        # 몫이 없는 기본 묶음은 조용히 뺀다. 사용자가 말한 묶음은 남겨 MinWeightError로 알린다
        and (g.source is not SlotSource.DEFAULT or _has_budget(g.group, request))
    ]
    dropped_groups: list[Group] = []
    dropped_etfs: list[str] = []

    while True:
        items, candidates = _select(panel, universe, request, free)
        hrp = _raw_weights(panel, universe.t, request, items)
        if len(items) > request.limits.max_etfs:
            generated = [i for i in items if i.source is HoldingSource.GENERATED]
            if not generated:
                raise ConstructionError(
                    f"ETF는 최대 {request.limits.max_etfs}개까지 담을 수 있다"
                )
            smallest = min(generated, key=lambda i: (hrp[i.code], i.code))
            dropped_etfs.append(smallest.code)
            free = [g for g in free if g.group != smallest.group]
            continue
        try:
            percents = _fit(request, items, hrp)
        except MinWeightError as e:
            # 사용자가 말하지 않은 기본 묶음부터 빼서 맞춘다
            removable = [
                i
                for i in items
                if i.code in e.codes
                and i.source is HoldingSource.GENERATED
                and i.group_source is SlotSource.DEFAULT
            ]
            if not removable:
                raise
            smallest = min(removable, key=lambda i: (hrp[i.code], i.code))
            dropped_groups.append(smallest.group)
            free = [g for g in free if g.group != smallest.group]
            continue
        break

    codes = [i.code for i in items]
    returns = panel.weekly_returns(codes, universe.t, request.selection_weeks)
    corr = correlation(returns)
    pairs = {
        (codes[a], codes[b]): float(corr[a, b])
        for a in range(len(codes))
        for b in range(a + 1, len(codes))
    }
    top = max(pairs, key=lambda p: pairs[p]) if pairs else None
    volatility = returns.std(axis=0, ddof=1) * np.sqrt(WEEKS_PER_YEAR)
    return ConstructionResult(
        holdings=[
            ConstructedHolding(i.code, i.group, percents[i.code], i.source)
            for i in items
        ],
        cash_pct=100 - sum(percents.values()),
        candidates=candidates,
        max_correlation=(pairs[top], *top) if top else None,
        hrp=hrp,
        volatility={c: float(v) for c, v in zip(codes, volatility, strict=True)},
        correlations=pairs,
        dropped_groups=dropped_groups,
        dropped_etfs=dropped_etfs,
    )


def _has_budget(group: Group, request: ConstructionRequest) -> bool:
    """자산군 비중이 100%를 다 채웠으면, 말하지 않은 자산군의 묶음은 담지 않는다."""
    if group.asset_class in request.asset_classes:
        return request.asset_classes[group.asset_class] > 0
    return _open_budget(request) > 0


def _open_budget(request: ConstructionRequest) -> int:
    """사용자가 자산군 비중을 말하지 않은 자산군들에 남은 몫(%p)."""
    return 100 - request.cash_pct - sum(request.asset_classes.values())


def _select(
    panel: PricePanel,
    universe: Universe,
    request: ConstructionRequest,
    free: Sequence[GroupChoice],
) -> tuple[list[_Item], dict[Group, list[str]]]:
    fixed_codes = [e.code for e in request.etfs]
    candidates = {
        g.group: dedupe_same_index(
            panel,
            [c for c in universe.candidates.get(g.group, []) if c not in fixed_codes],
            universe.t,
            request.selection_weeks,
        )
        for g in free
    }
    empty = [g for g, codes in candidates.items() if not codes]
    if empty:
        raise NoCandidateError(empty)
    picked = pick_representatives(
        panel,
        universe.t,
        request.selection_weeks,
        fixed_codes,
        list(candidates.values()),
    )
    items = [
        _Item(e.code, e.group, e.percent, e.source, SlotSource.USER)
        for e in request.etfs
    ] + [
        _Item(
            code,
            g.group,
            g.percent,
            HoldingSource.GENERATED
            if g.percent is None
            else HoldingSource.GROUP_WEIGHT,
            g.source,
        )
        for g, code in zip(free, picked, strict=True)
    ]
    if not items:
        raise ConstructionError("담을 ETF가 하나도 없다")
    return items, candidates


def _pools(
    request: ConstructionRequest, items: Sequence[_Item]
) -> list[tuple[AssetClass | None, int, list[_Item]]]:
    """(자산군, 나눌 몫, 담을 ETF). 비중을 말하지 않은 자산군은 None 하나로 모은다."""
    pools: list[tuple[AssetClass | None, int, list[_Item]]] = [
        (ac, pct, [i for i in items if i.group.asset_class is ac])
        for ac, pct in request.asset_classes.items()
    ]
    others = [i for i in items if i.group.asset_class not in request.asset_classes]
    pools.append((None, _open_budget(request), others))
    return pools


def _raw_weights(
    panel: PricePanel, t: int, request: ConstructionRequest, items: Sequence[_Item]
) -> dict[str, float]:
    """제한을 적용하기 전 비중. 사용자가 비중을 정한 ETF는 그 비중이다."""
    result: dict[str, float] = {}
    for _, budget, members in _pools(request, items):
        given = {i.code: i.percent for i in members if i.percent is not None}
        rest = [i.code for i in members if i.percent is None]
        result |= {c: p / 100 for c, p in given.items()}
        if rest:
            share = (budget - sum(given.values())) / 100
            weights = hrp_weights(
                panel.weekly_returns(rest, t, request.selection_weeks)
            )
            result |= {c: share * float(w) for c, w in zip(rest, weights, strict=True)}
    return result


def _fit(
    request: ConstructionRequest, items: Sequence[_Item], hrp: Mapping[str, float]
) -> dict[str, int]:
    limits = request.limits
    result: dict[str, int] = {}
    for scope, budget, members in _pools(request, items):
        given = {i.code: i.percent for i in members if i.percent is not None}
        rest = [i.code for i in members if i.percent is None]
        left = budget - sum(given.values())
        if left < 0:
            raise ConstructionError(f"ETF 비중 합계가 {scope or '남은'} 비중을 넘는다")
        if len(rest) * limits.min_pct > left:
            raise MinWeightError(scope, sorted(rest, key=lambda c: (hrp[c], c)))
        if len(rest) * limits.max_pct < left:
            raise MaxWeightError(scope, left - len(rest) * limits.max_pct)
        result |= given
        if rest:
            # 몫이 0보다 크므로 비율만 쓰면 된다
            result |= fit_weights(
                {c: hrp[c] for c in rest},
                left,
                min_pct=limits.min_pct,
                max_pct=limits.max_pct,
            )
    return result
