"""LLM 출력 확인: 원문에 있는 말만 남기고, 숫자·지역·비중은 원문에서 다시 계산한다."""

import re
from collections.abc import Callable
from dataclasses import replace

from pydantic import ValidationError

from app.strategy.config import Catalog, Policy, normalize
from app.strategy.numbers import (
    PERCENT,
    find_amounts,
    parse_krw,
    parse_months,
    parse_period,
    read_number,
    says_number,
    says_ratio,
)
from app.strategy.parsed import (
    ParsedSlots,
    RebalanceItem,
    Said,
    SaidAssetClass,
    SaidEtf,
    SaidGroup,
    SlotOutput,
)
from app.strategy.reader import (
    CLASS_NAMES,
    CLASS_WORDS,
    Action,
    Kind,
    Mention,
    read_mentions,
    read_money,
    says_exclude,
    says_only,
    without_mentions,
)
from app.strategy.schema import (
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
)

# 비중을 맞춰 달라는 말
_REBALANCE = re.compile(r"맞춰|맞추|리밸런|되돌|조정|확인|점검|봐|벗어|틀어")
_RETURN = re.compile(r"맞춰|맞추|리밸런|되돌")
BAND_WORD = re.compile(r"벗어|틀어|어긋|차이|밴드")
_CYCLES = {1: Cycle.MONTH, 3: Cycle.QUARTER, 6: Cycle.HALF, 12: Cycle.YEAR}


def quoted(text: str, quote: str) -> bool:
    """근거가 문장에 있는지. "주식은 70"을 "주식 70"으로 옮긴 정도는 받아 준다."""
    said, whole = normalize(quote), normalize(text)
    if not said:
        return False
    if said in whole:
        return True
    start = 0
    for word in quote.split():
        # "70"이 "170"의 일부와 맞지 않게 숫자의 양 끝을 본다
        pattern = re.escape(normalize(word))
        pattern = (r"(?<!\d)" if word[0].isdigit() else "") + pattern
        pattern += r"(?!\d)" if word[-1].isdigit() else ""
        found = re.compile(pattern).search(whole, start)
        if not found:
            return False
        start = found.end()
    return True


# 여러 별칭에 함께 들어 있어 어떤 ETF인지 가려 주지 못하는 말
_GENERIC = re.compile(r"주식|국채|미국|장기|단기")


def _similar(name: str, quote: str) -> bool:
    """두 글자 이상이 겹치는지. "고배당"과 "배당주"처럼 부르는 말만 다른 경우를 받는다."""
    a, b = (_GENERIC.sub(" ", normalize(x)) for x in (name, quote))
    pairs = (a[i : i + 2] for i in range(len(a) - 1))
    return any(" " not in p and not p.isdigit() and p in b for p in pairs)


def alias_in(quote: str, catalog: Catalog) -> str | None:
    """말 속의 가장 긴 별칭. "은"처럼 한 글자인 별칭은 조사와 구분되지 않아 뺀다."""
    said = normalize(quote)
    words = [w for ws in catalog.aliases.values() for w in ws]
    longest = max(
        (w for w in words if len(w) >= 2 and normalize(w) in said),
        key=len,
        default=None,
    )
    if longest:
        return longest
    # "금 10%"처럼 숫자를 빼면 그 말뿐일 때는 한 글자도 별칭으로 본다
    bare = re.sub(r"[\d.]+(%|퍼센트|프로)?", "", said)
    return bare if bare in words else None


# 지역을 말했는지 확인하는 말. 모델이 말하지 않은 지역을 짐작해 채우는 일이 있다
_REGION_WORDS = {Region.KOREA: ("국내", "한국"), Region.US: ("미국", "미장")}


# 시장 전체를 말한 것으로 볼 수 있는 말
_MARKET_WORDS = re.compile(
    r"주식|증시|시장|지수|대형|우량|배당|국내|한국|미국|미장|국장|선진국|신흥국|해외|글로벌|세계"
    r"|[가-힣]*(?:유럽|일본|중국|인도|베트남|독일|영국|프랑스|대만|호주|캐나다|브라질|멕시코|아시아)"
)


def _says_region(text: str, region: Region | None) -> bool:
    if region is None:
        return False
    words = _REGION_WORDS.get(region)
    return words is None or any(w in text for w in words)


