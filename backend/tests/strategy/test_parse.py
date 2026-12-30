"""요청 해석 테스트. LLM은 정해 둔 답을 돌려주는 가짜를 쓴다."""

import json
from typing import Any

import pytest

from app.core.llm import Message
from app.strategy.config import load_catalog, load_policy, normalize
from app.strategy.numbers import parse_krw, parse_months, says_number
from app.strategy.parse import parse_request
from app.strategy.parsed import (
    Intent,
    OutOfScopeReason,
    ParsedSlots,
    ParseFailedError,
    ParseResult,
)
from app.strategy.schema import BandRebalance, Cycle, CycleRebalance, Goal, Region

EMPTY: dict[str, Any] = {
    "profile": {
        "goal": None,
        "horizon_months": None,
        "capital_krw": None,
        "monthly_contribution_krw": None,
        "monthly_contribution_day": None,
    },
    "asset_classes": [],
    "cash": None,
    "groups": [],
    "etfs": [],
    "rebalance": None,
}


class FakeLlm:
    model = "fake"

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[list[Message]] = []

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        self.asked.append(messages)
        answer = self.answers.pop(0)
        return (
            answer
            if isinstance(answer, str)
            else json.dumps(answer, ensure_ascii=False)
        )


CREATE = {"intent": ["포트폴리오생성"], "out_of_scope": []}


def parse(text: str, *answers: Any, **kwargs: Any) -> ParseResult:
    return parse_request(
        FakeLlm(*answers), text, catalog=load_catalog(), policy=load_policy(), **kwargs
    )


def fill(text: str, **changes: Any) -> tuple[ParsedSlots, list[str]]:
    result = parse(text, CREATE, EMPTY | changes)
    return result.slots, result.rejected


@pytest.mark.parametrize(
    ("text", "won"),
    [
        ("100만원", 1_000_000),
        ("1,000,000원", 1_000_000),
        ("1억 5천만 원", 150_000_000),
        ("천만원 있는데", 10_000_000),
        ("1억 2천", 120_000_000),
        ("1억 500", 105_000_000),
        ("1억 2천만원", 120_000_000),
        ("3만 5천원", 35_000),
        ("3천5백만원", 35_000_000),
        ("매달 30만원씩", 300_000),
        ("1.5억", 150_000_000),
        ("5000원", 5_000),
        ("1000000", 1_000_000),
        ("2년 뒤에 500만원", 5_000_000),
        ("100", None),
        ("많이", None),
        ("만약에", None),
    ],
)
def test_금액을_읽는다(text: str, won: int | None) -> None:
    assert parse_krw(text) == won


@pytest.mark.parametrize(
    ("text", "months"),
    [
        ("2년 뒤에", 24),
        ("18개월", 18),
        ("1년 6개월", 18),
        ("2년 반", 30),
        ("2045년도", None),
        ("2045년", None),
        ("나중에", None),
    ],
)
def test_기간을_읽는다(text: str, months: int | None) -> None:
    assert parse_months(text) == months


def test_숫자를_실제로_말했는지_확인한다() -> None:
    assert says_number("S&P 30%", 30)
    assert not says_number("S&P 30%", 3)


def test_문서_예시_문장을_해석한다() -> None:
    text = "100만원 있는데 2년 뒤에 전세금 보탤 돈이에요. S&P 그거 넣어주시고 반도체도 넣어주세요. 삼성전자도요"
    result = parse(
        text,
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": "삼성전자도요", "reason": "개별종목"}],
        },
        EMPTY
        | {
            "profile": EMPTY["profile"]
            | {
                "goal": {"quote": "전세금 보탤 돈", "value": "주택자금"},
                "horizon_months": {"quote": "2년 뒤에", "value": 24},
                "capital_krw": {"quote": "100만원", "value": 100},  # LLM이 틀려도
            },
            "etfs": [
                {
                    "quote": "S&P 그거 넣어주시고",
                    "name": "S&P",
                    "weight_percent": None,
                    "action": "포함",
                }
            ],
        },
    )

    slots = result.slots
    assert slots.goal and slots.goal.value is Goal.HOUSING
    assert slots.horizon_months and slots.horizon_months.value == 24
    assert (
        slots.capital_krw and slots.capital_krw.value == 1_000_000
    )  # 서버가 다시 읽는다
    # 모델이 반도체를 빠뜨려도 원문에서 찾아 더한다
    assert [e.name for e in slots.etfs] == ["S&P", "반도체"]
    assert result.out_of_scope[0].reason is OutOfScopeReason.STOCK
    assert [c.attempts for c in result.calls] == [1, 1]


def test_문장에_없는_근거와_말하지_않은_비중은_버린다() -> None:
    slots, rejected = fill(
        "S&P 넣어주세요",
        etfs=[
            {
                "quote": "S&P 넣어",
                "name": "S&P",
                "weight_percent": 40,
                "action": "포함",
            },
            {
                "quote": "나스닥 넣어",
                "name": "나스닥",
                "weight_percent": None,
                "action": "포함",
            },
        ],
    )
    assert [(e.name, e.percent) for e in slots.etfs] == [("S&P", None)]
    assert len(rejected) == 2


