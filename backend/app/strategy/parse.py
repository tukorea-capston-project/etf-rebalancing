"""요청 해석: 사용자 문장 → 칸. 설계는 docs/strategy-schema.md 자연어 → 전략 변환.

LLM은 카탈로그 안에서 값을 고르고 근거 원문(quote)을 옮겨 적기만 한다. 종목코드는 서버가 별칭으로
찾고, 금액·기간은 서버가 원문에서 다시 계산하며, 원문에 없는 숫자는 버린다. 넣고 빼는 말과 비중은
원문에서 읽은 값(reader.py)으로 확인하고 고친다.
"""

import json
import re
from typing import Any

from pydantic import ValidationError

from app.core.llm import LlmClient, Message
from app.strategy.check import BAND_WORD, alias_in, check_slots, quoted
from app.strategy.config import Catalog, Policy, normalize
from app.strategy.numbers import parse_krw, parse_months, parse_period, without_numbers
from app.strategy.parsed import (
    Intent,
    IntentOutput,
    LlmCall,
    OutOfScopeReason,
    ParsedSlots,
    ParseFailedError,
    ParseResult,
    SlotOutput,
)
from app.strategy.prompts import PROMPT_VERSION, intent_prompt, slot_prompt
from app.strategy.reader import read_mentions, without_mentions
from app.strategy.schema import Model


def _call[M: Model](
    client: LlmClient, task: str, output: type[M], messages: list[Message], retries: int
) -> tuple[M, LlmCall]:
    """형식이 틀리면 오류를 알려 주고 다시 요청한다."""
    schema = output.model_json_schema()
    errors: list[str] = []
    talk = list(messages)
    for attempt in range(1, retries + 2):
        content = client.chat(talk, schema)
        try:
            parsed = output.model_validate_json(content)
        except ValidationError as e:
            message = "; ".join(
                f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                for err in e.errors()[:5]
            )
            errors.append(message)
            talk = [
                *messages,
                Message("assistant", content),
                Message(
                    "user", f"형식이 틀렸습니다. 고쳐서 JSON만 다시 쓰세요. {message}"
                ),
            ]
            continue
        call = LlmCall(
            task,
            client.model,
            PROMPT_VERSION,
            attempt,
            errors,
            parsed.model_dump(mode="json"),
        )
        return parsed, call
    raise ParseFailedError(
        "말씀을 이해하지 못했습니다. 문장을 조금 바꿔 다시 입력해 주세요."
    )


def parse_request(
    client: LlmClient,
    text: str,
    *,
    catalog: Catalog,
    policy: Policy,
    known_slots: dict[str, Any] | None = None,
    last_question: str | None = None,
) -> ParseResult:
    """문장을 두 단계로 해석한다. 연결 실패와 형식 오류는 LlmError로 알린다."""
    retries = policy.dialog.max_llm_retries
    first, first_call = _call(
        client,
        "parse_intent",
        IntentOutput,
        [Message("system", intent_prompt(catalog)), Message("user", text)],
        retries,
    )
    calls = [first_call]
    rejected: list[str] = []
    notices: list[str] = []
    # 담을 수 있는 ETF나 숫자를 담을 수 없다고 한 것은 모델의 실수다. "나스닥이랑 테슬라"처럼
    # 섞어 적었으면 담을 수 있는 이름을 지우고도 이름이 남는지 본다
    out_of_scope = [
        i
        for i in first.out_of_scope
        if quoted(text, i.quote)
        and not (
            i.reason in _PRODUCT_REASONS
            and not _names_product(without_mentions(i.quote, catalog))
        )
    ]
    intents = list(dict.fromkeys(first.intent))
    if intents == [Intent.OUT_OF_SCOPE]:
        # 담을 수 없는 말을 빼고도 담을 ETF가 남으면 생성 요청으로 본다
        rest = normalize(text)
        for item in out_of_scope:
            rest = rest.replace(normalize(item.quote), " ")
        if alias_in(rest, catalog):
            intents.append(Intent.CREATE)
    if intents == [Intent.QUESTION] and _REQUEST.search(text) and "?" not in text:
        intents.append(Intent.CREATE)
    if (
        known_slots is not None
        and not _asks_portfolio(intents)
        and any(m.action for m in read_mentions(text, catalog))
    ):
        # 고치는 중에 "국채는 필요 없을 것 같아요"를 관계없는 말로 분류하는 일이 있다
        intents.append(Intent.EDIT)
    slots = ParsedSlots()
    if _asks_portfolio(intents) or last_question:
        context = json.dumps(
            {"지금까지 채운 칸": known_slots or {}, "직전 질문": last_question},
            ensure_ascii=False,
        )
        second, second_call = _call(
            client,
            "parse_request",
            SlotOutput,
            [
                Message("system", slot_prompt(catalog)),
                Message("user", f"{context}\n\n사용자 문장: {text}"),
            ],
            retries,
        )
        calls.append(second_call)
        # 담을 수 없다고 이미 알린 것은 ETF나 묶음으로 다시 넣지 않는다. 단, 투자 대상 안에
        # 있는지는 모델이 알 수 없으므로 "유니버스밖"은 칸 채우기 결과를 우선한다
        blocked = [
            normalize(without_mentions(i.quote, catalog))
            for i in out_of_scope
            if i.reason is not OutOfScopeReason.OUTSIDE_ETF
        ]
        second.etfs = [
            e for e in second.etfs if not any(normalize(e.name) in b for b in blocked)
        ]
        second.groups = [
            g
            for g in second.groups
            if not any(normalize(g.quote) in b for b in blocked)
        ]
        slots = check_slots(
            text, second, catalog, policy, rejected, notices, last_question, blocked
        )
        used = [x.quote for x in [*slots.etfs, *slots.groups]]
        out_of_scope = [i for i in out_of_scope if not _is_value(i.quote, slots)]
        # "5년 뒤에 3천만원이 필요해요"는 시세예측이 아니라 기간을 말한 것이다
        if slots.horizon_months:
            out_of_scope = [
                i
                for i in out_of_scope
                if i.reason is not OutOfScopeReason.FORECAST
                or not quoted(i.quote, slots.horizon_months.quote)
            ]
        out_of_scope = [
            i
            for i in out_of_scope
            if i.reason is not OutOfScopeReason.OUTSIDE_ETF
            or not any(quoted(i.quote, q) or quoted(q, i.quote) for q in used)
        ]
    if known_slots is None and out_of_scope and slots == ParsedSlots():
        # "테슬라 담아줘"처럼 담을 수 없는 말뿐이면 기본 묶음으로 시작하지 않고 이유를 알린다
        intents = [i for i in intents if i not in (Intent.CREATE, Intent.EDIT)]
        if Intent.OUT_OF_SCOPE not in intents:
            intents.append(Intent.OUT_OF_SCOPE)
    return ParseResult(
        intents=intents,
        out_of_scope=out_of_scope,
        slots=slots,
        rejected=rejected,
        calls=calls,
        notices=notices,
    )


