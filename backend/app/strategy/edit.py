"""초안의 칸 채우기: 해석한 말과 질문의 답을 칸에 옮긴다. 설계는 docs/strategy-schema.md."""

from collections.abc import Mapping
from dataclasses import dataclass

from app.core.messages import josa
from app.market_data.panel import PricePanel
from app.strategy.config import Catalog, Policy, normalize
from app.strategy.draft import (
    AssetClassSlot,
    Draft,
    DraftError,
    EtfSlot,
    GroupSlot,
    Issue,
    IssueLevel,
    Slot,
    Slots,
    Turn,
)
from app.strategy.numbers import parse_krw
from app.strategy.parsed import (
    OutOfScopeReason,
    ParsedSlots,
    ParseResult,
    Said,
    SaidAssetClass,
    SaidEtf,
)
from app.strategy.ranking import in_scope
from app.strategy.reader import Action
from app.strategy.schema import (
    SLOT_AXES,
    Area,
    AssetClass,
    Band,
    BandRebalance,
    Cycle,
    CycleRebalance,
    Group,
    MixedRebalance,
    RebalanceRule,
    Region,
    Sector,
    Size,
    SlotSource,
)
from app.strategy.universe import Universe

# --- ETF 찾기 -----------------------------------------------------------------


@dataclass(frozen=True)
class EtfDirectory:
    """별칭과 종목명으로 ETF를 찾는다."""

    names: Mapping[str, str]  # 종목코드 → 오늘의 종목명
    aliases: Mapping[str, list[str]]

    @classmethod
    def from_panel(cls, panel: PricePanel, t: int, catalog: Catalog) -> "EtfDirectory":
        return cls({c: panel.label(c, t)[0] for c in panel.codes}, catalog.aliases)

    def find(self, said: str) -> str | None:
        """정확히 같은 별칭·종목명 → 말 속의 가장 긴 별칭 → 그 말이 든 종목명이 하나뿐일 때."""
        key = normalize(said)
        if not key:
            return None
        words = {normalize(w): c for c, ws in self.aliases.items() for w in ws}
        full = {normalize(n): c for c, n in self.names.items()}
        if key in words or key in full:
            return words.get(key) or full[key]
        # "금", "은" 같은 한 글자 별칭은 다른 말("금리")에 섞이므로 정확히 같을 때만 쓴다
        inside = [w for w in words if len(w) >= 2 and w in key]
        if inside:
            return words[max(inside, key=len)]
        partial = [c for n, c in full.items() if key in n]
        return partial[0] if len(partial) == 1 else None


# --- 칸 채우기 -----------------------------------------------------------------


def new_draft(draft_id: str, catalog: Catalog, policy: Policy) -> Draft:
    return Draft(
        draft_id=draft_id,
        catalog_version=catalog.version,
        policy_version=policy.version,
        slots=Slots(
            cash_percent=Slot(
                value=round(policy.defaults.cash * 100), source=SlotSource.DEFAULT
            ),
            groups=[GroupSlot(group=g) for g in policy.construction.default_groups],
        ),
    )


OUT_OF_SCOPE_TEXT = {
    OutOfScopeReason.STOCK: "개별 회사 주식은 담을 수 없어요. 국내에 상장된 ETF만 담아요.",
    OutOfScopeReason.CRYPTO: "가상자산은 담을 수 없어요. 국내에 상장된 ETF만 담아요.",
    OutOfScopeReason.LEVERAGE: "레버리지·인버스 ETF는 오래 들고 있기에 맞지 않아 담지 않아요.",
    OutOfScopeReason.FORECAST: "가격이나 환율이 어떻게 될지는 예측하지 않아요.",
    OutOfScopeReason.OUTSIDE_ETF: "여기에 맞는 ETF를 찾지 못해 담지 않았어요.",
    OutOfScopeReason.OTHER: "아직 지원하지 않는 요청이라 반영하지 못했어요.",
}

# 자산군만 말했을 때("원자재도 넣어줘") 담는 묶음
_CLASS_GROUP = {
    AssetClass.STOCK: (Region.KOREA, Sector.MARKET),
    AssetClass.BOND: (Region.KOREA, Sector.TREASURY),
    AssetClass.CASH_LIKE: (Region.KOREA, Sector.MONEY_MARKET),
    AssetClass.CURRENCY: (None, None),
    AssetClass.COMMODITY: (None, Sector.GOLD),
    AssetClass.REIT: (Region.KOREA, None),
}