def test_없는_묶음_조합은_버린다() -> None:
    slots, rejected = fill(
        "인도 국채 넣어줘",
        groups=[
            {
                "quote": "인도 국채",
                "asset_class": "채권",
                "region": "신흥국",
                "sector": "국채",
                "action": "포함",
            }
        ],
    )
    assert not slots.groups and rejected


def test_리밸런싱_조건은_말하지_않은_값을_기본값으로_채운다() -> None:
    base = {
        "cycle": None,
        "day": None,
        "start_month": None,
        "band_abs_percent": None,
        "band_rel_percent": None,
    }
    slots, _ = fill(
        "3%p 벗어나면 맞춰줘",
        rebalance=base
        | {"quote": "3%p 벗어나면", "condition": "밴드", "band_abs_percent": 3},
    )
    assert slots.rebalance and isinstance(slots.rebalance.value, BandRebalance)
    assert slots.rebalance.value.band.model_dump() == {"abs": 0.03, "rel": 0.25}

    slots, _ = fill(
        "분기마다 맞춰줘",
        rebalance=base | {"quote": "분기마다", "condition": "주기", "cycle": "분기"},
    )
    assert slots.rebalance and isinstance(slots.rebalance.value, CycleRebalance)
    assert (slots.rebalance.value.day, slots.rebalance.value.start_month) == (1, 1)


def test_형식이_틀리면_오류를_알려_주고_두_번까지_다시_묻는다() -> None:
    llm = FakeLlm(
        "깨진 JSON", {"intent": ["없는종류"], "out_of_scope": []}, CREATE, EMPTY
    )
    result = parse_request(llm, "x", catalog=load_catalog(), policy=load_policy())
    assert result.calls[0].attempts == 3 and len(result.calls[0].errors) == 2
    assert "형식이 틀렸습니다" in llm.asked[1][-1].content

    with pytest.raises(ParseFailedError):
        parse("x", "1", "2", "3")


def test_단순질문은_칸_채우기를_부르지_않는다() -> None:
    result = parse("ETF가 뭐예요?", {"intent": ["단순질문"], "out_of_scope": []})
    assert result.intents == [Intent.QUESTION] and len(result.calls) == 1


def test_카탈로그_값을_프롬프트와_스키마에_넣는다() -> None:
    llm = FakeLlm(CREATE, EMPTY)
    parse_request(
        llm, "x", catalog=load_catalog(), policy=load_policy(), last_question="capital"
    )
    system, user = llm.asked[1]
    assert "신흥국" in system.content and "S&P500" in system.content
    assert "capital" in user.content


# --- 실제 qwen3.5:9b가 틀리게 낸 답(2026-12-26). 서버가 바로잡아야 한다 ---


def test_모델이_짐작한_지역은_버리고_별칭의_ETF로_넣는다() -> None:
    quote = "반도체도 넣어주세요"
    group = {
        "quote": quote,
        "asset_class": "주식",
        "region": "미국",
        "sector": "정보기술",
        "action": "포함",
    }
    slots, _ = fill(quote, groups=[group])
    assert [e.name for e in slots.etfs] == ["반도체"] and not slots.groups

    # 지역을 말했으면 그 지역의 별칭을 쓰고, 별칭이 없으면 묶음 그대로 둔다
    slots, _ = fill(f"미국 {quote}", groups=[group])
    assert [e.name for e in slots.etfs] == ["미국 반도체"]
    health = group | {"quote": "미국 헬스케어", "sector": "헬스케어"}
    slots, _ = fill("미국 헬스케어 넣어주세요", groups=[health])
    assert not slots.etfs and slots.groups[0].group.region is Region.US


def test_지역을_말하지_않은_업종은_국내로_둔다() -> None:
    slots, rejected = fill(
        "헬스케어 담고 싶어요",
        groups=[
            {
                "quote": "헬스케어",
                "asset_class": "주식",
                "region": None,
                "sector": "헬스케어",
                "action": "포함",
            }
        ],
    )
    assert slots.groups[0].group.region is Region.KOREA and not rejected


def test_ETF_비중을_자산군_비중으로_두_번_적으면_하나만_쓴다() -> None:
    def ac(quote: str, name: str, percent: int) -> dict[str, Any]:
        return {
            "quote": quote,
            "asset_class": name,
            "weight_percent": percent,
            "action": "포함",
        }

    slots, _ = fill(
        "S&P 40%, 나스닥 20%, 국채 40%",
        asset_classes=[
            ac("S&P 40%", "주식", 40),
            ac("나스닥 20%", "주식", 20),
            ac("국채 40%", "채권", 40),
        ],
        etfs=[
            {"quote": "S&P 40%", "name": "S&P", "weight_percent": 40, "action": "포함"},
            {
                "quote": "나스닥 20%",
                "name": "나스닥",
                "weight_percent": 20,
                "action": "포함",
            },
        ],
    )
    # "국채"는 별칭이 있어 자산군이 아니라 ETF로 들어간다
    assert not slots.asset_classes
    assert {e.name: e.percent for e in slots.etfs} == {
        "S&P": 40,
        "나스닥": 20,
        "국채": 40,
    }

    slots, _ = fill(
        "국내 채권 30%, 해외 채권 10%",
        asset_classes=[
            ac("국내 채권 30%", "채권", 30),
            ac("해외 채권 10%", "채권", 10),
        ],
    )
    assert [a.percent for a in slots.asset_classes] == [40]


