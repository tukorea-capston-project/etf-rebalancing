"""종목이나 비중이 아니라 "어떤 ETF를 원하는지"를 말한 부분을 읽는다.

"요즘 거래대금 높은 섹터"는 순위로, "안정적으로"는 성향으로 읽는다. 카탈로그에 없는 말이라 LLM에
맡기면 엉뚱한 묶음으로 바꾸므로, 여기서 먼저 읽고 문장에서 지운 뒤 나머지만 LLM에 넘긴다.
설계는 docs/strategy-schema.md 순위로 고르기, 성향.
"""

import re
from dataclasses import dataclass, field

from app.strategy.config import RankingPolicy
from app.strategy.numbers import COUNT, PERCENT, parse_months, read_count
from app.strategy.reader import PUT
from app.strategy.schema import (
    Area,
    AssetClass,
    Ranking,
    RankMetric,
    RankScope,
    Region,
    Size,
)

_VERY = r"(?:(?:제일|가장|좀|조금|많이|아주|꽤|잘|더)\s*)*"
_BIG = r"(?:높|많|크|큰|좋|상위|활발|순|기준|top)"
_METRICS: dict[RankMetric, str] = {
    RankMetric.TRADE_VALUE: (
        rf"거래\s*(?:대금|량|액)?\s*(?:이|가|은|는|도|을|를)?\s*{_VERY}{_BIG}"
        rf"|인기\s*(?:가|도)?\s*{_VERY}(?:있|많|좋|높|(?=섹터|업종|테마|종목|상품|ETF))"
        r"|핫한|핫\s*(?=섹터|업종|테마)|뜨거운|뜨는|뜨고|주목\s*받|각광\s*받"
        r"|(?:돈|자금)\s*(?:이|도)?\s*(?:많이\s*)?(?:몰리|몰린|들어오)"
    ),
    RankMetric.NET_ASSETS: (
        rf"(?:순자산|규모|덩치|시가총액|시총)\s*(?:이|가|은|는)?\s*{_VERY}{_BIG}"
    ),
    RankMetric.RISE: (
        rf"(?:수익률|수익|상승률|성과|성적|실적)\s*(?:이|가|은|는|도)?\s*{_VERY}{_BIG}"
        r"|(?:많이|제일|가장|잘|크게|쭉|계속)\s*(?:오른|오르는|오르고|올랐(?=던)|상승한|상승하는)"
        r"|잘\s*나가는|잘나가는|강세(?:인|를\s*보이는)?|상승세(?:인)?"
    ),
    RankMetric.FALL: (
        r"(?:많이|제일|가장|크게|쭉|계속)\s*(?:떨어진|떨어지는|빠진|내린|하락한|하락하는)"
        rf"|(?:하락률|낙폭)\s*(?:이|가|은|는)?\s*{_VERY}(?:높|크|큰|과대|상위|순)"
    ),
    RankMetric.CALM: (
        rf"변동성\s*(?:이|가|은|는|도)?\s*{_VERY}(?:낮|작|적)"
        r"|(?:덜|안)\s*(?:출렁|흔들)"
        r"|안정적인\s*(?=섹터|업종|테마|산업|ETF|종목)"
    ),
}
_METRIC = re.compile(
    "|".join(f"(?P<{m.name}>{p})" for m, p in _METRICS.items()), re.IGNORECASE
)
_RECENT = (
    rf"(?:{COUNT}\s*(?:개월|달|년)\s*(?:간|동안|사이)(?:에)?\s*|(?:요즘|요새|최근|지난|근래|현재|지금)(?:에|들어서?)?\s*"
    rf"(?:{COUNT}\s*(?:개월|달|년)\s*(?:간|동안|사이)?(?:에)?\s*)?)"
)
_REGION = r"(?P<{0}>국내|한국|미국|해외|외국)\s*(?:에서|의|주식)?\s*"
_SECTOR = r"섹터|업종|테마|산업|분야"
_THING = r"ETF|이티에프|종목|상품|주식"
_HOW_MANY = rf"{COUNT}\s*(?:개|가지|종목|곳|종)(?!월)"
_BEFORE = re.compile(
    rf"(?P<recent>{_RECENT})?(?:{_REGION.format('region')})?"
    rf"(?:(?P<sector>{_SECTOR})\s*)?(?:(?P<thing>{_THING})\s*)?(?:들|별로)?\s*"
    r"(?:중에서?도?|중|가운데|에서|를|을|은|는|이|가|도)?\s*"
    rf"(?P<recent2>{_RECENT})?{_VERY}$",
    re.IGNORECASE,
)
_AFTER = re.compile(
    # "높은", "높았던", "많은 편인", "거래대금 순으로"의 남은 말
    r"(?:[은는한인을던]|[았었]던|으로|서로|서대로)?\s*(?:편인|순으로|순서로|순서대로)?\s*"
    rf"(?:상위\s*|top\s*)?(?P<count1>{_HOW_MANY}|\d+(?=\s*(?:{_SECTOR}|{_THING})))?"
    rf"\s*(?:의\s*)?(?:{_REGION.format('region')})?"
    rf"(?:(?P<sector>{_SECTOR})\s*)?(?:의|별|들)?\s*(?:(?P<thing>{_THING}|(?:거|것|걸|곳|애)(?!\s*(?:같|아니|겠|보)))\s*)?"
    rf"(?:들)?\s*(?:상위\s*|top\s*)?(?P<count2>{_HOW_MANY})?\s*(?:정도|만큼|씩)?",
    re.IGNORECASE,
)
_NEW_COUNT = re.compile(
    rf"(?:{_SECTOR})(?:\s*(?:ETF|종목))?\s*(?:수|개수)?\s*(?:를|을|는|은)?\s*(?P<count>{_HOW_MANY})",
    re.IGNORECASE,
)
_DROP = re.compile(r"\s*(?:[은는도을를만])?\s*(?:빼|제외|말고|싫|됐|안\s*(?:담|넣)|없)")