def _include_class(slots: Slots, ac: AssetClass, quote: str, ref: str) -> None:
    """빼 둔 그 자산군의 묶음을 되살리고, 없으면 대표 묶음을 더한다."""
    mine = [g for g in slots.groups if g.group.asset_class is ac]
    for g in mine:
        g.action, g.source, g.quote, g.ref = (
            Action.INCLUDE,
            SlotSource.USER,
            quote,
            ref,
        )
    if not mine:
        region, sector = _CLASS_GROUP[ac]
        group = Group(asset_class=ac, region=region, sector=sector)
        slots.groups.append(
            GroupSlot(group=group, source=SlotSource.USER, quote=quote, ref=ref)
        )


def _keep_only(slots: Slots, said: ParsedSlots) -> None:
    """ "반도체랑 은행만"이면 기본 묶음과 앞에서 담은 것을 모두 뺀다."""
    kept = {a.asset_class for a in said.asset_classes if a.action is Action.INCLUDE}
    _clear_risk(slots)
    slots.groups = [
        g
        for g in slots.groups
        if g.action is Action.EXCLUDE or g.group.asset_class in kept
    ]
    slots.etfs = [e for e in slots.etfs if e.action is Action.EXCLUDE]
    slots.asset_classes, slots.main_areas = [], []
    slots.ranking = None


def _exclude_area(slots: Slots, area: Area, universe: Universe) -> None:
    """그 범위의 묶음과, 앞에서 담아 달라고 한 ETF를 뺀다."""
    slots.excluded_areas = [a for a in slots.excluded_areas if a != area] + [area]
    for g in slots.groups:
        if area.covers(g.group):
            g.action, g.source = Action.EXCLUDE, SlotSource.USER
    slots.etfs = [
        e
        for e in slots.etfs
        if e.action is Action.EXCLUDE
        or e.etf_code not in universe
        or not area.covers(universe.group_of[e.etf_code])
    ]
    ranking = slots.ranking.value if slots.ranking else None
    # 순위로 고를 후보가 하나도 남지 않으면 순위도 쓰지 않는다. "국내 채권"을 빼도 국내 섹터는 남는다
    if ranking and not any(
        in_scope(g, ranking) and not any(x.covers(g) for x in slots.excluded_areas)
        for g in universe.candidates
    ):
        slots.ranking = None


def _keep_area(slots: Slots, area: Area, quote: str, ref: str) -> None:
    """ "국내 주식만"이면 그 범위의 묶음만 두고, 같은 자산군의 다른 지역은 뺀다."""
    ac = area.asset_class or AssetClass.STOCK
    _clear_risk(slots)
    slots.ranking, slots.asset_classes, slots.main_areas = None, [], []
    slots.etfs = [e for e in slots.etfs if e.action is Action.EXCLUDE]
    region = Region.US if area.region is Region.OVERSEAS else area.region
    group = Group(asset_class=ac, region=region, sector=_CLASS_GROUP[ac][1])
    slots.groups = [
        GroupSlot(group=group, source=SlotSource.USER, quote=quote, ref=ref)
    ]
    slots.excluded_areas = [
        Area(asset_class=ac, region=r)
        for r in SLOT_AXES[ac][0] or ()
        if not area.covers(Group(asset_class=ac, region=r, sector=group.sector))
    ]