def test_별칭이_있는_ETF를_담을_수_없다고_하면_바로잡는다() -> None:
    def etf(name: str) -> dict[str, Any]:
        return {"quote": name, "name": name, "weight_percent": None, "action": "포함"}

    result = parse(
        "비트코인이랑 나스닥 넣어줘",
        {
            "intent": ["범위밖"],
            "out_of_scope": [
                {"quote": "비트코인", "reason": "가상자산"},
                {"quote": "나스닥", "reason": "유니버스밖ETF"},
            ],
        },
        EMPTY | {"etfs": [etf("비트코인"), etf("나스닥")]},
    )
    assert [i.quote for i in result.out_of_scope] == ["비트코인"]
    assert Intent.CREATE in result.intents
    assert [e.name for e in result.slots.etfs] == ["나스닥"]

    # 담을 것이 남지 않으면 칸 채우기를 부르지 않는다
    result = parse(
        "레버리지 ETF로 가자",
        {
            "intent": ["범위밖"],
            "out_of_scope": [{"quote": "레버리지 ETF로", "reason": "레버리지인버스"}],
        },
    )
    assert len(result.calls) == 1


def said_etf(
    quote: str, name: str, percent: float | None = None, action: str = "포함"
) -> dict[str, Any]:
    return {"quote": quote, "name": name, "weight_percent": percent, "action": action}


def said_class(quote: str, name: str, percent: float | None) -> dict[str, Any]:
    return {
        "quote": quote,
        "asset_class": name,
        "weight_percent": percent,
        "action": "포함",
    }


def test_조사를_빼고_옮긴_근거와_검산이_맞는_나머지를_받는다() -> None:
    text = "주식은 70 정도, 나머지는 채권"
    slots, _ = fill(
        text,
        asset_classes=[
            said_class("주식 70", "주식", 70),
            said_class("나머지는 채권", "채권", 30),
        ],
    )
    assert [a.percent for a in slots.asset_classes] == [70, 30]

    slots, rejected = fill(
        text,
        asset_classes=[
            said_class("주식 70", "주식", 70),
            said_class("나머지는 채권", "채권", 40),  # 계산이 틀림
        ],
    )
    # 틀린 숫자는 버리고, 채권을 담아 달라는 말만 남긴다
    assert [a.percent for a in slots.asset_classes] == [70, None] and rejected

    slots, _ = fill("주식 170", asset_classes=[said_class("주식 70", "주식", 70)])
    assert not slots.asset_classes


def test_나머지는_미국_주식으로에서_미국을_잃지_않는다() -> None:
    slots, _ = fill(
        "금 10%랑 현금 5% 넣고 나머지는 미국 주식으로",
        cash={"quote": "현금 5%", "weight_percent": 5},
        etfs=[said_etf("금 10%", "금", 10)],
        asset_classes=[said_class("나머지는 미국 주식으로", "주식", 85)],
    )
    assert [(e.name, e.percent) for e in slots.etfs] == [
        ("미국 주식", None),
        ("금", 10),
    ]
    assert [a.percent for a in slots.asset_classes] == [85]


def test_말한_것과_다른_ETF_이름은_근거의_별칭으로_바꾼다() -> None:
    slots, _ = fill(
        "2차전지는 빼고", etfs=[said_etf("2차전지는 빼고", "반도체", action="제외")]
    )
    assert [e.name for e in slots.etfs] == ["2차전지"]


def test_업종_이름을_ETF로_적으면_묶음으로_바꾼다() -> None:
    slots, _ = fill(
        "미국 헬스케어랑 신흥국 주식도",
        etfs=[said_etf("미국 헬스케어", "헬스케어")],
        groups=[
            {
                "quote": "신흥국 주식도",
                "asset_class": "주식",
                "region": "신흥국",
                "sector": None,
                "action": "포함",
            }
        ],
    )
    assert not slots.etfs
    assert {g.group.label for g in slots.groups} == {
        "미국 주식 헬스케어",
        "신흥국 주식 시장대표",
    }


def test_반반은_50퍼센트씩이다() -> None:
    slots, _ = fill(
        "금이랑 달러 반반",
        etfs=[said_etf("금", "금", 50), said_etf("달러", "달러", 50)],
    )
    assert [e.percent for e in slots.etfs] == [50, 50]


