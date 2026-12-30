"""초안의 규칙 확인과 포트폴리오 생성. 설계는 docs/strategy-schema.md 이슈 4단계, 포트폴리오 생성."""

from dataclasses import dataclass, replace

from app.core.messages import josa
from app.market_data.panel import PricePanel
from app.portfolio.construction import (
    ConstructionError,
    ConstructionRequest,
    ConstructionResult,
    EtfChoice,
    GroupChoice,
    MaxWeightError,
    MinWeightError,
    NoCandidateError,
    WeightLimits,
    construct,
    pick_representatives,
)
from app.portfolio.weights import largest_remainder
from app.strategy.config import Catalog, Choice, Policy
from app.strategy.confirm import confirm_text
from app.strategy.draft import (
    AskedQuestion,
    ConstructionView,
    Draft,
    DraftError,
    DraftHolding,
    DraftStatus,
    Issue,
    IssueLevel,
    RankedView,
    SizedView,
)
from app.strategy.ranking import RankedEtf, rank_etfs, ranking_text, value_text
from app.strategy.reader import Action
from app.strategy.schema import (
    RISK_ASSET_CLASSES,
    Area,
    AssetClass,
    Group,
    HoldingSource,
    RankScope,
    Size,
    SlotSource,
)
from app.strategy.sizes import Plan, SaidSizes, SizeResult, apply_sizes
from app.strategy.universe import Universe

# --- 규칙 확인과 생성 -------------------------------------------------------------


@dataclass
class _Work(Plan):
    """조정하며 바꿔 가는 값. 초안의 칸은 건드리지 않는다."""

    ranked: list[RankedEtf]


# 확인 단계의 질문 횟수에 세지 않는 질문
_BASIC_QUESTIONS = ("capital", "rebalance", "risk_level")


class _Ask(Exception):
    """사용자에게 물어야 진행할 수 있다."""

    def __init__(
        self, key: str, scope: str = "", choices: list[Choice] | None = None
    ) -> None:
        self.key, self.scope, self.choices = key, scope, choices