def _favor_areas(slots: Slots, said: list[Said[Area]], ref: str) -> None:
    """ "해외 주식 위주"면 그 자산군의 다른 지역은 뺀다. 비중은 sizes.py가 정한다."""
    ac = said[0].value.asset_class or AssetClass.STOCK
    areas = [Area(asset_class=ac, region=s.value.region) for s in said]
    slots.main_areas = areas
    sector = _CLASS_GROUP[ac][1]
    # 앞에서 "미국 주식 빼줘"라고 했더라도 나중에 한 말을 따른다
    slots.excluded_areas = [
        a for a in slots.excluded_areas if a.asset_class not in (ac, None)
    ]
    for area, item in zip(areas, said, strict=True):
        region = Region.US if area.region is Region.OVERSEAS else area.region
        group = Group(asset_class=ac, region=region, sector=sector)
        slots.groups = [g for g in slots.groups if g.group != group]
        slots.groups.append(
            GroupSlot(group=group, source=SlotSource.USER, quote=item.quote, ref=ref)
        )
    for region in SLOT_AXES[ac][0] or ():
        group = Group(asset_class=ac, region=region, sector=sector)
        if not any(a.covers(group) for a in areas):
            slots.excluded_areas.append(Area(asset_class=ac, region=region))
            slots.groups = [g for g in slots.groups if g.group != group]


def _set_class_size(
    slots: Slots, ac: AssetClass, size: Size, quote: str, ref: str
) -> None:
    slots.asset_classes = [a for a in slots.asset_classes if a.asset_class is not ac]
    slots.asset_classes.append(
        AssetClassSlot(
            asset_class=ac,
            percent=None,
            size=size,
            source=SlotSource.USER,
            quote=quote,
            ref=ref,
        )
    )


def _clear_main(slots: Slots) -> None:
    """ "위주"를 새로 말하면 앞에서 말한 "위주"는 쓰지 않는다."""
    slots.main_areas = []
    slots.asset_classes = [a for a in slots.asset_classes if a.size is not Size.MAIN]
    for x in [*slots.etfs, *slots.groups]:
        if x.size is Size.MAIN:
            x.size = None


def _clear_risk(slots: Slots) -> None:
    slots.risk = None
    slots.asset_classes = [
        a for a in slots.asset_classes if a.source is not SlotSource.ANSWER
    ]
    slots.groups = [g for g in slots.groups if g.source is not SlotSource.ANSWER]