# 성향
_SAFE = (
    r"안정적|안전하|안전한|안전\s*위주|보수적|원금\s*(?:은|을|이)?\s*(?:지키|지켜|보존|보장|안\s*잃|손실)"
    r"|위험(?:은|을|이|한\s*건|한\s*거)?\s*(?:낮|적|작|줄|싫|없|부담)"
    r"|손실(?:은|이|을)?\s*(?:싫|무서|적|작|줄|최소)|덜\s*위험|리스크(?:는|가|를)?\s*(?:낮|적|작|줄|싫)"
)
_BOLD = (
    r"공격적|적극적|위험(?:을|은)?\s*감수|고위험|고수익|하이\s*리스크"
    r"|수익(?:률)?(?:을|이|은|도)?\s*(?:크게|높게|높이|많이|극대화|최대)"
)
_MIDDLE = r"중립적|중간\s*(?:정도|위험)|적당한\s*(?:위험|리스크|수익)|위험은\s*적당"
_RISK = re.compile(
    # "안전한 채권"은 성향이 아니라 채권의 종류다(catalog.yaml의 별칭)
    r"(?!(?:안전한|안정적인)\s*(?:채권|국채))"
    rf"(?:좀\s*|조금\s*)?(?:더\s*)?(?:{_SAFE}|{_BOLD}|{_MIDDLE})[가-힣]*"
)

