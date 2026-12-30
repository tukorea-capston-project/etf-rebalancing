"""원문에서 ETF·자산군에 걸린 말을 읽는다. 설계는 docs/strategy-schema.md 원문 확인.

작은 모델은 "나스닥 비중 35%로 올려줘"를 빼 달라는 말로 읽거나 "금 대신 은"에서 금을 빠뜨린다.
"빼고", "대신", "35%로"처럼 뜻이 하나인 말은 코드가 직접 읽어 모델의 답을 확인하고 고친다.
분명하지 않은 말은 읽지 않은 것(None)으로 두고 모델의 답을 따른다.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from app.strategy.config import Catalog
from app.strategy.numbers import PERCENT, find_amounts, read_number
from app.strategy.schema import AssetClass, Sector, Size


class Action(StrEnum):
    INCLUDE = "포함"
    EXCLUDE = "제외"


class Kind(StrEnum):
    ETF = "ETF"
    ASSET_CLASS = "자산군"
    CASH = "현금"
    OTHER = "기타"  # "미국 반도체", "헬스케어" 같은 묶음. 종목으로 바꾸지 않는다


@dataclass
class Mention:
    """문장에 나온 ETF·자산군 하나와 거기에 걸린 말."""

    kind: Kind
    word: str  # 별칭이나 자산군 이름
    start: int
    end: int
    code: str | None = None
    action: Action | None = None
    percent: int | None = None
    relative: bool = False  # percent가 "10%p 올려줘"처럼 지금 값에서 바꿀 폭인지
    vague: bool = False  # "올려줘"라고만 하고 숫자를 말하지 않음
    size: Size | None = None  # "위주로", "조금"
    step: int = 0  # "조금 늘려줘"면 1, "조금 줄여줘"면 -1
    rest: bool = False  # "나머지는 금으로"
    half: bool = False  # "나스닥이랑 금 반반"
    only: bool = False  # "반도체랑 은행만 담아줘"
    replaces: str | None = None  # "금 대신 은으로"의 금
    quote: str = ""


# --- 말의 뜻 --------------------------------------------------------------------

_NOT = r"\s*(?:말|마|않)"
_VERBS = re.compile(
    # 빼지 말라는 말. 빼라는 말보다 먼저 본다
    rf"(?P<keep>(?:빼|제외하|없애|줄이)지{_NOT}|빼고\s*싶[가-힣]*\s*않|그대로|유지)"
    r"|(?P<exclude>빼|뺄|뺐|제외|제거|삭제|없애|없이|버리|버려|지워|말고|대신|됐|싫|별로"
    r"|필요\s*(?:는\s*)?(?:없|하지\s*않)|관심\s*(?:은\s*)?없|그만|정리|팔아|팔고|처분"
    rf"|안\s*(?:담|넣|할|하|살|사|좋|땡)|(?:담|넣|하|사|좋)[가-힣]?지\s*(?:는\s*)?{_NOT[3:]}"
    r"|담고\s*싶지\s*않|넣고\s*싶지\s*않)"
    r"|(?P<up>올[려리릴렸]|높[여이일였]|늘[려리릴렸])"
    r"|(?P<down>낮[춰추출췄]|줄[여이일였]|내[려리릴])"
    r"|(?P<more>더\s*(?:담|넣|사))"
    # "담았던 거 빼줘"의 담았던과 "부담돼서"의 담은 부탁이 아니다
    r"|(?P<include>넣(?!은|었던|어\s*[둔놓])|(?<![부상농])담(?![당보은]|았던|긴|아\s*[둔놓])|추가(?!한|했던)"
    r"|필요[해할]|포함|섞|채워|채우|바꿔|바꾸|바꿀|변경|교체|갈아|맞춰|좋|원해"
    r"|사고|사\s*[줘주]|투자|굴리|굴려|가자|갈게|갈래|하고\s*싶|부탁|해\s*[줘주]|할게|할래)"
)
# "좋긴 한데 빼줘", "넣었는데 빼줘"는 뒤의 말이 부탁이다
_BUT = re.compile(r"[가-힣]*?(?:지만|는데|은데|긴\s*(?:한데|하지만|해도))(?![가-힣])")
_EXCLUDE_WORD = re.compile(
    r"빼|뺄|뺐|제외|제거|삭제|없애|없이|없어|없을|없는|버리|버려|지워|말고|대신|됐|싫|별로"
    r"|그만|정리|팔|처분|않|안\s|아니|빠지|빠졌"
)
# 여기부터는 다른 대상을 말한다
_ELSEWHERE = re.compile(r"나머지|남는|남은|그\s*외|다른|[.!?\n]|리밸런싱|그\s*자리")
_ELSEWHERE_REST = re.compile(r"나머지|남는|남은|그\s*외|알아서")
_PARTICLE = r"(?:은|는|을|를|도|이|가|만|의|에|에서)"
_NOUN_TAIL = r"(?:\s*(?:주식|주(?!세|시|면|고)|ETF|이티에프|상품|펀드|쪽|관련))?"
_JOIN = re.compile(
    rf"{_NOUN_TAIL}\s*(?:이랑|랑|하고|과|와|및|그리고|[,/·&+])\s*(?:그리고\s*)?$",
    re.IGNORECASE,
)
_SWAP_FROM = re.compile(rf"{_NOUN_TAIL}\s*(?:을|를|에서)\s*(?:다|전부|모두|아예)?\s*$")
_SWAP_TO = re.compile(
    rf"^{_NOUN_TAIL}\s*(?:으로|로)\s*(?:다|전부|모두)?\s*(?:바꿔|바꾸|바꿀|변경|교체|갈아|대체)"
)
_ONLY = re.compile(rf"^{_NOUN_TAIL}\s*(?:으로만|로만|만)(?![가-힣])")
# "조금" 뒤에 와서 담아 달라는 뜻이 되는 말
PUT = (
    r"섞|넣|담|추가|포함|편입|투자|보유|사고|사\s*[줘주]|살[게래]|채[우워]|갖|가지[고면]|가져"
    r"|들고|두고|둘[게래]|있으면|있었으면|하고|하면|할[게래]|해\s*[줘주]|했으면|태우|태워|얹|부탁|원해"
)
# 숫자 없이 말한 비중. "조금 올랐는데 빼줘"의 조금은 비중이 아니므로 뒤에 오는 말을 본다
_MAIN = re.compile(rf"^{_NOUN_TAIL}\s*(?:을|를)?\s*(?:위주|중심)")
_SMALL = re.compile(
    rf"^{_NOUN_TAIL}\s*(?:비중\s*)?{_PARTICLE}?\s*(?:비중\s*{_PARTICLE}?\s*)?"
    r"(?:조금|약간|살짝)(?:씩만|씩|만)?\s*(?:"
    r"(?P<down>(?:더\s*)?(?:줄[여이일였]|낮[춰추출췄]|내[려리릴]|빼|뺄)|덜(?![가-힣]))"
    r"|(?P<up>늘[려리릴렸]|올[려리릴렸]|높[여이일였]|더(?![가-힣]))"
    rf"|(?=(?:{PUT})|이랑|랑|정도|[,.!]|$))"
)
_REPLACING = re.compile(r"대신|말고|바꿔|바꾸|교체|갈아|대체|그\s*자리")
_REST = re.compile(
    rf"(?:나머지|남(?:는|은)\s*(?:건|거|것|돈|비중|몫|부분)?)\s*{_PARTICLE}?"
    r"\s*(?:다|전부|모두)?\s*$"
)
_HALF = re.compile(
    rf"^{_NOUN_TAIL}\s*{_PARTICLE}?\s*(?:비중\s*)?(?:반반|절반씩|반씩|반\s*반)"
)
_EACH = re.compile(rf"각각|각자|{PERCENT}\s*씩")
_PERCENT = re.compile(PERCENT)
# "10%p 넘게 틀어지면"의 10%는 비중이 아니라 밴드다
_BAND_AFTER = re.compile(r"\s*(?:이상|넘|초과|벗어|틀어|차이|어긋|밴드)")
_PREFIX_PERCENT = re.compile(rf"{PERCENT}\s*(?:은|는|를|을|정도는|만큼은)\s*$")

_FOREIGN = "미국|일본|중국|인도|베트남|유럽|독일|영국|대만|선진국|신흥국|해외|글로벌|전\\s*세계"
CLASS_NAMES = {
    "주식": AssetClass.STOCK,
    "채권": AssetClass.BOND,
    "원자재": AssetClass.COMMODITY,
}
# 자산군 비중의 근거에 있어야 하는 말. "나머지는 알아서"는 주식을 말한 것이 아니다
CLASS_WORDS = {
    AssetClass.STOCK: re.compile(r"주식|증시|국장|미장|[가-힣]주(?![가-힣])"),
    AssetClass.BOND: re.compile(r"채권|국채|회사채|국고채|장기채|단기채"),
    AssetClass.CASH_LIKE: re.compile(
        r"현금|단기채|파킹|머니마켓|예금|CD|KOFR", re.IGNORECASE
    ),
    AssetClass.CURRENCY: re.compile(r"달러|통화|외화|환"),
    AssetClass.COMMODITY: re.compile(r"원자재"),
    AssetClass.REIT: re.compile(r"리츠|부동산"),
}


# "은행에 넣어둔 돈", "은행 예금"의 은행은 ETF가 아니다
_BANK = re.compile(
    r"(?:에\s*(?:있|넣어\s*[둔놓]|넣은|맡)|\s*(?:예금|적금|대출|이자|계좌|통장))"
)


def says_exclude(text: str) -> bool:
    """빼 달라고 볼 만한 말이 하나라도 있는지."""
    return bool(_EXCLUDE_WORD.search(text))


# --- 대상 찾기 -------------------------------------------------------------------


def _word_pattern(word: str) -> str:
    """ "S&P500"이 "S&P 500"에도 맞게 한다. 한 글자 별칭은 낱말로 쓰였을 때만 맞는다."""
    if len(word) == 1:
        # "금리", "지금", "금은방"의 금이나 조사 "은"과 구분한다
        after = (
            r"(?=(?:을|를|은|는|이|도|이랑|하고|만|으로|과|에|의|비중|현물|말고|대신|빼)?"
            r"(?:[\s,.!?%\d]|$|빼|말고|대신|넣|담))"
        )
        return rf"(?<![가-힣A-Za-z0-9]){re.escape(word)}{after}"
    body = r"\s*".join(
        re.escape(p) for p in re.findall(r"\d+|[A-Za-z&]+|[^\sA-Za-z&\d]+", word)
    )
    if word.isascii():
        return rf"(?<![A-Za-z]){body}(?![A-Za-z])"
    return body


def _find(text: str, catalog: Catalog) -> list[Mention]:
    codes = {w: code for code, words in catalog.aliases.items() for w in words}
    others = [
        s.value for s in Sector if s is not Sector.MARKET and s.value not in codes
    ]
    words = sorted([*codes, *CLASS_NAMES, *others], key=len, reverse=True)
    pattern = re.compile(
        "|".join(f"({_word_pattern(w)})" for w in words), re.IGNORECASE
    )
    found: list[Mention] = []
    for m in pattern.finditer(text):
        word = words[(m.lastindex or 1) - 1]
        item = Mention(Kind.OTHER, word, m.start(), m.end())
        before = text[: m.start()]
        if _in_a_name(before):
            continue
        if word == "은" and _is_particle(before, text[m.end() :]):
            continue
        if word == "은행" and _BANK.match(text[m.end() :]):
            continue
        if re.match(r"\s*(?:레버리지|인버스|곱버스|[23]배)", text[m.end() :]):
            continue  # 담을 수 없는 ETF다
        abroad = re.search(rf"({_FOREIGN}|국내|한국)\s*$", before)
        code = codes.get(word)
        if word == "현금":
            item.kind = Kind.CASH
        elif code:
            # "미국 나스닥"은 나스닥이지만 "미국 반도체"는 국내 반도체 ETF가 아니다
            home = " ".join(catalog.aliases[code])
            place = abroad.group(1) if abroad else ""
            if not place or place in ("국내", "한국") or place in home:
                item.kind, item.code = Kind.ETF, code
        elif word in CLASS_NAMES and not abroad:
            item.kind = Kind.ASSET_CLASS
        found.append(item)
    # "일본 반도체"의 일본은 일본 시장 ETF를 말한 것이 아니다
    return [
        m
        for i, m in enumerate(found)
        if not (
            re.fullmatch(_FOREIGN, m.word)
            and i + 1 < len(found)
            and not text[m.end : found[i + 1].start].strip()
        )
    ]


def _in_a_name(before: str) -> bool:
    """ "현대자동차", "신한은행"의 자동차와 은행은 회사 이름의 일부다."""
    stuck = re.search(r"[가-힣]+$", before)
    return bool(stuck) and not re.search(
        rf"(?:{_FOREIGN}|국내|한국|이랑|랑|하고|과|와|고|코덱스|타이거|에이스)$",
        stuck.group(),
    )


def without_mentions(text: str, catalog: Catalog) -> str:
    """담을 수 있는 ETF·자산군을 붙은 조사까지 지운 말."""
    for m in reversed(_find(text, catalog)):
        text = f"{text[: m.start]} {re.sub(r'^[가-힣]+', '', text[m.end :])}"
    return text


def _is_particle(before: str, after: str) -> bool:
    """ "나스닥 은 빼줘"처럼 띄어 쓴 조사인지. 앞이 이어 주는 말이면 은(銀)이다."""
    if re.match(r"(?:을|이|도|으로|이랑|하고|만|과|말고|대신)", after):
        return False
    return not re.search(r"(?:^|랑|하고|과|와|고|대신|및|[,.])\s*$", before)


# --- 걸린 말 읽기 ----------------------------------------------------------------


def read_mentions(text: str, catalog: Catalog) -> list[Mention]:
    """문장에 나온 ETF·자산군마다 넣을지 뺄지, 비중이 얼마인지 읽는다."""
    items = _find(text, catalog)
    prefixed = [False] * len(items)  # "30%는 나스닥"처럼 비중을 앞에 말했는지
    joined: list[bool] = []
    for i, item in enumerate(items):
        begin = items[i - 1].end if i else 0
        stop = items[i + 1].start if i + 1 < len(items) else len(text)
        head, tail = text[begin : item.start], text[item.end : stop]
        joined.append(i + 1 < len(items) and bool(_JOIN.fullmatch(tail)))
        item.rest = bool(_REST.search(head))
        item.half = bool(_HALF.match(tail))
        before = _PREFIX_PERCENT.search(head)
        if before and (
            i == 0 or prefixed[i - 1] or re.search(r"[,.]|로\s", head[: before.start()])
        ):
            prefixed[i] = True
            item.percent = round(read_number(before.group(1)))
            if (
                i
                and not prefixed[i - 1]
                and not _PERCENT.search(head[: before.start()])
            ):
                items[
                    i - 1
                ].percent = None  # 앞 대상의 비중으로 잘못 읽은 것을 되돌린다
        used = _read_tail(item, tail)
        if not _is_question(text, item.end):
            if (
                i
                and _SWAP_TO.match(tail)
                and _SWAP_FROM.fullmatch(text[items[i - 1].end : item.start])
            ):
                items[i - 1].action = Action.EXCLUDE
        else:
            item.action, item.vague, item.size = None, False, None
        item.quote = text[item.start : item.end + used].strip()
    _share_joined(items, joined, text)
    _link_replacement(items, text)
    return items


def says_only(text: str, mentions: list[Mention]) -> bool:
    """말한 것만 담으라는 뜻인지. "S&P만 넣고 나머지는 알아서"는 아니다."""
    return any(m.only for m in mentions) and not _ELSEWHERE_REST.search(text)


def _is_question(text: str, at: int) -> bool:
    """ "금 넣는 게 나을까요?"는 넣어 달라는 말이 아니다."""
    end = re.search(r"[.!?\n]", text[at:])
    return bool(end) and end.group() == "?"


def _read_tail(item: Mention, tail: str) -> int:
    """대상 뒤에 이어지는 말. 읽은 글자 수를 돌려준다."""
    cut = _ELSEWHERE.search(tail)
    tail = tail[: cut.start()] if cut else tail
    verbs = list(_VERBS.finditer(tail))
    while len(verbs) > 1 and _BUT.match(tail, verbs[0].end()):
        verbs.pop(0)
    verb = verbs[0] if verbs else None
    said = verb.lastgroup if verb else None
    only = bool(re.match(rf"{_NOUN_TAIL}만\s*$", tail))  # "미국 주식만"
    until = verb.start() if verb else len(tail)
    percents = [
        m
        for m in _PERCENT.finditer(tail)
        if m.start() < until and not _BAND_AFTER.match(tail[m.end() :])
    ]
    # "25%에서 35%로"는 35%다
    chosen = next(
        (
            m
            for m in percents
            if re.match(r"\s*(?:정도)?\s*(?:으로|로|까지)", tail[m.end() :])
        ),
        None,
    )
    absolute = chosen is not None
    chosen = chosen or (percents[0] if percents else None)
    if chosen and item.percent is None:
        value = round(read_number(chosen.group(1)))
        if 0 <= value <= 100:
            item.percent = value
            if said in ("up", "down", "more") and not absolute:
                item.relative = True
                item.percent = -value if said == "down" else value
    if said == "exclude":
        item.action = Action.EXCLUDE
        # "나스닥 20%는 빼고"의 20%는 담을 비중이 아니다
        item.percent, item.relative = None, False
    elif said or chosen or item.rest or item.half or item.percent is not None or only:
        item.action = Action.INCLUDE
        item.vague = said in ("up", "down", "more") and item.percent is None
    size_end = _read_size(item, tail, said)
    if item.percent == 0 and not item.relative:
        item.action, item.percent = Action.EXCLUDE, None
    # "나스닥만 30%로 올려줘"는 다른 것을 빼라는 말이 아니다
    item.only = (
        item.action is Action.INCLUDE
        and said in ("include", None)
        and item.percent in (None, 100)
        and bool(_ONLY.match(tail))
    )
    end = max(verb.end() if verb else 0, chosen.end() if chosen else 0, size_end)
    more = re.match(r"[가-힣]*", tail[end:]) if end else None
    return end + (more.end() if more else 0)


def _read_size(item: Mention, tail: str, said: str | None) -> int:
    """ "위주로", "조금"을 읽는다. 숫자로 말한 비중이 있으면 그것을 따른다."""
    if item.percent is not None:
        return 0
    if small := _SMALL.match(tail):
        item.size = Size.SMALL
        item.step = 1 if small["up"] else -1 if small["down"] else 0
        # "조금 빼줘"는 모두 빼 달라는 말이 아니다
        item.action, item.vague = Action.INCLUDE, False
        return small.end()
    if (main := _MAIN.match(tail)) and said != "exclude":
        item.size, item.action, item.vague = Size.MAIN, Action.INCLUDE, False
        return main.end()
    return 0


def _share_joined(items: list[Mention], joined: list[bool], text: str) -> None:
    """ "금이랑 달러 빼줘"의 "빼줘"는 금에도 걸린다."""
    for i in reversed(range(len(items) - 1)):
        if not joined[i]:
            continue
        item, following = items[i], items[i + 1]
        if item.action is None:
            item.action, item.quote = following.action, item.quote or item.word
        item.half = item.half or following.half
        if item.percent is None and item.size is None and not item.half:
            item.size, item.step = following.size, following.step
        stop = items[i + 2].start if i + 2 < len(items) else len(text)
        if item.percent is None and _EACH.search(text[following.end : stop]):
            item.percent, item.relative = following.percent, following.relative


def _link_replacement(items: list[Mention], text: str) -> None:
    """ "금 대신 은으로"의 은은 금의 자리를 이어받는다. 한 쌍일 때만 본다."""
    out = [m for m in items if m.kind is Kind.ETF and m.action is Action.EXCLUDE]
    come = [
        m
        for m in items
        if m.kind is Kind.ETF and m.action is Action.INCLUDE and m.percent is None
    ]
    if len(out) == len(come) == 1 and not come[0].rest and _REPLACING.search(text):
        come[0].replaces = out[0].word


# --- 금액 -----------------------------------------------------------------------

_MONTHLY_BEFORE = re.compile(
    r"(?:매달|매월|다달이|달마다|월마다|한\s*달에|(?<![가-힣\d])월(?![급세요]))[^,.]{0,12}$"
)
_PUT_IN = re.compile(
    r"\s*(?:정도|쯤|가량|어치)?\s*(?:을|를|으로|로|은|는|이|만|부터|이요|이에요|입니다)?\s*"
    r"(?:먼저|일단|한\s*번에|우선|여유가?|가지고)?\s*(?:넣|투자|시작|있|굴|담|할게|해\s*[줘주]|들고|준비)"
)
_CHANGE = re.compile(
    r"\s*(?:정도|만큼)?\s*(?:을|를|만)?\s*(?:(?P<more>더|추가로?)|(?P<up>올[려리릴렸]|높[여이일였]|늘[려리릴렸])|(?P<down>줄|낮|빼))"
)


# 투자할 돈이 아닌 금액
_NOT_INVESTED = re.compile(r"(?:빚|대출|월급|연봉|월세|생활비)[가-힣]{0,2}\s*$")
_REPLACED = re.compile(r"\s*(?:에서|중에?서?\s)")  # "500만원에서 700만원으로"의 500만원


@dataclass(frozen=True)
class SaidMoney:
    won: int
    quote: str
    monthly: bool
    put_in: bool  # 넣거나 가지고 있다고 말한 돈. "3천만원이 필요해요"는 아니다
    change: int  # 지금 값에서 늘리면 1, 줄이면 -1, 새 값이면 0


def read_money(text: str) -> Iterator[SaidMoney]:
    """문장 속 금액이 처음 넣는 돈인지, 매달 넣는 돈인지, 바꿀 폭인지 읽는다."""
    for a in find_amounts(text):
        after = text[a.end :]
        if _NOT_INVESTED.search(text[: a.start]) or _REPLACED.match(after):
            continue
        monthly = bool(
            _MONTHLY_BEFORE.search(text[: a.start]) or re.match(r"\s*씩", after)
        )
        change = _CHANGE.match(after)
        sign = 0
        if change:
            # "매달 30만원 더 넣을게요"는 적립을 새로 시작한다는 말일 수 있어 새 값으로 본다
            sign = -1 if change["down"] else int(bool(change["up"] or not monthly))
        yield SaidMoney(
            a.won,
            text[a.start : a.end].strip(),
            monthly,
            bool(_PUT_IN.match(after)),
            sign,
        )