def test_적립일을_리밸런싱_주기로_적으면_버린다() -> None:
    slots, rejected = fill(
        "매월 10일에 50만원씩 추가할게",
        rebalance={
            "quote": "매월 10일에",
            "condition": "주기",
            "cycle": "월",
            "day": 10,
            "start_month": None,
            "band_abs_percent": None,
            "band_rel_percent": None,
        },
    )
    assert slots.rebalance is None and rejected


def test_별칭을_개별종목이라고_해도_ETF를_잃지_않는다() -> None:
    result = parse(
        "S&P 넣어줘. 근데 S&P가 뭐예요?",
        {
            "intent": ["단순질문", "포트폴리오생성"],
            "out_of_scope": [{"quote": "근데 S&P가 뭐예요?", "reason": "개별종목"}],
        },
        EMPTY | {"etfs": [said_etf("S&P 넣어줘", "S&P")]},
    )
    assert not result.out_of_scope and [e.name for e in result.slots.etfs] == ["S&P"]


def test_담아_달라는_말을_질문으로_분류하면_바로잡는다() -> None:
    result = parse(
        "은행 쪽도 담고 싶어요",
        {"intent": ["단순질문"], "out_of_scope": []},
        EMPTY | {"etfs": [said_etf("은행 쪽도", "은행")]},
    )
    assert len(result.calls) == 2 and result.slots.etfs


def test_담을_수_없다고_알린_종목을_묶음으로_넣지_않는다() -> None:
    result = parse(
        "반도체도 넣어주세요. 삼성전자도요",
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": "삼성전자도요", "reason": "개별종목"}],
        },
        EMPTY
        | {
            "etfs": [said_etf("반도체도", "반도체")],
            "groups": [
                {
                    "quote": "삼성전자도요",
                    "asset_class": "주식",
                    "region": "국내",
                    "sector": "정보기술",
                    "action": "포함",
                }
            ],
        },
    )
    assert not result.slots.groups


def test_한_글자_별칭과_비슷한_이름도_잃지_않는다() -> None:
    result = parse(
        "금 10% 넣고 배당주도요",
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": "금 10%", "reason": "개별종목"}],
        },
        EMPTY
        | {
            "etfs": [
                said_etf("금 10%", "금", 10),
                said_etf("배당주도요", "고배당"),
                said_etf("배당주도요", "반도체"),  # 말하지 않은 ETF
            ]
        },
    )
    assert not result.out_of_scope
    assert [e.name for e in result.slots.etfs] == ["금", "배당주"]


def test_투자_대상_안에_있는지는_칸_채우기_결과를_따른다() -> None:
    def ask(text: str, quote: str, **slots: Any) -> ParseResult:
        return parse(
            text,
            {
                "intent": ["포트폴리오생성"],
                "out_of_scope": [{"quote": quote, "reason": "유니버스밖ETF"}],
            },
            EMPTY | slots,
        )

    europe = {
        "quote": "유럽 주식도",
        "asset_class": "주식",
        "region": "선진국",
        "sector": None,
        "action": "포함",
    }
    assert not ask("유럽 주식도 넣어줘", "유럽 주식도", groups=[europe]).out_of_scope
    # 담을 것을 찾지 못하면 담을 수 없다는 안내를 남긴다
    result = ask("곱버스 넣어줘", "곱버스", etfs=[said_etf("곱버스", "KOSPI200")])
    assert result.out_of_scope and not result.slots.etfs


def test_한_근거에_업종이_둘이면_각각_넣는다() -> None:
    def group(sector: str) -> dict[str, Any]:
        return {
            "quote": "헬스케어랑 은행 쪽도",
            "asset_class": "주식",
            "region": None,
            "sector": sector,
            "action": "포함",
        }

    slots, _ = fill(
        "헬스케어랑 은행 쪽도 담고 싶어요", groups=[group("헬스케어"), group("금융")]
    )
    assert [g.group.label for g in slots.groups] == ["국내 주식 헬스케어"]
    assert [e.name for e in slots.etfs] == ["은행"]


def test_모델이_빠뜨린_빼기를_원문에서_찾는다() -> None:
    slots, _ = fill("달러는 빼고 그 자리에 금 넣어주세요", etfs=[said_etf("금", "금")])
    assert [(e.name, e.action) for e in slots.etfs] == [
        ("금", "포함"),
        ("달러", "제외"),
    ]

    # 빼 달라는 것을 넣으라고 읽었으면 바로잡고, 이미 뺐으면 그대로 둔다
    for action in ("포함", "제외"):
        slots, _ = fill(
            "2차전지 빼줘", etfs=[said_etf("2차전지", "2차전지", action=action)]
        )
        assert [(e.name, e.action) for e in slots.etfs] == [("2차전지", "제외")]


def test_자산군_칸에_적은_별칭은_ETF로_옮긴다() -> None:
    slots, _ = fill(
        "미국 국채 30%, 금 20%, 나머지는 S&P로",
        asset_classes=[
            said_class("미국 국채 30%", "채권", 30),
            said_class("금 20%", "원자재", 20),
        ],
        etfs=[said_etf("나머지는 S&P로", "S&P", 50)],
    )
    assert {e.name: e.percent for e in slots.etfs} == {"금": 20, "S&P": 50}
    assert [(a.asset_class, a.percent) for a in slots.asset_classes] == [("채권", 30)]
    assert [g.group.label for g in slots.groups] == ["미국 채권 국채"]