def apply_message(
    draft: Draft,
    text: str,
    parsed: ParseResult,
    directory: EtfDirectory,
    universe: Universe,
) -> None:
    """해석한 값을 칸에 합친다. 값이 하나인 칸은 덮어쓰고, 목록은 항목마다 더하거나 뺀다."""
    turn = Turn(turn_id=f"t{len(draft.turns) + 1}", text=text)
    draft.turns.append(turn)
    slots, said = draft.slots, parsed.slots
    ref = turn.turn_id

    def slot[T](item: Said[T]) -> Slot[T]:
        return Slot(value=item.value, source=SlotSource.USER, quote=item.quote, ref=ref)

    if Size.MAIN in said.sizes:
        _clear_main(slots)
    if said.only:
        _keep_only(slots, said)
    if said.only_area:
        _keep_area(slots, said.only_area.value, said.only_area.quote, ref)
    if said.main_areas:
        _favor_areas(slots, said.main_areas, ref)
    for area in said.drop_areas:
        _exclude_area(slots, area.value, universe)
    if said.ranking:
        before, now = slots.ranking, said.ranking.value
        slots.ranking = slot(said.ranking)
        if before and now == before.value.model_copy(update={"count": now.count}):
            # "섹터 5개로 늘려줘"는 개수만 바꾼 것이라 처음 말한 근거를 함께 남긴다
            slots.ranking.quote = " → ".join(
                q for q in (before.quote, said.ranking.quote) if q
            )
        if said.ranking_main and not said.main_areas:
            # 섹터는 모두 주식이라 "섹터 위주"는 주식 위주다
            _set_class_size(slots, AssetClass.STOCK, Size.MAIN, said.ranking.quote, ref)
    elif said.drop_ranking:
        slots.ranking = None
    if said.risk:
        slots.risk = Slot(
            value=said.risk, source=SlotSource.USER, quote=said.risk, ref=ref
        )
    if any(a.percent is not None and not a.size for a in said.asset_classes):
        # 비중을 직접 말하면 성향으로 정한 비중은 쓰지 않는다
        _clear_risk(slots)

    if said.goal:
        slots.goal = slot(said.goal)
    if said.horizon_months:
        slots.horizon_months = slot(said.horizon_months)
    if said.capital_krw:
        slots.capital_krw = slot(_resolved(said.capital_krw, slots.capital_krw))
    if said.monthly_contribution_krw:
        slots.monthly_contribution_krw = slot(
            _resolved(said.monthly_contribution_krw, slots.monthly_contribution_krw)
        )
    if said.monthly_contribution_day:
        slots.monthly_contribution_day = slot(said.monthly_contribution_day)
    if said.cash_percent:
        slots.cash_percent = slot(_resolved(said.cash_percent, slots.cash_percent))
    if said.rebalance:
        slots.rebalance = slot(said.rebalance)

    for a in said.asset_classes:
        before = _class_percent(draft, a.asset_class)
        percent, size = _new_weight(a, before, a.asset_class, parsed.notices)
        slots.asset_classes = [
            x for x in slots.asset_classes if x.asset_class is not a.asset_class
        ]
        if a.action is Action.INCLUDE:
            slots.excluded_areas = [
                x for x in slots.excluded_areas if x.asset_class is not a.asset_class
            ]
        if a.action is Action.EXCLUDE:
            _exclude_area(slots, Area(asset_class=a.asset_class), universe)
            continue
        if percent is None:
            _include_class(slots, a.asset_class, a.quote, ref)
        if percent is not None or size:
            slots.asset_classes.append(
                AssetClassSlot(
                    asset_class=a.asset_class,
                    percent=percent,
                    size=size,
                    source=SlotSource.USER,
                    quote=a.quote,
                    ref=ref,
                )
            )
    for g in said.groups:
        slots.groups = [x for x in slots.groups if x.group != g.group]
        slots.groups.append(
            GroupSlot(
                group=g.group,
                action=g.action,
                size=g.size,
                source=SlotSource.USER,
                quote=g.quote,
                ref=ref,
            )
        )
    before_etfs = {e.etf_code: e for e in slots.etfs if e.action is Action.INCLUDE}
    built = {h.etf_code: h.percent for h in draft.holdings}
    for e in said.etfs:
        code = directory.find(e.name)
        if code is None or code not in universe:
            known = directory.names.get(code or "", e.name)
            draft.issues.append(
                Issue(
                    check_id="out_of_scope",
                    level=IssueLevel.BLOCK,
                    message=(
                        f"{josa(known, '은는')} 순자산·거래대금·상장 기간 조건을 통과하지 못해 담을 수 없어요."
                        if code
                        else f"'{e.name}'에 맞는 ETF를 찾지 못했어요."
                    ),
                    quote=e.quote,
                    ref=ref,
                )
            )
            continue
        # 비중을 다시 말하지 않았으면 앞에서 말한 비중을, 다른 ETF를 대신하면 그 비중을 쓴다
        old = before_etfs.get(code)
        if old is None and e.replaces:
            old = before_etfs.get(directory.find(e.replaces) or "")
        percent, size = (old.percent, old.size) if old else (None, None)
        if e.percent is not None or e.size:
            now = percent if percent is not None else built.get(code)
            percent, size = _new_weight(e, now, directory.names[code], parsed.notices)
        if e.action is Action.EXCLUDE:
            percent = size = None
        slots.etfs = [x for x in slots.etfs if x.etf_code != code]
        slots.etfs.append(
            EtfSlot(
                etf_code=code,
                name=directory.names[code],
                percent=percent,
                size=size,
                action=e.action,
                quote=e.quote,
                ref=ref,
            )
        )
    for item in parsed.out_of_scope:
        draft.issues.append(
            Issue(
                check_id="out_of_scope",
                level=IssueLevel.BLOCK,
                message=OUT_OF_SCOPE_TEXT[item.reason],
                quote=item.quote,
                ref=ref,
            )
        )
    draft.issues = _without_repeats(draft.issues)


def _without_repeats(issues: list[Issue]) -> list[Issue]:
    """같은 ETF나 같은 말을 담을 수 없다는 안내는 마지막 것만 남긴다."""

    def key(i: Issue) -> tuple[str, str | None]:
        # 같은 문구라도 가리키는 말이 다를 수 있다
        return i.message, i.quote if i.message in OUT_OF_SCOPE_TEXT.values() else None

    last = {key(i): i for i in issues}
    return [i for i in issues if last[key(i)] is i]