def _follow_text(
    text: str,
    slots: ParsedSlots,
    catalog: Catalog,
    blocked: list[str],
    notices: list[str],
    step: int,
) -> None:
    """원문에서 분명하게 읽은 넣기·빼기·비중으로 모델의 답을 고치고, 빠뜨린 것을 더한다."""
    codes = {normalize(w): c for c, ws in catalog.aliases.items() for w in ws}
    mentions = read_mentions(text, catalog)
    etfs = _last_by([m for m in mentions if m.kind is Kind.ETF], lambda m: m.code)
    classes = _last_by(
        [m for m in mentions if m.kind is Kind.ASSET_CLASS], lambda m: m.word
    )

    # 1. 모델이 적은 항목을 고친다
    checked: list[SaidEtf] = []
    for e in slots.etfs:
        alias = alias_in(e.name, catalog) or e.name  # "나스닥 ETF"의 나스닥
        m = etfs.pop(codes.get(normalize(alias)), None)
        checked.append(_corrected(e, m, text, step))
    slots.asset_classes = [
        _corrected(a, classes.pop(a.asset_class.value, None), text, step)
        for a in slots.asset_classes
    ]
    slots.groups = [_corrected_group(g, mentions, text) for g in slots.groups]

    # 2. 모델이 빠뜨린 항목을 더한다. 이미 묶음으로 담았거나 담을 수 없다고 알린 말은 뺀다
    taken = [normalize(g.quote) for g in slots.groups] + blocked
    for m in etfs.values():
        if m.action and not any(normalize(m.word) in t for t in taken):
            item = SaidEtf(m.word, m.percent, m.action, m.quote, m.relative, m.replaces)
            checked.append(_sized(item, m, step))
    slots.etfs = checked
    slots.only = says_only(text, mentions)
    for m in classes.values():
        if m.action:
            asset_class = AssetClass(m.word)
            item = SaidAssetClass(asset_class, m.percent, m.action, m.quote, m.relative)
            slots.asset_classes.append(_sized(item, m, step))
    cash = next((m for m in mentions if m.kind is Kind.CASH and m.percent), None)
    if cash and cash.percent and (cash.relative or not slots.cash_percent):
        slots.cash_percent = Said(cash.percent, cash.quote, cash.relative)

    _fill_shares(slots, mentions, codes)
    for m in mentions:
        if m.vague and m.kind is not Kind.OTHER:
            notices.append(
                f"“{m.quote}”의 비중은 숫자로 말씀해 주세요. 예: {m.word} 30%로 바꿔줘"
            )


def _last_by[K](
    mentions: list[Mention], key: Callable[[Mention], K]
) -> dict[K, Mention]:
    """같은 대상을 여러 번 말했으면 뜻이 분명한 마지막 말을 쓴다."""
    found: dict[K, Mention] = {}
    for m in mentions:
        if m.action or key(m) not in found:
            found[key(m)] = m
    return found


def _sized[T: (SaidEtf, SaidAssetClass)](item: T, m: Mention, step: int) -> T:
    """ "위주"와 "조금"을 붙인다. "조금 늘려줘"는 정해진 폭만큼 바꾸는 말이다."""
    if m.size is None:
        return item
    if m.step:
        return replace(item, size=m.size, percent=m.step * step, relative=True)
    return replace(item, size=m.size, percent=None)


def _corrected[T: (SaidEtf, SaidAssetClass)](
    item: T, m: Mention | None, text: str, step: int
) -> T:
    if m and m.action:
        item = replace(item, action=m.action)
        if m.action is Action.EXCLUDE:
            item = replace(item, percent=None)
        elif m.percent is not None:
            item = replace(item, percent=m.percent, relative=m.relative)
        else:
            item = _sized(item, m, step)
        if isinstance(item, SaidEtf) and m.replaces:
            item = replace(item, replaces=m.replaces)
    elif item.action is Action.EXCLUDE and not says_exclude(text):
        item = replace(item, action=Action.INCLUDE)
    return item


def _corrected_group(g: SaidGroup, mentions: list[Mention], text: str) -> SaidGroup:
    mine = [
        m
        for m in mentions
        if m.kind is not Kind.ETF and normalize(m.word) in normalize(g.quote)
    ]
    actions = {m.action for m in mine if m.action}
    # "조금 늘려줘"는 지금 비중이 있어야 하므로 묶음에서는 읽지 않는다
    sizes = {m.size for m in mine if m.size and not m.step}
    if len(actions) == 1:
        action = actions.pop()
    else:
        action = g.action if says_exclude(text) else Action.INCLUDE
    size = sizes.pop() if len(sizes) == 1 and action is Action.INCLUDE else None
    return replace(g, action=action, size=size)