def test_비중을_말했으면_제외가_아니다() -> None:
    item = said_class("회사채 비중을 25%로", "채권", 25) | {"action": "제외"}
    slots, _ = fill("회사채 비중을 25%로 바꿔줘", asset_classes=[item])
    assert [(e.name, e.percent, e.action) for e in slots.etfs] == [
        ("회사채", 25, "포함")
    ]
    assert not slots.asset_classes


def test_시작_월을_날짜로_적으면_원문에서_다시_읽는다() -> None:
    slots, _ = fill(
        "반년에 한 번 7월부터 비중 맞춰주세요",
        rebalance={
            "quote": "반년에 한 번 7월부터 비중 맞춰주세요",
            "condition": "주기",
            "cycle": "반기",
            "day": 7,
            "start_month": 1,
            "band_abs_percent": None,
            "band_rel_percent": None,
        },
    )
    assert slots.rebalance and isinstance(slots.rebalance.value, CycleRebalance)
    assert (slots.rebalance.value.day, slots.rebalance.value.start_month) == (1, 7)


def test_같은_묶음의_두_나라를_각각_담는다() -> None:
    def group(quote: str) -> dict[str, Any]:
        return {
            "quote": quote,
            "asset_class": "주식",
            "region": "신흥국",
            "sector": "시장대표",
            "action": "포함",
        }

    slots, _ = fill(
        "인도 주식이랑 베트남 주식", groups=[group("인도 주식"), group("베트남 주식")]
    )
    assert [e.name for e in slots.etfs] == ["인도 주식", "베트남 주식"]


def test_반반에서_빠뜨린_ETF를_더하고_현금을_뺀_나머지를_나눈다() -> None:
    slots, _ = fill(
        "현금 20% 남겨두고 코스피랑 나스닥 반반으로",
        cash={"quote": "현금 20%", "weight_percent": 20},
        etfs=[said_etf("코스피랑 나스닥 반반", "코스피", 50)],
    )
    assert [(e.name, e.percent) for e in slots.etfs] == [("코스피", 40), ("나스닥", 40)]


def test_기간을_말한_것을_시세예측이라고_하지_않는다() -> None:
    result = parse(
        "5년 뒤에 3천만원이 필요해요",
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [
                {"quote": "5년 뒤에 3천만원이 필요해요", "reason": "시세예측"}
            ],
        },
        EMPTY
        | {
            "profile": EMPTY["profile"]
            | {"horizon_months": {"quote": "5년 뒤에", "value": 60}}
        },
    )
    assert not result.out_of_scope


# --- 실제 qwen3.5:9b가 틀리게 낸 답(2026-12-26, 화면을 연결한 뒤) ---

BLANK_RULE: dict[str, Any] = {
    "cycle": None,
    "day": None,
    "start_month": None,
    "band_abs_percent": None,
    "band_rel_percent": None,
}


def edit(text: str, last_question: str | None = None, **changes: Any) -> ParseResult:
    """대화 중에 고치는 말."""
    return parse(
        text,
        {"intent": ["포트폴리오수정"], "out_of_scope": []},
        EMPTY | changes,
        known_slots={"ETF": ["나스닥", "금"]},
        last_question=last_question,
    )


def money(quote: str, value: float) -> dict[str, Any]:
    return {"quote": quote, "value": value}


def test_한글_금액을_100만원으로_바꾸지_않는다() -> None:
    profile = EMPTY["profile"] | {"capital_krw": money("팔백만원", 8_000_000)}
    slots = edit("팔백만원이요", "capital", profile=profile).slots
    assert slots.capital_krw and slots.capital_krw.value == 8_000_000


def test_읽지_못한_금액은_버리고_사용자에게_알린다() -> None:
    profile = EMPTY["profile"] | {"capital_krw": money("몇백만원", 1_000_000)}
    result = edit("몇백만원 정도요", "capital", profile=profile)
    assert result.slots.capital_krw is None and "몇백만원" in result.notices[0]


def test_고쳐_말한_금액을_읽었으면_못_읽었다고_하지_않는다() -> None:
    profile = EMPTY["profile"] | {"capital_krw": money("오백", 500_000)}
    result = edit("한 오백 정도요. 아 오백만원이요", "capital", profile=profile)
    assert result.slots.capital_krw and result.slots.capital_krw.value == 5_000_000
    assert not result.notices


def test_리밸런싱을_물었으면_맞춰_달라는_말이_없어도_답으로_받는다() -> None:
    rule = BLANK_RULE | {
        "quote": "6개월마다 해주세요",
        "condition": "주기",
        "cycle": "반기",
    }
    slots = edit("6개월마다 해주세요", "rebalance", rebalance=rule).slots
    assert slots.rebalance and isinstance(slots.rebalance.value, CycleRebalance)
    assert slots.rebalance.value.cycle is Cycle.HALF

    # 모델이 빠뜨려도 받는다. 물은 적이 없으면 리밸런싱으로 보지 않는다
    assert edit("6개월마다 해주세요", "rebalance").slots.rebalance
    assert not edit("6개월마다 해주세요", rebalance=rule).slots.rebalance


