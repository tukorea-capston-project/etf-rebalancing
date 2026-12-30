"""LLM 없이 읽는 문장과, 그 해석이 초안에 반영되는지 테스트."""

from datetime import date, datetime
from typing import Any

import pytest

from app.core.llm import LlmUnavailableError, Message
from app.market_data.panel import PricePanel
from app.strategy.build import DraftBuilder
from app.strategy.config import load_catalog, load_policy
from app.strategy.confirm import confirm
from app.strategy.draft import Draft, DraftStatus
from app.strategy.edit import EtfDirectory, answer_question, apply_message, new_draft
from app.strategy.interpret import interpret, read_alone
from app.strategy.reader import Action, read_mentions
from app.strategy.schema import AssetClass, HoldingSource, Region, Size
from app.strategy.universe import Universe, load_universe_rules, select_universe
from tests.demo_data import DEMO_ETFS
from tests.synthetic import make_panel

CATALOG, POLICY = load_catalog(), load_policy()


class NoLlm:
    model = "off"

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        raise LlmUnavailableError("LLM을 불렀다")


@pytest.fixture(scope="module")
def market() -> tuple[PricePanel, Universe]:
    panel = make_panel(DEMO_ETFS, date(2022, 11, 1), date(2024, 12, 31), seed=11)
    t = len(panel.days) - 1
    return panel, select_universe(panel, t, load_universe_rules(), 104)


class Talk:
    """LLM 없이 문장을 차례로 말한다."""

    def __init__(self, panel: PricePanel, universe: Universe) -> None:
        self.universe = universe
        self.directory = EtfDirectory.from_panel(panel, universe.t, CATALOG)
        self.builder = DraftBuilder(panel, universe, CATALOG, POLICY)
        self.draft: Draft = new_draft("dr_1", CATALOG, POLICY)
        self.asked: list[str] = []

    def say(self, text: str, **answers: str) -> Draft:
        draft = self.draft
        ranking = draft.slots.ranking
        parsed = interpret(
            NoLlm(),
            text,
            catalog=CATALOG,
            policy=POLICY,
            ranking=ranking.value if ranking else None,
        )
        apply_message(draft, text, parsed, self.directory, self.universe)
        self.builder.advance(draft)
        answers = {"capital": "1000만원", "rebalance": "밴드"} | answers
        while question := draft.open_question:
            self.asked.append(question.question_key)
            answer_question(draft, answers[question.question_key], POLICY)
            self.builder.advance(draft)
        assert draft.status is DraftStatus.READY
        return draft

    def names(self, source: HoldingSource | None = None) -> set[str]:
        return {
            h.name.removeprefix("예시 ")
            for h in self.draft.holdings
            if source in (None, h.source)
        }


@pytest.fixture
def talk(market: tuple[PricePanel, Universe]) -> Talk:
    return Talk(*market)


def test_거래대금_높은_섹터를_말한_대로_담고_이어서_고친다(talk: Talk) -> None:
    text = "요즘 거래대금이 높은 섹터 etf넣어서 포트폴리오 만들고 싶어"
    draft = talk.say(text)
    ranked = [h for h in draft.holdings if h.source is HoldingSource.RANKED]
    assert len(ranked) == POLICY.ranking.default_count
    assert all(h.group.sector != "시장대표" for h in ranked)
    # 말하지 않은 기본 주식 묶음은 섞지 않는다
    stocks = [h for h in draft.holdings if h.group.asset_class is AssetClass.STOCK]
    assert stocks == ranked
    assert draft.confirm_text and "평균 거래대금이 큰 순서로 3개" in draft.confirm_text
    assert draft.construction and len(draft.construction.ranked) == 3

    talk.say("채권 빼줘")
    assert talk.names() == talk.names(HoldingSource.RANKED)
    talk.say("섹터 5개로 늘려줘")
    assert len(talk.names(HoldingSource.RANKED)) == 5
    quote = draft.slots.ranking and draft.slots.ranking.quote
    assert quote and "거래대금" in quote and "5개" in quote
    talk.say("금 10% 넣어줘")
    assert {h.name: h.percent for h in draft.holdings}["예시 금현물"] == 10
    talk.say("채권도 넣어줘")
    assert AssetClass.BOND in {h.group.asset_class for h in draft.holdings}

    strategy = confirm(draft, portfolio_id="pf", name="섹터", now=datetime(2025, 1, 1))
    assert strategy.ranking and strategy.ranking.count == 5