class DraftBuilder:
    """칸이 채워진 초안을 확인하고, 물을 것이 없으면 포트폴리오를 만든다."""

    def __init__(
        self, panel: PricePanel, universe: Universe, catalog: Catalog, policy: Policy
    ) -> None:
        self.panel = panel
        self.universe = universe
        self.catalog = catalog
        self.policy = policy
        limits = policy.construction.limits
        self.limits = WeightLimits(
            round(limits.min_weight_per_etf * 100),
            round(limits.max_weight_per_etf * 100),
            limits.max_etfs,
        )

    def advance(self, draft: Draft) -> None:
        """질문이 필요하면 질문을 만들고, 아니면 확인대기 상태로 만든다."""
        if draft.open_question:
            return
        draft.issues = [i for i in draft.issues if i.check_id == "out_of_scope"]
        draft.holdings, draft.construction, draft.confirm_text = [], None, None
        draft.sized = []
        draft.status = DraftStatus.ASKING
        try:
            # 필수 값부터 묻는다
            if draft.slots.capital_krw is None:
                raise _Ask("capital")
            if draft.slots.rebalance is None:
                raise _Ask("rebalance")
            risk = draft.slots.risk
            if risk and not self._answered(draft, "risk_level", risk.ref or ""):
                raise _Ask("risk_level", risk.ref or "")
            work = self._start(draft)
            self._check_weights(draft, work)
            sized = self._apply_sizes(draft, work)
            result = self._construct(draft, work)
        except _Ask as ask:
            self._add_question(draft, ask)
            return
        self._show(draft, work, result)
        self._show_sizes(draft, sized)
        self._warn(draft)
        draft.confirm_text = confirm_text(draft)
        draft.status = DraftStatus.READY

    # --- 질문 ---

    def _add_question(self, draft: Draft, ask: _Ask) -> None:
        template = self.catalog.questions[ask.key]
        draft.questions.append(
            AskedQuestion(
                question_id=f"q{len(draft.questions) + 1}",
                question_key=ask.key,
                scope=ask.scope,
                text=template.text,
                choices=template.choices if ask.choices is None else ask.choices,
            )
        )
        if ask.key not in _BASIC_QUESTIONS:
            draft.issues.append(
                Issue(check_id=ask.key, level=IssueLevel.ASK, message=template.text)
            )

    def _answered(self, draft: Draft, key: str, scope: str) -> bool:
        return any(
            (q.question_key, q.scope) == (key, scope) and q.answer is not None
            for q in draft.questions
        )

    def _answer(
        self, draft: Draft, key: str, scope: str, choices: list[Choice] | None = None
    ) -> str | None:
        """이미 받은 답. 없으면 묻고, 질문 횟수를 다 썼으면 None을 돌려준다."""
        for q in reversed(draft.questions):
            if (q.question_key, q.scope) == (key, scope) and q.answer is not None:
                return q.answer
        asked = sum(q.question_key not in _BASIC_QUESTIONS for q in draft.questions)
        if asked >= self.policy.dialog.max_question_rounds:
            return None
        raise _Ask(key, scope, choices)

    def _adjusted(self, draft: Draft, check_id: str, message: str) -> None:
        draft.issues.append(
            Issue(check_id=check_id, level=IssueLevel.ADJUST, message=message)
        )

    # --- 비중 확인 ---

    def _start(self, draft: Draft) -> _Work:
        slots = draft.slots
        etfs = [
            EtfChoice(
                e.etf_code,
                self.universe.group_of[e.etf_code],
                e.percent,
                HoldingSource.USER_ETF
                if e.percent is None
                else HoldingSource.USER_WEIGHT,
            )
            for e in slots.etfs
            if e.action is Action.INCLUDE and e.etf_code in self.universe
        ]
        groups = [g for g in slots.groups if g.action is Action.INCLUDE]
        ranked = self._rank(draft, {e.group for e in etfs})
        if slots.ranking and ranked:
            # 순위로 고른 ETF가 기본 묶음의 자리를 대신한다
            sector = slots.ranking.value.scope is RankScope.SECTOR
            groups = [
                g
                for g in groups
                if g.source is not SlotSource.DEFAULT
                or (sector and g.group.asset_class is not AssetClass.STOCK)
            ]
            etfs += [
                EtfChoice(r.code, r.group, None, HoldingSource.RANKED) for r in ranked
            ]
        return _Work(
            cash=slots.cash_percent.value,
            # "안정적으로, 채권은 조금"이면 성향의 답보다 "조금"을 따른다
            asset_classes={
                a.asset_class: a.percent
                for a in slots.asset_classes
                if a.percent is not None
                and not (
                    a.source is SlotSource.ANSWER
                    and any(
                        x.size and x.asset_class is a.asset_class
                        for x in slots.asset_classes
                    )
                )
            },
            groups=[GroupChoice(g.group, g.source) for g in groups],
            etfs=etfs,
            ranked=ranked,
        )

    def _rank(self, draft: Draft, taken: set[Group]) -> list[RankedEtf]:
        slot = draft.slots.ranking
        if slot is None:
            return []
        out = {
            self.universe.group_of.get(e.etf_code)
            for e in draft.slots.etfs
            if e.action is Action.EXCLUDE
        } | {g.group for g in draft.slots.groups if g.action is Action.EXCLUDE}
        skip = {
            g
            for g in self.universe.candidates
            if g in taken
            or g in out
            or any(a.covers(g) for a in draft.slots.excluded_areas)
        }
        ranked = rank_etfs(
            self.panel, self.universe, slot.value, self.policy.ranking, skip=skip
        )
        if not ranked:
            draft.issues.append(
                Issue(
                    check_id="ranking",
                    level=IssueLevel.BLOCK,
                    message="조건을 통과한 ETF가 없어 순위로 고르지 못했어요.",
                    quote=slot.quote,
                    ref=slot.ref,
                )
            )
        elif len(ranked) < slot.value.count:
            self._adjusted(
                draft,
                "ranking",
                f"서로 다른 묶음의 ETF가 {len(ranked)}개뿐이라 "
                f"{slot.value.count}개 대신 {len(ranked)}개를 골랐어요.",
            )
        return ranked

    def _check_weights(self, draft: Draft, work: _Work) -> None:
        name = self._name
        # 1. ETF 하나의 최소·최대 비중
        for i, e in enumerate(work.etfs):
            if e.percent is None:
                continue
            fitted = min(max(e.percent, self.limits.min_pct), self.limits.max_pct)
            if fitted != e.percent:
                over = e.percent > fitted
                self._adjusted(
                    draft,
                    "max_weight_per_etf" if over else "min_weight_per_etf",
                    f"{name(e.code)} {e.percent}% → {fitted}%. ETF 하나는 "
                    f"{self.limits.min_pct}~{self.limits.max_pct}%만 담을 수 있어요.",
                )
                work.etfs[i] = replace(e, percent=fitted)

        # 2. 자산군 비중과 ETF 비중의 충돌
        for ac, pct in list(work.asset_classes.items()):
            inside = [e for e in work.etfs if e.group.asset_class is ac and e.percent]
            total = sum(e.percent or 0 for e in inside)
            if total <= pct:
                continue
            answer = self._answer(draft, "weight_conflict", ac)
            if answer is None:
                answer = self._said_later(draft, ac, [e.code for e in inside])
            if answer == "ETF비중":
                work.asset_classes[ac] = total
                self._adjusted(
                    draft,
                    "weight_conflict",
                    f"{ac} 비중을 {pct}% → {total}%로 맞췄어요.",
                )
            else:
                self._scale_etfs(work, inside, pct)
                self._adjusted(
                    draft,
                    "weight_conflict",
                    f"{ac} ETF 비중 합계를 {total}% → {pct}%로 맞췄어요.",
                )

        # 3. 합계 100%
        self._fix_sum(draft, work)

    def _said_later(self, draft: Draft, ac: AssetClass, codes: list[str]) -> str:
        """질문을 다 쓰고도 정해지지 않으면 나중에 말한 값을 따른다."""

        def order(ref: str | None) -> int:
            return int(ref[1:]) if ref and ref[0] == "t" else 0

        by_class = max(
            (order(a.ref) for a in draft.slots.asset_classes if a.asset_class is ac),
            default=0,
        )
        by_etf = max(
            (order(e.ref) for e in draft.slots.etfs if e.etf_code in codes), default=0
        )
        return "자산군비중" if by_class > by_etf else "ETF비중"

    def _scale_etfs(self, work: _Work, inside: list[EtfChoice], total: int) -> None:
        now = sum(e.percent or 0 for e in inside)
        scaled = largest_remainder(
            {e.code: (e.percent or 0) * total / now for e in inside}, total
        )
        work.etfs = [
            replace(e, percent=scaled[e.code]) if e.code in scaled else e
            for e in work.etfs
        ]

    def _fix_sum(self, draft: Draft, work: _Work) -> None:
        """말한 비중의 합이 100%를 넘거나, 나머지를 채울 묶음이 없으면 비율대로 맞춘다."""
        free = [
            e
            for e in work.etfs
            if e.percent is not None and e.group.asset_class not in work.asset_classes
        ]
        parts: dict[str, float] = {
            f"자산군:{ac}": p for ac, p in work.asset_classes.items()
        }
        parts |= {f"ETF:{e.code}": float(e.percent or 0) for e in free}
        if work.cash:
            parts["현금"] = work.cash
        total = round(sum(parts.values()))
        fills = any(
            g.group.asset_class not in work.asset_classes for g in work.groups
        ) or any(
            e.percent is None and e.group.asset_class not in work.asset_classes
            for e in work.etfs
        )
        if total == 0 or total == 100 or (total < 100 and fills):
            return
        scaled = largest_remainder({k: v * 100 / total for k, v in parts.items()}, 100)
        for ac in list(work.asset_classes):
            new = scaled[f"자산군:{ac}"]
            inside = [e for e in work.etfs if e.group.asset_class is ac and e.percent]
            if inside:
                before = sum(e.percent or 0 for e in inside)
                self._scale_etfs(work, inside, min(round(before * 100 / total), new))
            work.asset_classes[ac] = new
        work.etfs = [
            replace(e, percent=scaled[f"ETF:{e.code}"]) if e in free else e
            for e in work.etfs
        ]
        work.cash = scaled.get("현금", 0)
        self._adjusted(
            draft,
            "weight_sum",
            f"말씀하신 비중의 합이 {total}%라, 비율을 유지하며 100%로 맞췄어요.",
        )

    def _apply_sizes(self, draft: Draft, work: _Work) -> SizeResult:
        """숫자로 말한 비중을 맞춘 뒤, 남은 몫에서 "위주"와 "조금"을 정한다."""
        slots = draft.slots
        result = apply_sizes(
            work,
            SaidSizes(
                etfs={e.etf_code: e.size for e in slots.etfs if e.size},
                groups={g.group: g.size for g in slots.groups if g.size},
                classes={a.asset_class: a.size for a in slots.asset_classes if a.size},
                main_areas=slots.main_areas,
            ),
            self.limits,
            self.policy.sizes,
        )
        if result.unmet:
            self._adjusted(
                draft,
                "size",
                "“조금”이라고 하셨지만 나머지를 채울 ETF가 없어, 남은 비중을 나눠 담았어요.",
            )
        return result

    # --- 생성 ---

    def _construct(self, draft: Draft, work: _Work) -> ConstructionResult:
        excluded = {e.etf_code for e in draft.slots.etfs if e.action is Action.EXCLUDE}
        # 빼 달라고 한 범위에서도 콕 집어 담아 달라고 한 묶음은 남긴다. 현금성은 남는 몫을 둘 곳이다
        kept = {g.group for g in work.groups} | {e.group for e in work.etfs}
        areas = draft.slots.excluded_areas
        universe = replace(
            self.universe,
            candidates={
                g: [c for c in codes if c not in excluded]
                for g, codes in self.universe.candidates.items()
                if g in kept
                or g.asset_class is AssetClass.CASH_LIKE
                or not any(a.covers(g) for a in areas)
            },
        )
        # 묶음을 하나씩 더하거나 빼며 다시 만든다. 묶음 수만큼이면 반드시 끝난다
        for _ in range(40):
            request = ConstructionRequest(
                groups=work.groups,
                etfs=work.etfs,
                cash_pct=work.cash,
                asset_classes=work.asset_classes,
                limits=self.limits,
                selection_weeks=self.policy.construction.selection_weeks,
            )
            try:
                result = construct(self.panel, universe, request)
            except NoCandidateError as e:
                self._drop_empty_groups(draft, work, e)
            except MaxWeightError as e:
                self._add_group(draft, work, universe, e)
            except MinWeightError as e:
                self._remove_group(draft, work, universe, e)
            except ConstructionError as e:
                raise DraftError(str(e)) from e
            else:
                for g in result.dropped_groups:
                    self._adjusted(
                        draft,
                        "min_weight_per_etf",
                        f"ETF마다 최소 {self.limits.min_pct}%를 담으려고 {g.label} 묶음을 뺐어요.",
                    )
                for code in result.dropped_etfs:
                    self._adjusted(
                        draft,
                        "max_etfs",
                        f"ETF는 최대 {self.limits.max_etfs}개라 {josa(self._name(code), '을를')} 뺐어요.",
                    )
                return result
        raise DraftError("비중 조건을 모두 맞추는 포트폴리오를 만들지 못했습니다.")

    def _drop_empty_groups(
        self, draft: Draft, work: _Work, e: NoCandidateError
    ) -> None:
        for g in e.groups:
            draft.issues.append(
                Issue(
                    check_id="no_candidate",
                    level=IssueLevel.BLOCK,
                    message=f"{g.label} 묶음에는 지금 조건을 통과한 ETF가 없어 뺐어요.",
                )
            )
        work.groups = [g for g in work.groups if g.group not in e.groups]

    def _add_group(
        self, draft: Draft, work: _Work, universe: Universe, e: MaxWeightError
    ) -> None:
        """최대 비중을 넘는 몫을 받을 묶음을 더한다."""
        same = self._same_class_group(work, universe, e.scope)
        choices = [
            c
            for c in self.catalog.questions["weight_infeasible"].choices
            if same or c.value != "같은자산군묶음추가"
        ]
        answer = self._answer(draft, "weight_infeasible", e.scope or "", choices)
        if answer == "같은자산군묶음추가" and same:
            work.groups.append(GroupChoice(same, SlotSource.ANSWER))
            self._adjusted(draft, "weight_infeasible", f"{same.label} 묶음을 더했어요.")
            return
        cash_like = self.policy.construction.cash_like_group
        present = {g.group for g in work.groups} | {x.group for x in work.etfs}
        if cash_like in present and e.scope is None:
            raise DraftError(
                f"{e.excess}%p를 담을 묶음이 없습니다. 담을 ETF나 현금 비중을 더 알려 주세요."
            )
        if cash_like not in present:
            work.groups.append(GroupChoice(cash_like, SlotSource.ANSWER))
        if e.scope is not None:
            # 자산군 비중 중 담지 못한 몫만 현금성으로 옮긴다
            work.asset_classes[e.scope] -= e.excess
            moved = work.asset_classes.get(AssetClass.CASH_LIKE, 0) + e.excess
            work.asset_classes[AssetClass.CASH_LIKE] = moved
        self._adjusted(
            draft,
            "weight_infeasible",
            f"담지 못한 {e.excess}%p를 {cash_like.label} 묶음에 나눴어요.",
        )

    def _same_class_group(
        self, work: _Work, universe: Universe, scope: AssetClass | None
    ) -> Group | None:
        """같은 자산군의 다른 묶음 중, 지금 구성과 가장 덜 비슷하게 움직이는 ETF의 묶음."""
        present = {g.group for g in work.groups} | {e.group for e in work.etfs}
        classes = {scope} if scope else {g.asset_class for g in present}
        options = [
            c
            for g, codes in universe.candidates.items()
            if g.asset_class in classes and g not in present
            for c in codes
        ]
        if not options:
            return None
        picked = pick_representatives(
            self.panel,
            universe.t,
            self.policy.construction.selection_weeks,
            [e.code for e in work.etfs],
            [options],
        )
        return universe.group_of[picked[0]]

    def _remove_group(
        self, draft: Draft, work: _Work, universe: Universe, e: MinWeightError
    ) -> None:
        """사용자가 말한 묶음만으로도 최소 비중을 맞출 수 없을 때 뺄 묶음을 묻는다."""
        choices = [
            Choice(label=f"{self._name(c)} ({universe.group_of[c].label})", value=c)
            for c in e.codes
        ]
        # 하나를 빼도 모자라면 남은 ETF로 다시 묻는다
        scope = ",".join(sorted(e.codes))
        code = (
            self._answer(draft, "weight_min_infeasible", scope, choices) or e.codes[0]
        )
        group = universe.group_of[code]
        work.etfs = [x for x in work.etfs if x.code != code]
        work.groups = [g for g in work.groups if g.group != group]
        self._adjusted(
            draft, "weight_min_infeasible", f"{josa(self._name(code), '을를')} 뺐어요."
        )

    # --- 마무리 ---

    def _name(self, code: str) -> str:
        return self.panel.label(code, self.universe.t)[0]

    def _show(self, draft: Draft, work: _Work, result: ConstructionResult) -> None:
        draft.holdings = [
            DraftHolding(
                etf_code=h.code,
                name=self._name(h.code),
                group=h.group,
                percent=h.percent,
                source=h.source,
            )
            for h in result.holdings
        ]
        draft.cash_percent = result.cash_pct
        draft.asset_classes = dict(work.asset_classes)
        top = result.max_correlation
        draft.construction = ConstructionView(
            as_of=self.panel.days[self.universe.t],
            candidates={g.label: codes for g, codes in result.candidates.items()},
            max_correlation=top[0] if top else None,
            max_pair=(top[1], top[2]) if top else None,
            hrp=result.hrp,
            volatility=result.volatility,
            correlations=[(a, b, v) for (a, b), v in result.correlations.items()],
        )
        ranking = draft.slots.ranking
        if ranking and work.ranked:
            draft.construction.ranking_text = ranking_text(
                ranking.value.model_copy(update={"count": len(work.ranked)}),
                self.policy.ranking,
            )
            draft.construction.ranked = [
                RankedView(etf_code=r.code, value=value_text(ranking.value, r.value))
                for r in work.ranked
            ]

    def _show_sizes(self, draft: Draft, result: SizeResult) -> None:
        """ "위주", "조금"을 몇 %로 정했는지 확인 문장에 보인다."""
        small = {t for size, t in result.done if size is Size.SMALL}
        for size, target in result.done:
            if isinstance(target, AssetClass | Area):
                name = target.label if isinstance(target, Area) else target.value
                area = target if isinstance(target, Area) else Area(asset_class=target)
                # "해외 주식 위주로, 인도는 조금"의 인도는 따로 말한다
                held = [
                    h
                    for h in draft.holdings
                    if area.covers(h.group)
                    and (size is Size.SMALL or not {h.etf_code, h.group} & small)
                ]
            else:
                held = [h for h in draft.holdings if target in (h.etf_code, h.group)]
                name = held[0].name if held else ""
            if held:
                percent = sum(h.percent for h in held)
                draft.sized.append(SizedView(size=size, name=name, percent=percent))

    def _warn(self, draft: Draft) -> None:
        rule = self.policy.checks.horizon_risk
        months = draft.slots.horizon_months
        risk = sum(
            h.percent
            for h in draft.holdings
            if h.group.asset_class in RISK_ASSET_CLASSES
        )
        if (
            months
            and months.value < rule.horizon_months_under
            and risk > rule.risk_asset_over * 100
        ):
            draft.issues.append(
                Issue(
                    check_id="horizon_risk",
                    level=IssueLevel.WARN,
                    message=(
                        f"위험자산이 {risk}%인 구성은 3년 안에 쓸 돈이라면 "
                        "손실 상태로 찾아야 할 수 있어요."
                    ),
                    quote=months.quote,
                    ref=months.ref,
                )
            )
        by_group: dict[Group, list[str]] = {}
        for h in draft.holdings:
            by_group.setdefault(h.group, []).append(h.name)
        for names in by_group.values():
            if len(names) > 1:
                draft.issues.append(
                    Issue(
                        check_id="same_group",
                        level=IssueLevel.WARN,
                        message=(
                            f"{josa(', '.join(names), '은는')} 같은 묶음이라 거의 같이 움직여서 "
                            "나눠 담는 효과가 작아요."
                        ),
                    )
                )