def _fill_shares(
    slots: ParsedSlots, mentions: list[Mention], codes: dict[str, str]
) -> None:
    """ "반반"과 "나머지는 금으로"의 비중을 다른 비중에서 계산한다."""
    by_code = {codes.get(normalize(e.name)): i for i, e in enumerate(slots.etfs)}
    half = {m.code for m in mentions if m.half and m.kind is Kind.ETF}
    rest = {m.code for m in mentions if m.rest and m.kind is Kind.ETF}
    targets = half if len(half) == 2 else rest if len(rest) == 1 else set[str | None]()
    indexes = [by_code[c] for c in targets if c in by_code]
    if not targets or len(indexes) != len(targets) or slots.groups:
        return
    if any(a.action is Action.INCLUDE for a in slots.asset_classes):
        return  # 자산군 비중 안에서 나누는 말이다. 생성 단계가 계산한다
    others = [
        e.percent
        for i, e in enumerate(slots.etfs)
        if i not in indexes and e.action is Action.INCLUDE
    ]
    cash = slots.cash_percent.value if slots.cash_percent else 0
    left = 100 - cash - sum(p or 0 for p in others)
    if None in others or left <= 0:
        return
    for i in indexes:
        slots.etfs[i] = replace(slots.etfs[i], percent=left // len(indexes))


def _fill_profile(
    text: str, slots: ParsedSlots, catalog: Catalog, last_question: str | None
) -> None:
    """목적과 금액을 원문과 대조한다."""
    if slots.goal is None:
        goals = {e.goal: w for e in catalog.expressions for w in e.words if w in text}
        if len(goals) == 1:
            ((goal, word),) = goals.items()
            slots.goal = Said(goal, word)
    money = list(read_money(text))
    once = [m for m in money if not m.monthly]
    monthly = [m for m in money if m.monthly]
    capital = slots.capital_krw.value if slots.capital_krw else None
    others = {a.won for a in find_amounts(text)} - {m.won for m in once}
    if capital in others:
        # "매달 30만원씩"이나 "500만원에서 700만원으로"의 500만원을 처음 넣는 돈으로 적었다
        slots.capital_krw = Said(once[0].won, once[0].quote) if once else None
    if (
        slots.capital_krw is None
        and len(once) == 1
        and (once[0].put_in or once[0].change or last_question == "capital")
    ):
        slots.capital_krw = Said(once[0].won, once[0].quote)
    if slots.monthly_contribution_krw is None and len(monthly) == 1:
        slots.monthly_contribution_krw = Said(monthly[0].won, monthly[0].quote)
    for name, items in (("capital_krw", once), ("monthly_contribution_krw", monthly)):
        said: Said[int] | None = getattr(slots, name)
        for m in items:
            if said and m.change and m.won == said.value:
                setattr(slots, name, Said(m.change * m.won, m.quote, relative=True))


def check_slots(
    text: str,
    output: SlotOutput,
    catalog: Catalog,
    policy: Policy,
    rejected: list[str],
    notices: list[str],
    last_question: str | None = None,
    blocked: list[str] | None = None,
) -> ParsedSlots:
    """근거 원문이 문장에 실제로 있는지 보고, 숫자를 원문에서 다시 계산한다."""

    def ok(name: str, quote: str) -> bool:
        if quoted(text, quote):
            return True
        rejected.append(f"{name}: 문장에 없는 말 {quote!r}")
        return False

    def percent(name: str, quote: str, value: float | None) -> int | None:
        if value is None:
            return None
        if not 0 <= value <= 100:
            rejected.append(f"{name}: 범위를 벗어난 비중 {value}%")
            return None
        if (
            says_number(quote, value)
            or says_ratio(text, value)
            # "주식 7 채권 3 비율로"
            or ("비율" in text and value % 10 == 0 and says_number(quote, value / 10))
            or (value == 50 and re.search("반반|절반", text))
            or ("나머지" in text and value == rest_of(quote))
        ):
            return round(value)
        rejected.append(f"{name}: 말하지 않은 비중 {value}%")
        return None

    def rest_of(quote: str) -> float:
        """ "나머지"의 비중. 모델의 계산을 믿지 않고 다른 비중의 합으로 확인한다."""
        others = {
            i.quote: i.weight_percent or 0
            for i in [*output.asset_classes, *output.etfs, output.cash]
            if i and i.quote != quote
        }
        return 100 - sum(others.values())

    slots = ParsedSlots()
    unread: dict[str, str] = {}
    p = output.profile
    if p.goal and ok("목적", p.goal.quote):
        slots.goal = Said(p.goal.value, p.goal.quote)
    if p.horizon_months and ok("기간", p.horizon_months.quote):
        months = parse_months(p.horizon_months.quote)
        # "내년"처럼 숫자로 읽을 수 없는 말은 LLM의 값을 쓴다
        value = months or round(p.horizon_months.value)
        if value > 0:
            slots.horizon_months = Said(value, p.horizon_months.quote)
    for name, item in (
        ("capital_krw", p.capital_krw),
        ("monthly_contribution_krw", p.monthly_contribution_krw),
    ):
        if item and ok("금액", item.quote):
            # 금액은 서버가 읽은 값만 쓴다. 못 읽으면 비워 두고 다시 묻는다
            amount = parse_krw(item.quote)
            if amount:
                setattr(slots, name, Said(amount, item.quote))
            else:
                rejected.append(f"금액: 읽을 수 없는 말 {item.quote!r}")
                unread[name] = item.quote
    day = p.monthly_contribution_day
    if (
        day
        and ok("적립일", day.quote)
        and says_number(day.quote, day.value)
        and 1 <= day.value <= 31
    ):
        slots.monthly_contribution_day = Said(int(day.value), day.quote)

    if output.cash and ok("현금", output.cash.quote):
        value = percent("현금", output.cash.quote, output.cash.weight_percent)
        if value is not None:
            slots.cash_percent = Said(value, output.cash.quote)
    for a in output.asset_classes:
        if not ok(a.asset_class, a.quote):
            continue
        named = [e for e in output.etfs if normalize(e.name) in normalize(a.quote)]
        said = normalize(a.quote)
        for e in named:
            said = said.replace(normalize(e.name), " ")
        if not CLASS_WORDS[a.asset_class].search(said) and (
            named or not alias_in(a.quote, catalog)
        ):
            # "나머지는 알아서"는 자산군을 말한 것이 아니고, "인도 주식 15%"는 ETF 비중이다
            if len(named) == 1 and named[0].weight_percent is None:
                named[0].weight_percent, named[0].quote = a.weight_percent, a.quote
            rejected.append(f"{a.asset_class}: 말하지 않음 {a.quote!r}")
            continue
        value = percent(a.asset_class, a.quote, a.weight_percent)
        # "회사채를 25%로 바꿔줘"를 제외로 적는 일이 있다. 비중을 말했으면 담는 것이다
        action = Action.INCLUDE if value else a.action
        alias = alias_in(a.quote, catalog)
        us = "미국" in a.quote
        if alias and any(quoted(e.quote, alias) for e in output.etfs):
            alias = None  # ETF 칸에도 적었다. 비중이 같으면 아래에서 버린다
        if alias and us and "국채" in alias and "미국" not in alias:
            # "미국 국채"를 국내 "국채" ETF로 바꾸면 안 된다. 묶음으로 남긴다
            group = Group(
                asset_class=AssetClass.BOND, region=Region.US, sector=Sector.TREASURY
            )
            slots.groups.append(SaidGroup(group, action, a.quote))
        elif alias and a.asset_class not in normalize(a.quote):
            # "금 20%", "회사채 25%"는 자산군이 아니라 별칭의 ETF다
            slots.etfs.append(SaidEtf(alias, value, action, a.quote))
            continue
        elif alias and us and action is Action.INCLUDE:
            # "나머지는 미국 주식으로"의 미국은 자산군만으로는 남지 않는다
            slots.etfs.append(SaidEtf(alias, None, action, a.quote))
        if value is not None and any(
            e.weight_percent == a.weight_percent
            and (quoted(a.quote, e.quote) or quoted(e.quote, a.quote))
            for e in output.etfs
        ):
            rejected.append(f"{a.asset_class}: ETF 비중을 두 번 적음 {a.quote!r}")
            continue
        same = next(
            (x for x in slots.asset_classes if x.asset_class is a.asset_class), None
        )
        if value is not None and same and same.percent is not None:
            # "국채 30%, 회사채 10%"처럼 한 문장에서 나눠 말하면 더한다
            slots.asset_classes.remove(same)
            value += same.percent
        if value is not None or a.action is Action.EXCLUDE:
            slots.asset_classes.append(
                SaidAssetClass(a.asset_class, value, action, a.quote)
            )
    for g in output.groups:
        if not ok("묶음", g.quote):
            continue
        region = g.region
        axes = next(a for a in catalog.slot_axes if a.asset_class is g.asset_class)
        abroad = region in (Region.DEVELOPED, Region.EMERGING)
        stock = g.asset_class is AssetClass.STOCK
        if stock and abroad and (alias := alias_in(g.quote, catalog)):
            # "인도 주식"과 "베트남 주식"은 같은 묶음이라 묶음으로 두면 하나만 남는다
            slots.etfs.append(SaidEtf(alias, None, g.action, g.quote))
            continue
        if axes.regions and (region is Region.KOREA or not _says_region(text, region)):
            # 근거에 여러 업종이 섞였으면("헬스케어랑 은행") 업종 이름을 먼저 본다
            named = g.sector and normalize(g.sector) in normalize(g.quote)
            if not named and (alias := alias_in(g.quote, catalog)):
                slots.etfs = [x for x in slots.etfs if x.name != alias]
                slots.etfs.append(SaidEtf(alias, None, g.action, g.quote))
                continue
            # 지역을 말하지 않으면 국내로 둔다. 업종 별칭(은행, 반도체)도 모두 국내 ETF다.
            # "해외"는 고를 수 있는 지역에 없어 모델이 비워 두므로 미국으로 본다
            abroad = re.search(r"해외|외국", g.quote)
            region = Region.US if abroad else Region.KOREA
        sector = g.sector
        if sector is None and g.asset_class is AssetClass.STOCK:
            sector = Sector.MARKET  # "유럽 주식"처럼 업종을 말하지 않은 경우
        if sector is Sector.MARKET and not _MARKET_WORDS.search(g.quote):
            # 모델은 모르는 말을 시장대표로 적는다. 다른 것으로 바꿔 담지 않고 알린다
            rejected.append(f"묶음: 시장을 말하지 않음 {g.quote!r}")
            notices.append(
                f"“{g.quote}”에 맞는 ETF를 찾지 못해 담지 않았어요. "
                "업종이나 ETF 이름으로 말씀해 주세요. 예: 반도체, 은행, S&P500"
            )
            continue
        try:
            group = Group(asset_class=g.asset_class, region=region, sector=sector)
        except ValidationError:
            rejected.append(f"묶음: 없는 조합 {g.asset_class} {g.region} {g.sector}")
            continue
        slots.groups.append(SaidGroup(group, g.action, g.quote))
    for e in output.etfs:
        if not ok("ETF", e.quote):
            continue
        name = e.name
        if name in CLASS_NAMES:
            # "원자재는 빼고"는 ETF가 아니라 자산군을 말한 것이다
            asset_class, value = (
                CLASS_NAMES[name],
                percent(name, e.quote, e.weight_percent),
            )
            if (value is not None or e.action is Action.EXCLUDE) and not any(
                a.asset_class is asset_class for a in slots.asset_classes
            ):
                slots.asset_classes.append(
                    SaidAssetClass(asset_class, value, e.action, e.quote)
                )
            continue
        alias = alias_in(name, catalog)
        if alias and len(alias) > 1 and without_mentions(name, catalog) == name:
            # "현대자동차", "코스피 레버리지"를 자동차·코스피 ETF로 바꾸지 않는다
            rejected.append(f"ETF: 다른 상품의 이름 {name!r}")
            notices.append(f"“{name}”에 맞는 ETF가 없어 담지 않았어요.")
            continue
        if normalize(name) not in normalize(e.quote):
            # 말한 것과 다른 ETF 이름을 적는 일이 있다. 근거 속의 별칭을 쓴다
            alias = alias_in(e.quote, catalog)
            if alias is None and alias_in(name, catalog) and _similar(name, e.quote):
                alias = name
            if alias is None:
                rejected.append(f"ETF: 말하지 않은 이름 {name!r}")
                continue
            name = alias
        longer = alias_in(e.quote, catalog)
        if longer and normalize(name) in normalize(longer):
            # "장기 국채"를 "국채"로 줄여 적으면 다른 ETF가 된다
            left = normalize(e.quote).replace(normalize(longer), " ")
            name = name if normalize(name) in left else longer
        stock = next(x for x in catalog.slot_axes if x.asset_class is AssetClass.STOCK)
        sectors = {normalize(x): x for x in stock.sectors or []}
        if (sector := sectors.get(normalize(name))) and not alias_in(name, catalog):
            # "미국 헬스케어"는 ETF 이름이 아니라 묶음이다
            region = Region.US if _says_region(e.quote, Region.US) else Region.KOREA
            try:
                group = Group(
                    asset_class=AssetClass.STOCK, region=region, sector=sector
                )
            except ValidationError:
                rejected.append(f"ETF: 찾을 수 없는 이름 {name!r}")
            else:
                slots.groups.append(SaidGroup(group, e.action, e.quote))
            continue
        # 같은 말을 묶음으로도 적었으면 여기 값을 쓴다
        slots.etfs = [x for x in slots.etfs if x.name != name]
        value = percent(name, e.quote, e.weight_percent)
        slots.etfs.append(SaidEtf(name, value, e.action, e.quote))
    _follow_text(text, slots, catalog, blocked or [], notices, policy.sizes.step)
    _fill_profile(text, slots, catalog, last_question)
    notices += [
        f"“{quote}”의 금액을 읽지 못했어요. 500만원처럼 숫자로 말씀해 주세요."
        for name, quote in unread.items()
        if getattr(slots, name) is None
    ]
    slots.rebalance = _read_rebalance(
        text, output.rebalance, policy, last_question == "rebalance", rejected, notices
    )
    return slots


def _read_rebalance(
    text: str,
    item: RebalanceItem | None,
    policy: Policy,
    asked: bool,
    rejected: list[str],
    notices: list[str],
) -> Said[RebalanceRule] | None:
    """리밸런싱 조건. 리밸런싱을 물은 뒤의 답이면 "맞춰줘" 같은 말이 없어도 받는다."""
    if item and not quoted(text, item.quote):
        rejected.append(f"리밸런싱: 문장에 없는 말 {item.quote!r}")
        item = None
    clause = item.quote if item else text
    # "매달 30만원씩"의 매달은 리밸런싱 주기가 아니다
    saves_monthly = any(m.monthly for m in read_money(text))
    if not _REBALANCE.search(text) and (not asked or saves_monthly):
        if item:
            rejected.append(f"리밸런싱: 말하지 않음 {item.quote!r}")
        return None
    # 모델이 근거를 짧게 옮기거나("한 번씩") 통째로 빠뜨리면 문장 전체에서 읽는다
    period = parse_period(clause) if item else None
    if period is None and not saves_monthly:
        period = parse_period(text)
    if item is None and not asked and not (period and _RETURN.search(text)):
        return None
    if period and period not in _CYCLES:
        notices.append(
            f"“{clause}”은 아직 지원하지 않는 주기예요. 매달·분기·반년·매년 중에서 골라 주세요."
        )
        return None
    band = bool(BAND_WORD.search(text))
    if not period and not band:
        # "가끔 맞춰줘"의 주기를 모델이 짐작한 값으로 정하지 않는다
        rejected.append("리밸런싱: 주기를 알 수 없음")
        notices.append(
            "언제 비중을 되돌릴지 알아듣지 못했어요. "
            "“분기마다” 또는 “5%p 넘게 틀어지면”처럼 말씀해 주세요."
        )
        return None
    cycle = _CYCLES[round(period)] if period else None
    return Said(_rebalance_rule(clause, cycle, band, item, policy), clause)


def _rebalance_rule(
    clause: str,
    cycle: Cycle | None,
    has_band: bool,
    item: RebalanceItem | None,
    policy: Policy,
) -> RebalanceRule:
    default = policy.defaults.band

    def said(value: float | None) -> float | None:
        return value if value is not None and says_number(clause, value) else None

    absolute = said(item.band_abs_percent) if item else None
    relative = said(item.band_rel_percent) if item else None
    if absolute is None and relative is None:
        numbers = re.findall(PERCENT, clause)
        absolute = read_number(numbers[0]) if len(numbers) == 1 else None
    band = Band(
        abs=absolute / 100 if absolute else default.abs,
        rel=relative / 100 if relative else default.rel,
    )
    if cycle is None:
        return BandRebalance(band=band)
    # 날짜는 원문에서 읽는다("7월부터"를 7일로 적는 일이 있다). 말하지 않으면 1일·1월로 두고
    # 확인 문장에 보여 준다
    said_day = re.search(r"(\d{1,2})\s*일", clause)
    said_month = re.search(r"(\d{1,2})\s*월", clause)
    day = int(said_day.group(1)) if said_day else 1
    day = day if 1 <= day <= 31 else 1
    month = None
    if cycle is not Cycle.MONTH:
        month = int(said_month.group(1)) if said_month else 1
        month = month if 1 <= month <= 12 else 1
    if has_band:
        return MixedRebalance(cycle=cycle, day=day, start_month=month, band=band)
    return CycleRebalance(cycle=cycle, day=day, start_month=month)
