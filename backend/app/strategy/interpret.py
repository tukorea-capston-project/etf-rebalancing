"""문장 하나를 해석하는 흐름. 설계는 docs/strategy-schema.md 자연어 → 전략 변환.

1. 순위("거래대금 높은 섹터")와 성향("안정적으로")을 서버가 읽고 문장에서 지운다(wishes.py).
2. 남은 문장이 "채권 빼줘"처럼 서버가 끝까지 읽을 수 있는 말뿐이면 LLM을 부르지 않는다.
3. 아니면 LLM으로 해석한다(parse.py).
"""

import re
from typing import Any

from app.core.llm import LlmClient
from app.strategy.check import check_slots
from app.strategy.config import Catalog, Policy
from app.strategy.numbers import PERCENT, find_amounts, parse_months, without_numbers
from app.strategy.parse import parse_request
from app.strategy.parsed import (
    Intent,
    ParsedSlots,
    ParseResult,
    ProfileOutput,
    Said,
    SlotOutput,
)
from app.strategy.reader import Kind, read_mentions, read_money, without_mentions
from app.strategy.schema import Ranking
from app.strategy.wishes import Wishes, read_wishes


def interpret(
    client: LlmClient,
    text: str,
    *,
    catalog: Catalog,
    policy: Policy,
    known_slots: dict[str, Any] | None = None,
    last_question: str | None = None,
    ranking: Ranking | None = None,
) -> ParseResult:
    """문장을 해석한다. LLM이 필요한데 쓸 수 없으면 LlmError로 알린다."""
    wishes = read_wishes(text, policy.ranking, ranking)
    parsed = read_alone(
        wishes.rest, catalog=catalog, policy=policy, last_question=last_question
    ) or parse_request(
        client,
        wishes.rest,
        catalog=catalog,
        policy=policy,
        known_slots=known_slots,
        last_question=last_question,
    )
    _add_wishes(parsed, wishes)
    if Intent.CREATE in parsed.intents or Intent.EDIT in parsed.intents:
        parsed.notices += [
            f"“{said}”의 비중은 정하지 못했어요. “금 10%”처럼 숫자로 말씀해 주세요."
            for size, said in wishes.vague
            if size not in parsed.slots.sizes
        ]
    return parsed


def _add_wishes(parsed: ParseResult, wishes: Wishes) -> None:
    parsed.notices[:0] = wishes.notices
    if not wishes.found:
        return
    slots = parsed.slots
    if wishes.ranking:
        slots.ranking = Said(wishes.ranking, wishes.ranking_quote)
    slots.drop_ranking = wishes.drop_ranking
    slots.risk = wishes.risk_quote
    slots.drop_areas = [Said(area, quote) for area, quote in wishes.drop_areas]
    if wishes.only_area:
        slots.only_area = Said(*wishes.only_area)
    slots.main_areas = [Said(area, quote) for area, quote in wishes.main_areas]
    slots.ranking_main = wishes.ranking_main
    slots.only = slots.only or wishes.only
    if Intent.CREATE not in parsed.intents:
        parsed.intents = [
            Intent.CREATE,
            *(i for i in parsed.intents if i is not Intent.OUT_OF_SCOPE),
        ]