def test_이름을_말하고_만을_붙이면_그것만_담는다(talk: Talk) -> None:
    talk.say("반도체랑 은행만 담아줘")
    assert talk.names() == {"반도체", "은행"}


def test_자산군만_담으라고_하면_다른_자산군을_뺀다(talk: Talk) -> None:
    draft = talk.say("주식만 담아줘")
    assert {h.group.asset_class for h in draft.holdings} == {AssetClass.STOCK}


@pytest.mark.parametrize(
    ("text", "gone"),
    [
        ("미국 주식 빼줘", "미국"),
        ("국내 주식은 제외해 주세요", "국내"),
        ("해외 주식 빼줘", "미국"),
        ("미국은 싫어", "미국"),
    ],
)
def test_지역을_빼면_그_지역의_주식이_하나도_남지_않는다(
    talk: Talk, text: str, gone: str
) -> None:
    draft = talk.say(text)
    stocks = [
        h.group.region
        for h in draft.holdings
        if h.group.asset_class is AssetClass.STOCK
    ]
    assert stocks and gone not in stocks


def test_뺀_범위는_순위로_다시_고를_때도_빠진다(talk: Talk) -> None:
    talk.say("거래대금 상위 5개 ETF로 해줘")
    draft = talk.say("국내 주식 빼줘")
    ranked = [h.group for h in draft.holdings if h.source is HoldingSource.RANKED]
    assert ranked and all((g.asset_class, g.region) != ("주식", "국내") for g in ranked)
    strategy = confirm(draft, portfolio_id="pf", name="해외", now=datetime(2025, 1, 1))
    assert [a.label for a in strategy.excluded_areas] == ["국내 주식"]


def test_같은_지역의_다른_자산군을_빼도_순위는_남는다(talk: Talk) -> None:
    talk.say("거래대금 높은 섹터 담아줘")
    talk.say("국내 채권 빼줘")
    assert talk.names() == talk.names(HoldingSource.RANKED)
    talk.say("국내 주식 빼줘", weight_infeasible="같은자산군묶음추가")
    assert talk.draft.slots.ranking is None and talk.names()


def test_뺀_지역의_ETF도_콕_집어_말하면_담는다(talk: Talk) -> None:
    talk.say("미국 주식 빼줘")
    talk.say("나스닥 20% 넣어줘")
    assert "미국나스닥100" in talk.names(HoldingSource.USER_WEIGHT)


def test_한_지역만_담으라고_하면_다른_지역을_더하지_않는다(talk: Talk) -> None:
    draft = talk.say("국내 주식만 담아줘", weight_infeasible="같은자산군묶음추가")
    assert {h.group.region for h in draft.holdings} == {"국내"}
    assert {h.group.asset_class for h in draft.holdings} == {AssetClass.STOCK}


def test_S_P500만의_500만을_투자금으로_읽지_않는다(talk: Talk) -> None:
    talk.say("S&P500만 담아줘", weight_infeasible="현금성묶음추가")
    assert talk.asked[0] == "capital"
    capital = talk.draft.slots.capital_krw
    assert capital and capital.value == 10_000_000


def test_성향을_말하면_비중을_물어보고_답대로_담는다(talk: Talk) -> None:
    def bonds() -> int:
        return sum(
            h.percent
            for h in talk.draft.holdings
            if h.group.asset_class in (AssetClass.BOND, AssetClass.CASH_LIKE)
        )

    talk.say("안정적으로 천만원 굴리고 싶어요", risk_level="안정")
    assert "risk_level" in talk.asked and "capital" not in talk.asked
    safe = bonds()
    talk.say("좀 더 공격적으로 해줘", risk_level="적극")
    assert talk.asked.count("risk_level") == 2 and bonds() < safe


def test_빼고_넣기를_한_번에_말한다(talk: Talk) -> None:
    draft = talk.say("채권은 빼고 인도랑 베트남 넣어줘")
    assert {"인도Nifty50", "베트남VN30"} <= talk.names(HoldingSource.USER_ETF)
    assert AssetClass.BOND not in {h.group.asset_class for h in draft.holdings}