def test_주기는_모델의_값보다_원문을_따른다() -> None:
    rule = BLANK_RULE | {"condition": "주기", "cycle": "월"}
    said = "석 달에 한 번씩 맞춰주세요"
    slots = edit(said, "rebalance", rebalance=rule | {"quote": said}).slots
    assert slots.rebalance and isinstance(slots.rebalance.value, CycleRebalance)
    assert slots.rebalance.value.cycle is Cycle.QUARTER

    # 지원하지 않거나 알아들을 수 없는 주기는 비슷한 값으로 바꾸지 않고 알린다
    for said in ("두 달에 한 번 맞춰줘", "가끔 맞춰줘"):
        result = edit(said, "rebalance", rebalance=rule | {"quote": said})
        assert result.slots.rebalance is None and result.notices


def test_비중을_올려_달라는_말을_제외로_읽으면_바로잡는다() -> None:
    said = "나스닥 비중 35%로 올려줘"
    slots = edit(said, etfs=[said_etf(said, "나스닥", 35, "제외")]).slots
    assert [(e.name, e.percent, e.action) for e in slots.etfs] == [
        ("나스닥", 35, "포함")
    ]


def test_대신_바꿔_달라는_말의_양쪽을_모두_읽는다() -> None:
    said = "금 대신 은으로 바꿔줘"
    slots = edit(said, etfs=[said_etf(said, "은", None, "제외")]).slots
    assert {e.name: (e.action, e.replaces) for e in slots.etfs} == {
        "은": ("포함", "금"),
        "금": ("제외", None),
    }


def test_교체하는_말을_묶음으로_적어도_종목으로_되돌린다() -> None:
    said = "코스닥은 됐고 대신 조선을 10% 담아줘"
    group = {
        "quote": said,
        "asset_class": "주식",
        "region": "국내",
        "sector": "산업재",
        "action": "포함",
    }
    slots = edit(said, groups=[group | {"sector": "시장대표"}, group]).slots
    assert {e.name: (e.percent, e.action) for e in slots.etfs} == {
        "코스닥": (None, "제외"),
        "조선": (10, "포함"),
    }
    assert not slots.groups


def test_모델이_빠뜨린_제외와_나머지를_더한다() -> None:
    slots, _ = fill(
        "채권은 싫고 나스닥 45% 2차전지 15%, 남는 건 금으로",
        etfs=[
            said_etf("나스닥 45%", "나스닥", 45),
            said_etf("2차전지 15%", "2차전지", 15),
        ],
    )
    assert {e.name: e.percent for e in slots.etfs} == {
        "나스닥": 45,
        "2차전지": 15,
        "금": 40,
    }
    assert [(a.asset_class, a.action) for a in slots.asset_classes] == [
        ("채권", "제외")
    ]


def test_반반을_25퍼센트씩으로_적으면_바로잡는다() -> None:
    quote = "코스피200이랑 나스닥 반반"
    slots, _ = fill(
        f"{quote}으로 해줘",
        asset_classes=[said_class(quote, "주식", 50)],
        etfs=[said_etf(quote, "코스피200", 25), said_etf(quote, "나스닥", 25)],
    )
    assert [e.percent for e in slots.etfs] == [50, 50] and not slots.asset_classes


def test_비율로_말한_비중을_받는다() -> None:
    for text in ("주식 7 채권 3 비율로 해주세요", "주식 채권 7대3으로 해주세요"):
        quotes = ("주식 7", "채권 3") if "비율" in text else ("주식", "채권")
        slots, _ = fill(
            text,
            asset_classes=[
                said_class(quotes[0], "주식", 70),
                said_class(quotes[1], "채권", 30),
            ],
        )
        assert [a.percent for a in slots.asset_classes] == [70, 30]


def test_알아서_해_달라는_말을_주식이라고_짐작하지_않는다() -> None:
    result = parse(
        "현금 15%는 남겨두고 나머지는 알아서 해줘",
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": "나머지는 알아서 해줘", "reason": "개별종목"}],
        },
        EMPTY
        | {
            "cash": {"quote": "현금 15%", "weight_percent": 15},
            "asset_classes": [said_class("나머지는 알아서", "주식", 85)],
        },
    )
    assert result.slots.cash_percent and result.slots.cash_percent.value == 15
    assert not result.slots.asset_classes and not result.out_of_scope