def _resolved(item: Said[int], now: Slot[int] | None) -> Said[int]:
    """ "200만원 더"처럼 바꿀 폭을 말했으면 지금 값에 더한다."""
    if not item.relative:
        return item
    value = max((now.value if now else 0) + item.value, 0)
    return Said(value or abs(item.value), item.quote)


def _changed(value: int | None, now: int | None, *, relative: bool) -> int | None:
    """바꾼 뒤의 비중. "10%p 더"는 지금 비중에 더하고, 지금 비중이 없으면 말한 숫자로 둔다."""
    if value is None or not relative:
        return value
    return abs(value) if now is None else min(max(now + value, 0), 100)


def _new_weight(
    item: SaidEtf | SaidAssetClass, now: int | None, name: str, notices: list[str]
) -> tuple[int | None, Size | None]:
    """말한 비중. (숫자, "위주"·"조금") 중 하나만 있다."""
    if item.size is None:
        return _changed(item.percent, now, relative=item.relative), None
    if item.percent is None or now is None:
        return None, item.size  # 아직 담지 않은 것을 "조금 더 담아줘"도 "조금"이다
    percent = _changed(item.percent, now, relative=True)
    if not percent:
        notices.append(
            f"{josa(name, '은는')} 지금 {now}%라 더 줄이지 않았어요. "
            "모두 빼려면 “빼줘”라고 말씀해 주세요."
        )
        return now, None
    notices.append(
        f"“{item.quote}”는 {abs(item.percent)}%p로 계산했어요: {name} {now}% → {percent}%"
    )
    return percent, None


def _class_percent(draft: Draft, ac: AssetClass) -> int | None:
    """그 자산군의 지금 비중. 말한 적이 없으면 담겨 있는 ETF에서 더한다."""
    for a in draft.slots.asset_classes:
        if a.asset_class is ac and a.percent is not None:
            return a.percent
    if ac in draft.asset_classes:
        return draft.asset_classes[ac]
    held = [h.percent for h in draft.holdings if h.group.asset_class is ac]
    return sum(held) or None


def answer_question(draft: Draft, value: str, policy: Policy) -> None:
    """되묻기의 답을 넣는다. 선택지가 있으면 그 값이어야 한다."""
    question = draft.open_question
    if question is None:
        raise DraftError("답할 질문이 없습니다.")
    if question.choices and value not in [c.value for c in question.choices]:
        raise DraftError("선택지에 있는 값이 아닙니다.")
    ref = question.question_id
    if question.question_key == "capital":
        amount = parse_krw(value)
        if not amount:
            raise DraftError("금액을 읽지 못했습니다. 예: 100만원")
        draft.slots.capital_krw = Slot(
            value=amount, source=SlotSource.ANSWER, quote=value, ref=ref
        )
    elif question.question_key == "rebalance":
        draft.slots.rebalance = Slot(
            value=_rebalance_choice(value, policy.defaults.band),
            source=SlotSource.ANSWER,
            ref=ref,
        )
    elif question.question_key == "risk_level":
        _apply_risk(draft, value, policy, ref)
    question.answer = value


def _apply_risk(draft: Draft, value: str, policy: Policy, ref: str) -> None:
    slots, risk = draft.slots, draft.slots.risk
    _clear_risk(slots)
    slots.risk = risk
    for ac, percent in policy.risk_levels.get(value, {}).items():
        if Area(asset_class=ac) in slots.excluded_areas:
            continue
        slots.asset_classes.append(
            AssetClassSlot(
                asset_class=ac, percent=percent, source=SlotSource.ANSWER, ref=ref
            )
        )
        if not any(
            g.group.asset_class is ac and g.action is Action.INCLUDE
            for g in slots.groups
        ):
            region, sector = _CLASS_GROUP[ac]
            group = Group(asset_class=ac, region=region, sector=sector)
            slots.groups = [g for g in slots.groups if g.group != group]
            slots.groups.append(
                GroupSlot(group=group, source=SlotSource.ANSWER, ref=ref)
            )


def _rebalance_choice(value: str, band: Band) -> RebalanceRule:
    if value == "밴드":
        return BandRebalance(band=band)
    if value == "혼합":
        return MixedRebalance(cycle=Cycle.QUARTER, day=1, start_month=1, band=band)
    return CycleRebalance(cycle=Cycle.QUARTER, day=1, start_month=1)