@pytest.mark.parametrize(
    "text",
    [
        "주식 6대4로 나눠줘",
        "삼성전자도 넣어줘",
        "채권 안 넣으면 안 돼?",
        "2년 뒤에 쓸 돈 1,000만 원인데 집 살 거예요",
        "코스피가 오르면 팔아줘",
        "10일마다 맞춰줘",
    ],
)
def test_조금이라도_모르는_말이_있으면_LLM에_맡긴다(text: str) -> None:
    assert read_alone(text, catalog=CATALOG, policy=POLICY) is None


@pytest.mark.parametrize(
    ("text", "won", "months"),
    [
        ("500만원으로 시작할게요", 5_000_000, None),
        ("매달 20만원씩 넣을게요", None, None),
        ("3년 동안 1000만원 굴릴래요", 10_000_000, 36),
    ],
)
def test_금액과_기간을_LLM_없이_읽는다(
    text: str, won: int | None, months: int | None
) -> None:
    parsed = read_alone(text, catalog=CATALOG, policy=POLICY)
    assert parsed
    capital, horizon = parsed.slots.capital_krw, parsed.slots.horizon_months
    assert (capital.value if capital else None) == won
    assert (horizon.value if horizon else None) == months


def test_안전한_채권은_만기가_짧은_국채를_담는다() -> None:
    parsed = read_alone(
        "나스닥 50%, 나머지는 안전한 채권으로", catalog=CATALOG, policy=POLICY
    )
    names = [e.name for e in parsed.slots.etfs] if parsed else []
    assert "안전한 채권" in names


def test_해외_위주면_국내_주식을_빼고_채권은_둔다(
    market: tuple[PricePanel, Universe],
) -> None:
    talk = Talk(*market)
    draft = talk.say("해외 주식 위주로 담아줘", capital="1000만원", rebalance="밴드")
    groups = {(h.group.asset_class, h.group.region) for h in draft.holdings}
    assert (AssetClass.STOCK, Region.US) in groups
    assert (AssetClass.STOCK, Region.KOREA) not in groups
    assert (AssetClass.BOND, Region.KOREA) in groups

    # 뒤에 한 말이 앞에서 뺀 범위를 되돌린다
    draft = talk.say("국내 주식 위주로 바꿔줘")
    groups = {(h.group.asset_class, h.group.region) for h in draft.holdings}
    assert (AssetClass.STOCK, Region.KOREA) in groups
    assert (AssetClass.STOCK, Region.US) not in groups


# --- 숫자 없이 말한 비중 ------------------------------------------------------------


def percents(draft: Draft) -> dict[str, int]:
    return {h.name.removeprefix("예시 "): h.percent for h in draft.holdings}


def in_class(draft: Draft, ac: AssetClass) -> int:
    return sum(h.percent for h in draft.holdings if h.group.asset_class is ac)


def test_위주는_크게_조금은_작게_담고_몇_퍼센트인지_알린다(talk: Talk) -> None:
    draft = talk.say("미국 대형주 위주로 하고 금이랑 인도도 조금씩 섞고 싶어요")
    held = percents(draft)
    assert held["금현물"] == held["인도Nifty50"] == POLICY.sizes.small
    us = [h.percent for h in draft.holdings if h.group.region is Region.US]
    assert us == [50] and max(held.values()) == 50
    assert draft.confirm_text
    assert "“위주”는 미국 주식 50%" in draft.confirm_text
    assert "“조금”은" in draft.confirm_text and not draft.notices


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("나스닥 위주로 담아줘", {"미국나스닥100": 50}),
        ("반도체랑 은행 위주로 담아줘", {"반도체": 30, "은행": 30}),
        ("나스닥 위주로 하고 금은 약간만 담아줘", {"미국나스닥100": 50, "금현물": 10}),
        ("금 조금 담아줘", {"금현물": 10}),
        # 숫자로 말한 비중이 앞선다
        ("나스닥 위주로 하고 금 30% 담아줘", {"미국나스닥100": 50, "금현물": 30}),
        ("금 50%로 하고 나스닥 조금 담아줘", {"금현물": 50, "미국나스닥100": 10}),
    ],
)
def test_ETF에_한_위주와_조금(talk: Talk, text: str, expected: dict[str, int]) -> None:
    held = percents(talk.say(text))
    assert {name: held[name] for name in expected} == expected


