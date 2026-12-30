"""사용자 말에서 금액·기간·비중 숫자를 읽는다. 숫자는 LLM이 아니라 코드가 계산한다.

아라비아 숫자("500만원")와 한글 숫자("오백만원", "석 달", "삼십 프로")를 모두 읽는다. 두 가지로
읽히는 말("투자금이천만원")은 짐작하지 않고 읽지 못한 것으로 둔다.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass

_DIGITS = {c: i for i, c in enumerate("일이삼사오육칠팔구", start=1)}
_SMALL = {"천": 1_000, "백": 100, "십": 10}
_COUNTS = {
    "한": 1,
    "두": 2,
    "세": 3,
    "석": 3,
    "네": 4,
    "넉": 4,
    "다섯": 5,
    "여섯": 6,
    "일곱": 7,
    "여덟": 8,
    "아홉": 9,
    "열": 10,
    "열한": 11,
    "열두": 12,
}

_ARABIC = r"\d[\d,]*(?:\.\d+)?"
_SINO = "[일이삼사오육칠팔구]"
# "금액이 천만원"의 "이"는 숫자가 아니다. 앞말에 붙은 한글 숫자는 숫자로 보지 않는다
_FREE_SINO = rf"(?<![가-힣]){_SINO}"
# 만보다 작은 수. "500", "3천5백", "천이백", "이십오"
_UNDER_MAN = (
    rf"(?:(?:{_ARABIC}\s?|{_FREE_SINO}|(?<=[천백십억만]){_SINO}"
    rf"|(?<=[억만]\s){_SINO})?[천백십]\s?)+(?:{_ARABIC}|{_SINO})?"
    rf"|{_ARABIC}|{_FREE_SINO}"
)
_NOT_MONEY = (
    r"(?!\s?(?:년|개월|달|일|월|번|회|주|%|퍼|프로)|[\d일이삼사오육칠팔구십백천])"
)
_AMOUNT = re.compile(
    rf"(?:(?P<eok>{_UNDER_MAN})\s?억\s?)?"
    rf"(?:(?P<man>{_UNDER_MAN})?\s?만\s?)?"
    rf"(?:(?P<rest>{_UNDER_MAN}){_NOT_MONEY})?"
    r"\s?(?P<won>원)?"
)


# "투자금이천만원"은 1천만 원인지 2천만 원인지 알 수 없고, "수천만원"은 어림수다
_UNCLEAR = re.compile(rf"{_SINO}$|(?<![가-힣]){_SINO}\s$|(?:수|몇)\s?$")


# "S&P500만 담아줘"의 "500만"은 금액이 아니라 지수 이름 뒤에 "만"이 붙은 말이다
_INDEX_NUMBER = re.compile(
    r"(?:S&P|에스앤피)\s?500만|나스닥\s?100만|코스피\s?(?:50|100|200)만|코스닥\s?150만"
    r"|니케이\s?225만|스탁스\s?50만|CSI\s?300만|Nifty\s?50만|니프티\s?50만|VN\s?30만",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Amount:
    """문장 속 금액 한 곳."""

    won: int
    start: int
    end: int


def _under_man(text: str) -> float:
    """만보다 작은 수를 읽는다. 형식은 _UNDER_MAN이 이미 확인했다."""
    total, number = 0.0, None
    for token in re.findall(rf"{_ARABIC}|[가-힣]", text):
        if token in _SMALL:
            total += (1.0 if number is None else number) * _SMALL[token]
            number = None
        else:
            number = (
                float(_DIGITS[token])
                if token in _DIGITS
                else float(token.replace(",", ""))
            )
    return total + (number or 0.0)


def find_amounts(text: str) -> Iterator[Amount]:
    """문장 속 금액을 앞에서부터 읽는다."""
    index_ends = {m.end() for m in _INDEX_NUMBER.finditer(text)}
    for m in _AMOUNT.finditer(text):
        before = text[: m.start()]
        if not m.group("won") and len(m.group().rstrip()) + m.start() in index_ends:
            continue
        if m.group()[:1] in _SMALL and _UNCLEAR.search(before):
            continue
        won = _won(m)
        if won:
            yield Amount(won, m.start(), m.end())


def _won(m: re.Match[str]) -> int | None:
    eok, man, rest, won = m.group("eok", "man", "rest", "won")
    has_man = "만" in m.group()
    if has_man and not eok and not won and (man is None or man in _DIGITS):
        return None  # "만약에", "이만"은 금액이 아니다
    total = _under_man(eok) * 100_000_000 if eok else 0.0
    if has_man:
        total += (_under_man(man) if man else 1.0) * 10_000
    if rest and (won or rest not in _DIGITS):  # "500만 이상"의 "이"는 2가 아니다
        value = _under_man(rest)
        if eok and not has_man and value < 10_000:
            value *= 10_000  # "1억 2천"은 1억 2천만 원이다
        total += value
    # 단위도 "원"도 없는 작은 숫자("100", "2년"의 2)는 금액인지 알 수 없다
    if not (eok or has_man or won) and (total < 10_000 or not rest):
        return None
    return int(total) or None


def parse_krw(text: str) -> int | None:
    """ "100만원", "1억 5천만 원", "오백만원"을 원 단위 정수로 바꾼다. 못 읽으면 None."""
    return next((a.won for a in find_amounts(text)), None)


_COUNT_WORDS = "|".join(sorted(_COUNTS, key=len, reverse=True))
_WHOLE = rf"(?<![가-힣])(?:(?:{_SINO}?[백십])+{_SINO}?|{_SINO})"
_YEARS = re.compile(
    rf"({_ARABIC}|{_WHOLE})\s*년(?!도)|(?<![가-힣])({_COUNT_WORDS})\s*해(?![가-힣]*[줘주])"
)
_MONTHS = re.compile(
    rf"({_ARABIC}|{_WHOLE})\s*(?:개월|달)|(?<![가-힣])({_COUNT_WORDS})\s*달"
)


# 개수. "3", "세", "삼"
COUNT = rf"(?:{_ARABIC}|{_COUNT_WORDS}|{_WHOLE})"


def read_count(text: str) -> int | None:
    """ "3개", "다섯 가지"의 개수."""
    m = re.match(rf"\s*(?:({_ARABIC})|({_COUNT_WORDS})|({_WHOLE}))", text)
    if not m:
        return None
    return _COUNTS[m.group(2)] if m.group(2) else round(_under_man(m.group()))


def _count(m: re.Match[str]) -> float:
    word = m.group(1) or m.group(2)
    return float(_COUNTS[word]) if m.group(2) else _under_man(word)


def parse_months(text: str) -> int | None:
    """ "2년 뒤", "1년 6개월", "2년 반", "석 달", "반년"을 개월 수로 바꾼다."""
    years, months = _YEARS.search(text), _MONTHS.search(text)
    if not years and not months:
        return 6 if re.search(r"반\s?년", text) else None
    total = _count(years) * 12 if years else 0.0
    if years and re.match(r"\s*반(?!드시)", text[years.end() :]):
        total += 6
    if months:
        total += _count(months)
    result = round(total)
    # "2045년" 같은 연도는 기간이 아니다
    return result if 0 < result <= 1200 else None


# 비중. "퍼"는 "10퍼" 같은 줄임말이다
PERCENT = rf"({_ARABIC}|{_WHOLE})\s*(?:%|퍼센트|프로|퍼)(?:\s*(?:p|포인트))?"
_SPOKEN = re.compile(rf"({_WHOLE})\s*(?:%|퍼|프로|일|월|개월|년)")
_RATIO = re.compile(rf"({_ARABIC}|{_WHOLE})\s*(?:대|:)\s*({_ARABIC}|{_SINO})(?!\d)")


_ENDING = re.compile(r"^[가-힣]+")
_SPOKEN_PERCENT = re.compile(PERCENT)
_DATE = re.compile(rf"(?:{_ARABIC}|{_WHOLE})\s*(?:일|월)(?![가-힣]*전)")


def read_number(word: str) -> float:
    """PERCENT가 찾은 숫자("30", "삼십")의 값."""
    return _under_man(word)


def says_number(text: str, number: float) -> bool:
    """그 숫자가 말 속에 실제로 있는지. LLM이 지어낸 비중을 거른다."""
    said = [_under_man(n) for n in re.findall(_ARABIC, text)]
    said += [_under_man(n) for n in _SPOKEN.findall(text)]
    return float(number) in said


def says_ratio(text: str, percent: float) -> bool:
    """ "6대4", "7:3"처럼 비율로 말한 비중인지."""
    for m in _RATIO.finditer(text):
        a, b = _under_man(m.group(1)), _under_man(m.group(2))
        if a + b in (10, 100) and percent in (100 * a / (a + b), 100 * b / (a + b)):
            return True
    return False


# --- 주기 -----------------------------------------------------------------------

_NAMED_PERIODS = (
    (r"매월|매달|다달이|달마다|월마다|(?<!\d)월\s?1회|(?<!\d)월에\s?한", 1),
    (r"분기", 3),
    (r"반기|반\s?년", 6),
    (r"매년|해마다|연마다|연\s?1회|연에\s?한|연\s?단위|연간", 12),
)
_TIMES = re.compile(rf"({_ARABIC}|{_COUNT_WORDS}|{_WHOLE})\s*(?:번|회|차례)")
_EVERY = rf"\s*(?:마다|에\s*(?:딱\s*)?(?:{_COUNT_WORDS}|\d)|간격|주기|단위|한\s?번)"


def parse_period(text: str) -> float | None:
    """되풀이하는 간격을 개월 수로. "매달" → 1, "석 달에 한 번" → 3, "1년에 두 번" → 6."""
    months, end = None, 0
    # "세 달마다"를 "달마다"로 읽지 않게 숫자로 말한 간격부터 본다
    for pattern, size in ((_MONTHS, 1), (_YEARS, 12)):
        for m in pattern.finditer(text):
            if months is None and re.match(_EVERY, text[m.end() :]):
                months, end = _count(m) * size, m.end()
    if months is None:
        months = next((n for p, n in _NAMED_PERIODS if re.search(p, text)), None)
    if months is None:
        return None
    times = _TIMES.search(text, end)
    if times:
        word = times.group(1)
        count = _COUNTS.get(word) or _under_man(word)
        months = months / count if count else months
    return months


def without_numbers(text: str) -> str:
    """금액·기간·비중·횟수를 붙은 조사까지 지운 말. 이름으로 볼 말이 남는지 볼 때 쓴다."""
    for a in reversed(list(find_amounts(text))):
        text = f"{text[: a.start]} {_ENDING.sub('', text[a.end :], count=1)}"
    for pattern in (_SPOKEN_PERCENT, _RATIO, _YEARS, _MONTHS, _TIMES, _DATE):
        text = re.sub(rf"(?:{pattern.pattern})[가-힣]*", " ", text)
    # 단위 없이 "오백"이라고만 한 말
    return re.sub(rf"(?<!\S)(?:{_SINO}|[십백천만억\d])+(?!\S)", " ", text)