# 묶음보다 넓게 말한 범위. "미국 주식 빼줘"를 S&P500 하나로 읽지 않게 한다
_AREA_REGION = {
    "국내": Region.KOREA,
    "한국": Region.KOREA,
    "국장": Region.KOREA,
    "미국": Region.US,
    "미장": Region.US,
    "해외": Region.OVERSEAS,
    "외국": Region.OVERSEAS,
}
_AREA = (
    rf"(?<![가-힣])({'|'.join(_AREA_REGION)})\s*(?:(주식|증시|채권|시장|쪽|거|것)\s*)?"
)
_AREAS = rf"(?P<areas>{_AREA}(?:(?:이랑|랑|하고|과|와|,)\s*{_AREA})*)"
# "부담스러워서 빼고"의 이유. 다른 대상이 끼면("넣고 채권은 위험해서") 이유로 보지 않는다
_WHY = (
    r"(?:(?:(?![가-힣]*(?:고|은|는|을|를|도|며|만|랑)\s)[가-힣]+\s+){0,3}"
    r"[가-힣]+(?:서|니까|니|기\s*때문에)\s*)?"
)
_AREA_OUT = re.compile(
    rf"{_AREAS}(?:[은는도을를이])?\s*{_WHY}(?:다|전부|모두)?\s*"
    r"(?:(?:빼|제외하|없애)(?!지\s*(?:말|마|않))|뺄|제외|말고|싫|없이|안\s*(?:담|넣|할))[가-힣]*"
    r"(?:\s*(?:주세요|줘|싶[가-힣]*))?"
)
_AREA_ONLY = re.compile(
    rf"{_AREAS}(?:으로만|로만|만)(?![가-힣])"
    r"(?:\s*(?:담|넣|구성|투자|해|채우|채워|사|할|하고|만들|짜)[가-힣]*(?:\s*(?:주세요|줘|싶[가-힣]*))?|\s*$)"
)
_AREA_MAIN = re.compile(
    rf"{_AREAS}(?:(?:대형주|우량주|기업)\s*)?(?:를|을)?\s*(?:위주|중심)[가-힣]*"
    r"(?:\s*(?:담|넣|구성|투자|해|채우|채워|사|할|하고|만들|짜|좋)[가-힣]*(?:\s*(?:주세요|줘|싶[가-힣]*|좋[가-힣]*))?)?"
)
# 숫자 없이 말한 비중. "매달 조금씩 넣고 싶어"는 비중이 아니다
_VAGUE_WEIGHTS: tuple[tuple[Size | None, re.Pattern[str]], ...] = (
    (Size.MAIN, re.compile(r"[가-힣A-Za-z0-9&]+\s*(?:위주|중심)(?:로|으로)")),
    (
        Size.SMALL,
        re.compile(
            r"(?<!매달 )(?<!매월 )(?<!다달이 )(?:조금|약간|살짝)(?:씩만|씩|만)?\s*"
            rf"(?:더\s*)?(?={PUT})"
        ),
    ),
    (None, re.compile(r"(?<![가-힣])많이\s*(?:더\s*)?(?=섞|넣|담|추가)")),
)
_REST_WORD = re.compile(r"나머지|남는|남은|그\s*외|알아서")

# 데이터가 없어 고를 수 없는 기준
_UNSUPPORTED = (
    (
        re.compile(
            r"(?:수수료|보수|비용|운용\s*보수)\s*(?:가|는|이|도|은)?\s*"
            r"(?:제일|가장|좀|아주)?\s*(?:싼|낮은|저렴한|적은|작은)\s*(?:거|것|걸|ETF|종목)?"
        ),
        (
            "ETF 보수 자료가 없어 “{0}” 기준은 쓰지 못했어요. "
            "대신 같은 지수를 따르는 ETF가 여럿이면 비용이 적게 든 것을 고르고 있어요."
        ),
    ),
    (
        re.compile(
            r"월\s*배당(?:을|이|금)?\s*(?:주는|나오는)?|(?:매달|매월)\s*배당[가-힣]*(?:\s*(?:주는|나오는|받[가-힣]*))?"
        ),
        (
            "분배금을 매달 주는지 알 수 있는 자료가 없어 “{0}” 조건은 반영하지 못했어요. "
            "고배당 ETF를 원하시면 “고배당 넣어줘”라고 말씀해 주세요."
        ),
    ),
)