def test_자산군과_섹터에_한_위주(market: tuple[PricePanel, Universe]) -> None:
    stock = AssetClass.STOCK
    assert in_class(Talk(*market).say("주식 위주로 담아줘"), stock) == 60
    # 자산군 안에서 숫자로 말한 비중은 "위주"의 몫에 든다
    text = "주식 위주로 하고 나스닥 20% 담아줘"
    assert in_class(Talk(*market).say(text), stock) == 60
    draft = Talk(*market).say("거래대금 높은 섹터 위주로 담아줘")
    assert in_class(draft, stock) == 60
    draft = Talk(*market).say("주식 위주로 하고 채권은 조금만 담아줘")
    assert (in_class(draft, stock), in_class(draft, AssetClass.BOND)) == (90, 10)


def test_말하지_않은_주식이_조금이라고_한_주식보다_커지지_않는다(talk: Talk) -> None:
    draft = talk.say(
        "채권 위주로 하고 나스닥 조금 담아줘", weight_infeasible="같은자산군묶음추가"
    )
    assert in_class(draft, AssetClass.STOCK) == 10
    assert in_class(draft, AssetClass.BOND) == 90


def test_조금씩_고쳐_나간다(talk: Talk) -> None:
    talk.say("금 조금 담아줘")
    assert percents(talk.say("금 조금 늘려줘"))["금현물"] == 15
    assert percents(talk.say("금은 조금만 빼줘"))["금현물"] == 10
    assert percents(talk.say("금 조금 더 줄여줘"))["금현물"] == 5
    # 최소 비중에서 더 줄이거나 통째로 빼지 않는다
    assert percents(talk.say("금 조금 줄여줘"))["금현물"] == 5
    assert percents(talk.say("금 20%로 해줘"))["금현물"] == 20
    assert "금현물" not in percents(talk.say("금 빼줘"))


def test_위주를_새로_말하면_앞의_위주를_대신한다(talk: Talk) -> None:
    talk.say("반도체 위주로 담아줘")
    held = percents(talk.say("은행 위주로 바꿔줘"))
    assert held["은행"] == 50 and held["반도체"] < 50
    # 비중 없이 다시 말하면 앞에서 한 말이 남는다
    assert percents(talk.say("금도 넣어줘"))["은행"] == 50


def test_남은_몫을_채울_ETF가_없으면_조금을_지키지_못했다고_알린다(talk: Talk) -> None:
    draft = talk.say("나스닥이랑 금만 조금 담아줘")
    assert sum(percents(draft).values()) == 100
    assert any(i.check_id == "size" for i in draft.issues)


def test_확정한_전략에_정한_비중이_남는다(talk: Talk) -> None:
    draft = talk.say("해외 주식 위주로 하고 금 조금 담아줘")
    strategy = confirm(draft, portfolio_id="pf", name="해외", now=datetime(2025, 1, 1))
    assert {a.asset_class: a.weight for a in strategy.asset_classes} == {"주식": 0.5}
    sources = {h.group.asset_class: h.source for h in strategy.holdings}
    assert sources[AssetClass.COMMODITY] is HoldingSource.USER_WEIGHT


@pytest.mark.parametrize(
    "text",
    [
        "달러는 조금만 갖고 있을래요",
        "달러 비중은 약간만 가져가고 싶어요",
        "달러도 살짝 얹어주세요",
        "달러는 조금만 들고 갈게요",
        "달러 조금, 나머지는 알아서",
    ],
)
def test_조금이라는_말_뒤에_오는_여러_표현을_읽는다(text: str) -> None:
    (dollar,) = [m for m in read_mentions(text, CATALOG) if m.word == "달러"]
    assert dollar.size is Size.SMALL and dollar.action is Action.INCLUDE


@pytest.mark.parametrize(
    "text", ["금 조금 올랐는데 빼줘", "금은 조금 위험해서 빼줘", "금 위주는 싫어"]
)
def test_비중이_아닌_조금과_위주는_읽지_않는다(text: str) -> None:
    (gold,) = [m for m in read_mentions(text, CATALOG) if m.word == "금"]
    assert gold.size is None and gold.action is Action.EXCLUDE