@pytest.mark.parametrize(
    ("quote", "is_product"),
    [
        ("석 달에 한 번씩", False),
        ("팔백만원이요", False),
        ("6개월마다", False),
        ("육백만원으로 시작할게요", False),
        ("채권은 별로예요", False),
        ("한 오백 정도 생각해요", False),
        ("전세금 올려줄 돈", False),
        ("아이 학자금 마련", False),
        ("전세금으로 테슬라", True),
        ("삼성전자도요", True),
        ("엔비디아요", True),
        ("나머지는 알아서 해줘", False),
        ("테슬라랑 엔비디아", True),
        ("삼성전자 100만원", True),
        ("두산 10%", True),
        ("한전", True),
    ],
)
def test_숫자와_평범한_말은_개별종목이_아니다(quote: str, is_product: bool) -> None:
    result = parse(
        quote,
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": quote, "reason": "개별종목"}],
        },
        EMPTY,
    )
    assert bool(result.out_of_scope) is is_product


@pytest.mark.parametrize(
    ("text", "condition"),
    [("1년에 한 번이면 충분해요", "주기"), ("많이 벗어났을 때만 해주세요", "밴드")],
)
def test_되묻기의_답을_개별종목이라고_해도_안내를_띄우지_않는다(
    text: str, condition: str
) -> None:
    result = parse(
        text,
        {
            "intent": ["범위밖"],
            "out_of_scope": [{"quote": text, "reason": "개별종목"}],
        },
        EMPTY | {"rebalance": BLANK_RULE | {"quote": text, "condition": condition}},
        known_slots={"ETF": []},
        last_question="rebalance",
    )
    assert result.slots.rebalance and not result.out_of_scope
    assert result.slots.rebalance.value.condition == condition


@pytest.mark.parametrize(
    ("text", "quote", "reason", "told", "etfs"),
    [
        # 담을 수 있는 ETF를 가상자산이라고 한 것은 모델의 실수다
        ("금 빼고 달러 넣어줘", "달러", "가상자산", [], {"금": "제외", "달러": "포함"}),
        # 회사 이름에 든 업종을 ETF로 바꿔 담지 않는다
        ("현대자동차 사줘", "현대자동차", "개별종목", ["현대자동차"], {}),
        ("신한은행 담아줘", "신한은행", "개별종목", ["신한은행"], {}),
        # 섞어 말하면 담을 수 있는 것은 담고 나머지는 알린다
        (
            "나스닥이랑 테슬라 담아줘",
            "나스닥이랑 테슬라",
            "개별종목",
            ["나스닥이랑 테슬라"],
            {"나스닥": "포함"},
        ),
        (
            "코스피 인버스 넣어줘",
            "코스피 인버스",
            "레버리지인버스",
            ["코스피 인버스"],
            {},
        ),
    ],
)
def test_담을_수_있는_이름과_없는_이름을_가른다(
    text: str, quote: str, reason: str, told: list[str], etfs: dict[str, str]
) -> None:
    result = parse(
        text,
        {
            "intent": ["포트폴리오수정"],
            "out_of_scope": [{"quote": quote, "reason": reason}],
        },
        EMPTY,
        known_slots={"ETF": []},
    )
    assert [i.quote for i in result.out_of_scope] == told
    assert {e.name: e.action for e in result.slots.etfs} == etfs


@pytest.mark.parametrize("name", ["현대자동차", "코스피 레버리지"])
def test_모델이_다른_상품을_ETF로_적으면_담지_않고_알린다(name: str) -> None:
    result = edit(f"{name} 10% 담아줘", etfs=[said_etf(f"{name} 10%", name, 10)])
    assert not result.slots.etfs and name in result.notices[0]


def test_근거에_섞인_진짜_개별종목은_계속_알린다() -> None:
    text = "테슬라 넣고 분기마다 맞춰줘"
    result = parse(
        text,
        {
            "intent": ["포트폴리오생성"],
            "out_of_scope": [{"quote": "테슬라", "reason": "개별종목"}],
        },
        EMPTY | {"rebalance": BLANK_RULE | {"quote": text, "condition": "주기"}},
    )
    assert [i.quote for i in result.out_of_scope] == ["테슬라"]


def test_자산군과_ETF_칸에_나눠_적은_비중을_ETF로_합친다() -> None:
    slots, _ = fill(
        "인도 주식 15%하고 달러 25 정도",
        asset_classes=[
            said_class("인도 주식 15%", "주식", 15),
            said_class("달러 25", "통화", 25),
        ],
        etfs=[said_etf("인도 주식", "인도 주식"), said_etf("달러", "달러")],
    )
    assert not slots.asset_classes
    assert {e.name: e.percent for e in slots.etfs} == {"인도 주식": 15, "달러": 25}


def test_자산군을_ETF로_적으면_자산군으로_옮긴다() -> None:
    slots, _ = fill(
        "원자재는 빼고요", etfs=[said_etf("원자재는 빼고", "원자재", action="제외")]
    )
    assert not slots.etfs
    assert [(a.asset_class, a.action) for a in slots.asset_classes] == [
        ("원자재", "제외")
    ]