@dataclass
class Wishes:
    rest: str  # 읽은 부분을 지운 문장
    ranking: Ranking | None = None
    ranking_quote: str = ""
    drop_ranking: bool = False
    only: bool = False  # "거래대금 높은 섹터로만"
    risk_quote: str | None = None
    drop_areas: list[tuple[Area, str]] = field(default_factory=list)
    only_area: tuple[Area, str] | None = None
    main_areas: list[tuple[Area, str]] = field(default_factory=list)  # "해외 위주로"
    ranking_main: bool = False  # "거래대금 높은 섹터 위주로"
    # 숫자 없이 말한 비중. 어디에 걸리는지 읽지 못하면 알린다(interpret.py)
    vague: list[tuple[Size | None, str]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)

    @property
    def found(self) -> bool:
        return bool(
            self.ranking
            or self.drop_ranking
            or self.risk_quote
            or self.drop_areas
            or self.only_area
            or self.main_areas
        )


def read_wishes(
    text: str, policy: RankingPolicy, current: Ranking | None = None
) -> Wishes:
    wishes = Wishes(text)
    _read_ranking(wishes, policy, current)
    for pattern, message in _UNSUPPORTED:
        if m := pattern.search(wishes.rest):
            wishes.notices.append(message.format(m.group().strip()))
            end = _after_particle(wishes.rest, m.end())
            wishes.rest = _cut(wishes.rest, m.start(), end)
    if (m := _RISK.search(wishes.rest)) and not _asked(wishes.rest, m.end()):
        wishes.risk_quote = m.group().strip()
        wishes.rest = _cut(wishes.rest, m.start(), m.end())
    _read_areas(wishes)
    if not re.search(PERCENT, wishes.rest):
        wishes.vague = [
            (size, m.group().strip())
            for size, pattern in _VAGUE_WEIGHTS
            if (m := pattern.search(wishes.rest)) and not _asked(wishes.rest, m.end())
        ]
    return wishes


def _read_areas(wishes: Wishes) -> None:
    while (m := _AREA_OUT.search(wishes.rest)) and not _asked(wishes.rest, m.end()):
        quote = m.group().strip()
        wishes.drop_areas += [(a, quote) for a in _areas(m["areas"])]
        wishes.rest = _cut(wishes.rest, m.start(), m.end())
    m = _AREA_ONLY.search(wishes.rest)
    if m and not _REST_WORD.search(wishes.rest) and not _asked(wishes.rest, m.end()):
        wishes.only_area = _areas(m["areas"])[0], m.group().strip()
        wishes.rest = _cut(wishes.rest, m.start(), m.end())
    m = _AREA_MAIN.search(wishes.rest)
    if m and not _asked(wishes.rest, m.end()):
        quote = m.group().strip()
        wishes.main_areas = [(a, quote) for a in _areas(m["areas"])]
        wishes.rest = _cut(wishes.rest, m.start(), m.end())
    said = [*wishes.main_areas, *([wishes.only_area] if wishes.only_area else [])]
    if (
        len(said) == 1
        and wishes.ranking
        and not re.search("|".join(_AREA_REGION), wishes.ranking_quote)
    ):
        # "해외 주식 위주로 잘나가는 섹터"의 섹터는 국내가 아니다
        wishes.ranking = wishes.ranking.model_copy(update={"region": said[0][0].region})


def _areas(text: str) -> list[Area]:
    """ "국내랑 미국 주식"의 주식은 국내에도 걸린다."""
    found: list[Area] = []
    asset_class: AssetClass | None = None
    for m in reversed(list(re.finditer(_AREA, text))):
        word, what = m.group(1), m.group(2)
        if word in ("국장", "미장") or what in ("주식", "증시"):
            asset_class = AssetClass.STOCK
        elif what == "채권":
            asset_class = AssetClass.BOND
        found.insert(0, Area(asset_class=asset_class, region=_AREA_REGION[word]))
    return found


