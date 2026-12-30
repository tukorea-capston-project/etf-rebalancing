"""초안의 확인 문장과 확정. 설계는 docs/strategy-schema.md 확정, 승인, 버전 관리."""

from datetime import datetime

from app.core.messages import josa
from app.strategy.draft import Draft, DraftError, DraftStatus
from app.strategy.reader import Action
from app.strategy.schema import (
    Amounts,
    AssetClassWeight,
    BandRebalance,
    CashWeight,
    Cycle,
    Holding,
    HoldingSource,
    Limits,
    MixedRebalance,
    Origin,
    Profile,
    RebalanceRule,
    Rules,
    Size,
    Strategy,
)

DEFAULT_CONTRIBUTION_DAY = (
    1  # 적립 금액만 말하면 매월 1일로 둔다(확인 문장에 보여 준다)
)


def rebalance_text(rule: RebalanceRule) -> str:
    band = rule.band
    width = f"{band.abs * 100:g}%p·{band.rel * 100:g}%" if band else ""
    if isinstance(rule, BandRebalance):
        return f"비중이 {width} 넘게 틀어지면 되돌려요"
    when = (
        f"매월 {rule.day}일"
        if rule.cycle is Cycle.MONTH
        else f"{rule.start_month}월부터 {rule.cycle}마다 {rule.day}일"
    )
    if isinstance(rule, MixedRebalance):
        return f"{when}에 확인해서 {width} 넘게 틀어졌으면 되돌려요"
    return f"{when}에 원래 비중으로 되돌려요"


def confirm_text(draft: Draft) -> str:
    """이해한 내용을 문장으로 만든다. 숫자가 틀리지 않게 LLM을 쓰지 않는다.

    조정과 경고는 `issues`에 근거와 함께 있으므로 되풀이하지 않는다.
    """
    slots = draft.slots
    assert slots.capital_krw and slots.rebalance
    intro = [f"{slots.capital_krw.value:,}원"]
    if slots.goal:
        intro.insert(0, slots.goal.value)
    if slots.horizon_months:
        intro.insert(0, f"{slots.horizon_months.value}개월 뒤")
    parts = [f"{', '.join(intro)}으로 이해했어요."]

    told = {s.name for s in draft.sized}  # "위주", "조금"을 설명하며 말한 ETF

    def describe(source: HoldingSource) -> str:
        return ", ".join(
            f"{h.name} {h.percent}%"
            for h in draft.holdings
            if h.source is source and h.name not in told
        )

    said = [describe(HoldingSource.USER_WEIGHT), describe(HoldingSource.USER_ETF)]
    sized = [
        f"“{size}”{josa(size, '은는')[len(size) :]} "
        + ", ".join(f"{s.name} {s.percent}%" for s in draft.sized if s.size is size)
        for size in Size
        if any(s.size is size for s in draft.sized)
    ]
    if sized:
        parts.append(
            f"{', '.join(sized)}로 잡았어요. 다르게 원하시면 숫자로 말씀해 주세요."
        )
    if any(said):
        parts.append(f"말씀하신 ETF는 {', '.join(x for x in said if x)}예요.")
    ranked = describe(HoldingSource.RANKED)
    if ranked and draft.construction:
        parts.append(f"{draft.construction.ranking_text}를 골랐어요: {ranked}.")
    made = [describe(HoldingSource.GROUP_WEIGHT), describe(HoldingSource.GENERATED)]
    if any(made):
        only = all(h.source is HoldingSource.GENERATED for h in draft.holdings)
        rest = "" if only else "나머지는 "
        parts.append(
            f"{rest}서로 덜 비슷하게 움직이는 ETF로 골랐어요: {', '.join(x for x in made if x)}."
        )
    if draft.cash_percent:
        parts.append(f"현금은 {draft.cash_percent}%로 둬요.")
    if slots.monthly_contribution_krw:
        day = slots.monthly_contribution_day
        parts.append(
            f"매달 {day.value if day else DEFAULT_CONTRIBUTION_DAY}일에 "
            f"{slots.monthly_contribution_krw.value:,}원씩 더 넣어요."
        )
    parts.append(rebalance_text(slots.rebalance.value) + ".")
    return " ".join(parts)


def confirm(draft: Draft, *, portfolio_id: str, name: str, now: datetime) -> Strategy:
    """사용자가 확인하면 전략 버전을 만든다."""
    slots = draft.slots
    if (
        draft.status is not DraftStatus.READY
        or not slots.capital_krw
        or not slots.rebalance
    ):
        raise DraftError("아직 확인할 수 있는 상태가 아닙니다.")
    monthly = slots.monthly_contribution_krw
    day = slots.monthly_contribution_day
    strategy = Strategy(
        portfolio_id=portfolio_id,
        name=name,
        revision=1,
        origin=Origin(type="생성", draft_id=draft.draft_id),
        catalog_version=draft.catalog_version,
        policy_version=draft.policy_version,
        created_at=now,
        profile=Profile(
            goal=slots.goal.value if slots.goal else None,
            horizon_months=slots.horizon_months.value if slots.horizon_months else None,
        ),
        amounts=Amounts(
            capital_krw=slots.capital_krw.value,
            monthly_contribution_krw=monthly.value if monthly else None,
            monthly_contribution_day=(day.value if day else DEFAULT_CONTRIBUTION_DAY)
            if monthly
            else None,
        ),
        cash=CashWeight(
            base=draft.cash_percent / 100, source=slots.cash_percent.source
        ),
        asset_classes=[
            AssetClassWeight(asset_class=ac, weight=p / 100)
            for ac, p in draft.asset_classes.items()
        ],
        holdings=[
            Holding(
                etf_code=h.etf_code,
                group=h.group,
                source=h.source,
                base=h.percent / 100,
            )
            for h in draft.holdings
        ],
        ranking=slots.ranking.value
        if slots.ranking
        and any(h.source is HoldingSource.RANKED for h in draft.holdings)
        else None,
        excluded=[e.etf_code for e in slots.etfs if e.action is Action.EXCLUDE],
        excluded_areas=slots.excluded_areas,
        rules=Rules(rebalance=slots.rebalance.value, limits=Limits()),
    )
    draft.status = DraftStatus.CONFIRMED
    return strategy