# 뜻을 바꾸지 않는 말. 이것 말고 남는 말이 있으면 서버가 다 읽지 못한 문장이다
_FILLER = re.compile(
    r"(?:포트폴리오|전략|구성|만들|만든|짜[줘주]|짜고|싶|해[줘주]|주세요|줘|할게|할래|하고|하는데|해서|해$"
    r"|조금|약간|살짝|꼭|나머지|남는|건$|거$|것|걸로|알아서|좀$|그냥|일단|우선|그리고|또$|이랑|랑$|비중|투자"
    r"|돈|자금|쓸$|쓰려|모을|모으|굴리|굴려|굴릴|시작|처음|한번|이번|저는|제가|나는|내가|요$|으로|로$"
    r"|있어|있는|가지고|종목|상품|ETF|이티에프|섞어|섞고|담|넣|추가|부탁|나눠|나누|맞춰|맞추|바꿔|바꾸"
    r"|올려|올리|늘려|늘리|줄여|줄이|낮춰|낮추|높여|높이|빼|제외|정도|쯤|씩|매달|매월|다달이|분기|반기"
    r"|매년|마다|한\s?번|뒤|후$|후에|동안|안에|은$|는$|이$|가$|을$|를$|도$|만$|에$|의$|대신|말고"
    r"|금액|투자금|초기|각각|모두|전부|다$|이에요|예요|입니다|이요|이고|인데|그대로|유지|더$|쪽|위주|중심"
    r"|비중이|넘게|이상|벗어|틀어|되돌|리밸런싱|확인|조정|여유|넘으면|밴드)"
    r"[가-힣]{0,6}"
)
_NEGATIVE = re.compile(r"(?<![가-힣])안\s|않|못|아니|없|말(?!고)|[?]")
_RATIO = re.compile(r"\d\s*(?:대|:)\s*\d")
_DAY = re.compile(r"\d\s*일(?![가-힣]*(?:동안|간))")
_HORIZON = re.compile(
    r"[^\s,.]*\s?(?:년|개월|달|해)(?:\s*반)?\s*(?:정도|쯤)?\s*(?:뒤|후|동안|안에|간(?![가-힣]))에?"
)
_REBALANCE = re.compile(r"맞춰|맞추|리밸런|되돌|조정|확인|벗어|틀어|밴드|마다")


def read_alone(
    text: str, *, catalog: Catalog, policy: Policy, last_question: str | None = None
) -> ParseResult | None:
    """LLM 없이 끝까지 읽을 수 있으면 읽은 결과, 조금이라도 남는 말이 있으면 None."""
    mentions = read_mentions(text, catalog)
    if (
        _NEGATIVE.search(text)
        or _RATIO.search(text)
        or _DAY.search(text)
        or any(m.kind is Kind.OTHER or m.action is None for m in mentions)
        or not _covered(text, catalog)
    ):
        return None
    rejected: list[str] = []
    notices: list[str] = []
    empty = SlotOutput(
        profile=ProfileOutput(**dict.fromkeys(ProfileOutput.model_fields)),
        asset_classes=[],
        cash=None,
        groups=[],
        etfs=[],
        rebalance=None,
    )
    slots = check_slots(text, empty, catalog, policy, rejected, notices, last_question)
    horizon = _HORIZON.search(text)
    if horizon and (months := parse_months(horizon.group())):
        slots.horizon_months = Said(months, horizon.group().strip())
    if not _all_used(text, slots, sum(m.percent is not None for m in mentions)):
        return None
    return ParseResult([Intent.CREATE], [], slots, rejected, [], notices)


def _covered(text: str, catalog: Catalog) -> bool:
    for expression in catalog.expressions:
        for word in expression.words:
            text = re.sub(rf"{re.escape(word)}[가-힣]*", " ", text)
    left = without_numbers(without_mentions(text, catalog))
    left = re.sub(r"[.,!~·/+&\"'“”()]", " ", left)
    return all(_FILLER.match(word) for word in left.split())


def _all_used(text: str, slots: ParsedSlots, percents: int) -> bool:
    """말한 금액·기간·비중을 모두 칸에 담았는지."""
    money = [slots.capital_krw, slots.monthly_contribution_krw]
    if len(list(find_amounts(text))) != sum(m is not None for m in money):
        return False
    if any(m.monthly for m in read_money(text)) and _REBALANCE.search(text):
        return False  # "매달"이 적립인지 주기인지 두 곳에 걸린다
    asks_rebalance = bool(_REBALANCE.search(text))
    if asks_rebalance and slots.rebalance is None:
        return False
    if parse_months(text) and not (slots.horizon_months or slots.rebalance):
        return False
    if slots.horizon_months and slots.rebalance:
        return False
    band = slots.rebalance is not None and slots.rebalance.value.band is not None
    said = len(re.findall(PERCENT, text))
    return said == percents or (band and said == percents + 1)