def _cut(text: str, start: int, end: int) -> str:
    return re.sub(r"\s{2,}", " ", f"{text[:start]} {text[end:]}").strip()


# 읽은 부분 뒤에 남는 조사. "섹터 위주로 짜줘"의 "위주로"
_LEFT = re.compile(
    r"\s*(?:위주|중심)?(?:으로만|로만|으로|로|만|이랑|랑|하고|과|와|을|를|도|에|은|는)?(?:이?요)?(?![가-힣])"
)


def _after_particle(text: str, at: int) -> int:
    m = _LEFT.match(text, at)
    return m.end() if m else at


def _asked(text: str, at: int) -> bool:
    """ "거래대금이 높은 섹터가 뭐예요?"는 담아 달라는 말이 아니다."""
    end = re.search(r"[.!?\n]", text[at:])
    return bool(end) and end.group() == "?"


def _read_ranking(
    wishes: Wishes, policy: RankingPolicy, current: Ranking | None
) -> None:
    text = wishes.rest
    for m in _METRIC.finditer(text):
        before = _BEFORE.search(text[: m.start()])
        after = _AFTER.match(text, m.end())
        assert before and after
        sector = before["sector"] or after["sector"]
        if not (sector or before["thing"] or after["thing"]):
            continue  # "수익률 높게 해줘"는 무엇을 줄 세울지 말하지 않았다
        if _asked(text, after.end()):
            continue
        end = after.end()
        start = before.start()
        quote = text[start:end].strip()
        if _DROP.match(text, end):
            wishes.drop_ranking = bool(current)
            if not current:
                wishes.notices.append(
                    f"“{quote}”처럼 순위로 빼는 것은 아직 지원하지 않아요. "
                    "뺄 ETF나 업종 이름을 말씀해 주세요."
                )
        else:
            metric = RankMetric[m.lastgroup or ""]
            said = after["count1"] or after["count2"]
            place = before["region"] or after["region"]
            recent = before["recent2"] or before["recent"] or ""
            months = parse_months(recent)
            count = read_count(said) if said else None
            if months and months > 24:
                wishes.notices.append(
                    "순위는 최근 2년까지만 계산할 수 있어 2년으로 계산했어요."
                )
            if count and count > 10:
                wishes.notices.append("ETF는 최대 10개까지라 10개로 골랐어요.")
            wishes.ranking = Ranking(
                metric=metric,
                scope=RankScope.SECTOR if sector else RankScope.ALL,
                region=_region(place, bool(sector)),
                count=min(max(count or policy.default_count, 1), 10),
                months=min(months, 24)
                if months and metric is not RankMetric.NET_ASSETS
                else None,
            )
            wishes.ranking_quote = quote
        left = _after_particle(text, end)
        wishes.only = bool(wishes.ranking) and "만" in text[end:left]
        wishes.ranking_main = (
            wishes.ranking is not None
            and wishes.ranking.scope is RankScope.SECTOR
            and bool(re.search("위주|중심", text[end:left]))
        )
        wishes.rest = _cut(text, start, left)
        return
    if current and (m := _NEW_COUNT.search(text)):
        # 순위로 고른 뒤의 "섹터 5개로 늘려줘"
        count = min(max(read_count(m["count"]) or current.count, 1), 10)
        wishes.ranking = current.model_copy(update={"count": count})
        wishes.ranking_quote = m.group().strip()
        wishes.rest = _cut(text, m.start(), _after_particle(text, m.end()))


def _region(word: str | None, sector: bool) -> Region | None:
    if word in ("미국",):
        return Region.US
    if word in ("해외", "외국"):
        return Region.OVERSEAS
    # 지역을 말하지 않은 업종은 국내로 본다(docs/strategy-schema.md 원문 확인)
    return Region.KOREA if word or sector else None