def _asks_portfolio(intents: list[Intent]) -> bool:
    return Intent.CREATE in intents or Intent.EDIT in intents


# --- 요청 종류 확인 ---------------------------------------------------------------


# 담거나 바꿔 달라는 말
_REQUEST = re.compile(r"담|넣|빼|맞춰|굴리|투자|바꿔|올려|늘려|줄여|낮춰|추가")

# 상품 이름이 아닌 말. 모델이 "나머지는 알아서 해줘"를 개별종목이라고 하는 일이 있다
_PLAIN = re.compile(
    r"나머지|남[는은]|별로|필요|관심|그만|정리|너무|요즘|알아서|적당|골고루|전부|모두|그냥|일단|조금|많이|비중|투자|금액|돈|현금"
    r"|주식|채권|원자재|해외|국내|미국|처음|매[달월년]|분기|넣|담|빼|싫|됐|말고|대신|바꿔|맞춰"
    r"|굴[리려]|해[줘주]|하고|좀|으로|정도|근데|그런데|그리고|이랑"
    # 돈을 쓸 곳. "전세금 올려줄 돈"은 회사 이름이 아니다
    r"|전세|월세|보증금|집값|등록금|학비|학자금|결혼|노후|목돈|여윳돈|올려|마련|모[으은을]"
    r"|(?:모아|아이들?|자녀|부모님?)(?![가-힣])"
)
# 상품 이름을 가리키는 이유. 레버리지와 시세예측은 "코스피 인버스"처럼 ETF 이름이 섞여도 맞다
_PRODUCT_REASONS = (
    OutOfScopeReason.OUTSIDE_ETF,
    OutOfScopeReason.STOCK,
    OutOfScopeReason.CRYPTO,
)
# "시작할게요", "별로예요"처럼 이름이 아닌 풀이말. "삼성전자도요"는 남긴다
_PREDICATE = re.compile(
    r"(?:해|예|에|게|네|세|어|래|죠)요$|[니한간]다$|죠$|고$|서$|줘$|^아니$"
)


def _is_value(quote: str, slots: ParsedSlots) -> bool:
    """이미 칸에 넣은 금액·기간·주기인지. "1년에 한 번이면 충분해요"는 상품 이름이 아니다."""
    if re.search(r"담|넣|사[고줘]", quote):
        return False
    reads = parse_krw(quote) or parse_months(quote) or parse_period(quote)
    values = (slots.capital_krw, slots.horizon_months, slots.rebalance)
    return bool(reads or BAND_WORD.search(quote)) and any(
        v and quoted(v.quote, quote) for v in values
    )


def _names_product(quote: str) -> bool:
    """평범한 말과 숫자를 빼고도 이름으로 볼 말이 남는지."""
    return any(
        len(w) >= 2 and not _PLAIN.match(w) and not _PREDICATE.search(w)
        for w in re.sub(r"[.,!?]", " ", without_numbers(quote)).split()
    )