def test_개별종목만_말하면_포트폴리오_요청으로_보지_않는다() -> None:
    stocks: dict[str, Any] = {
        "intent": ["포트폴리오생성"],
        "out_of_scope": [{"quote": "테슬라랑 엔비디아", "reason": "개별종목"}],
    }
    assert parse("테슬라랑 엔비디아 담아줘", stocks, EMPTY).intents == [
        Intent.OUT_OF_SCOPE
    ]
    # 담을 수 있는 말이 하나라도 있으면 만든다
    result = parse("테슬라랑 엔비디아 담아줘. 오백만원 있어요", stocks, EMPTY)
    assert result.intents == [Intent.CREATE] and result.slots.capital_krw


def test_바꾸기_전_금액이나_매달_넣는_돈을_투자금으로_적으면_바로잡는다() -> None:
    def capital(text: str, quote: str) -> int | None:
        profile = EMPTY["profile"] | {"capital_krw": money(quote, 0)}
        said = edit(text, profile=profile).slots.capital_krw
        return said.value if said else None

    assert capital("투자금 500만원에서 700만원으로 늘려줘", "500만원") == 7_000_000
    assert capital("매달 30만원씩 넣을게", "30만원씩") is None


def test_ETF라고_붙여_불러도_한_번만_담는다() -> None:
    said = "나스닥 ETF 30% 담아줘"
    slots = edit(said, etfs=[said_etf(said, "나스닥 ETF", 30)]).slots
    assert [e.percent for e in slots.etfs] == [30]


def test_코스피200을_코스피로_바꾸지_않는다() -> None:
    group = {
        "quote": "코스피200 30%",
        "asset_class": "주식",
        "region": None,
        "sector": "시장대표",
        "action": "포함",
    }
    slots, _ = fill("코스피200 30% 담아줘", groups=[group])
    assert [(normalize(e.name), e.percent) for e in slots.etfs] == [("코스피200", 30)]


def test_숫자_없이_올려_달라고_하면_숫자를_물어본다() -> None:
    result = edit("나스닥 비중 좀 올려줘")
    assert "숫자로" in result.notices[0]


def test_고치는_말을_관계없는_말로_분류해도_놓치지_않는다() -> None:
    result = parse(
        "국채는 필요 없을 것 같아요",
        {"intent": ["부적절"], "out_of_scope": []},
        EMPTY,
        known_slots={"ETF": ["국채"]},
    )
    assert [(e.name, e.action) for e in result.slots.etfs] == [("국채", "제외")]


def test_모르는_말을_시장대표로_바꿔_담지_않고_알린다() -> None:
    """실제로 있던 오류: "거래대금이 높은 섹터"가 코스닥150으로 바뀌었다."""
    group = {
        "quote": "양자컴퓨터",
        "asset_class": "주식",
        "region": "미국",
        "sector": "시장대표",
        "action": "포함",
    }
    result = parse(
        "양자컴퓨터 넣어줘",
        {"intent": ["포트폴리오생성"], "out_of_scope": []},
        EMPTY | {"groups": [group]},
    )
    assert not result.slots.groups
    assert "양자컴퓨터" in result.notices[0]


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        ("장기 국채를 40%쯤 담아줘", "국채", ["장기 국채"]),
        ("미국 반도체 40% 담아줘", "반도체", ["미국 반도체"]),
        ("국채 40% 담아줘", "국채", ["국채"]),
    ],
)
def test_이름을_줄여_적어도_다른_ETF로_바꾸지_않는다(
    text: str, name: str, expected: list[str]
) -> None:
    quote = text.removesuffix(" 담아줘")
    etf = {"quote": quote, "name": name, "weight_percent": 40, "action": "포함"}
    slots, _ = fill(text, etfs=[etf])
    assert [(e.name, e.percent) for e in slots.etfs] == [(n, 40) for n in expected]


def test_모델이_자산군과_ETF로_나눠_적어도_한_번만_담는다() -> None:
    text = "장기 국채를 40%쯤 가져가고 나머지는 추천대로 해줘"
    slots, _ = fill(
        text,
        asset_classes=[
            {
                "quote": "장기 국채를 40%쯤 가져가고",
                "asset_class": "채권",
                "weight_percent": 40,
                "action": "포함",
            }
        ],
        etfs=[
            {
                "quote": "나머지는 추천대로",
                "name": "국채",
                "weight_percent": None,
                "action": "포함",
            }
        ],
    )
    assert [(e.name, e.percent) for e in slots.etfs] == [("장기 국채", 40)]
    assert slots.asset_classes == []


def test_해외라고_했는데_모델이_지역을_비우면_국내로_채우지_않는다() -> None:
    group = {
        "quote": "해외 주식",
        "asset_class": "주식",
        "region": None,
        "sector": None,
        "action": "포함",
    }
    slots, _ = fill("해외 주식 담아줘", groups=[group])
    assert [g.group.label for g in slots.groups] == ["미국 주식 시장대표"]


def test_빼_달라는_말을_담을_수_없는_상품으로_알리지_않는다() -> None:
    text = "채권은 지루해서 별로고 금 20으로 해줘요"
    wrong = {"quote": "채권은 지루해서 별로", "reason": "개별종목"}
    result = parse(text, CREATE | {"out_of_scope": [wrong]}, EMPTY)
    assert not result.out_of_scope
