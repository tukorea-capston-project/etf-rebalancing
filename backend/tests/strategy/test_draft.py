"""초안 흐름 테스트: 칸 채우기 → 되묻기 → 규칙 확인 → 생성 → 확인."""

from dataclasses import replace
from datetime import date, datetime

import pytest

from app.market_data.panel import PricePanel
from app.strategy.build import DraftBuilder
from app.strategy.config import load_catalog, load_policy
from app.strategy.confirm import confirm
from app.strategy.draft import Draft, DraftError, DraftStatus, IssueLevel
from app.strategy.edit import EtfDirectory, answer_question, apply_message, new_draft
from app.strategy.parsed import (
    OutOfScopeItem,
    OutOfScopeReason,
    ParsedSlots,
    ParseResult,
    Said,
    SaidAssetClass,
    SaidEtf,
    SaidGroup,
)
from app.strategy.reader import Action
from app.strategy.schema import (
    AssetClass,
    BandRebalance,
    Group,
    HoldingSource,
    Region,
    Sector,
    SlotSource,
)
from app.strategy.universe import Universe, load_universe_rules, select_universe
from tests.synthetic import BASIC_ETFS, FakeEtf, make_panel

CATALOG, POLICY = load_catalog(), load_policy()
GOLD = Group(asset_class=AssetClass.COMMODITY, sector=Sector.GOLD)
KR = Group(asset_class=AssetClass.STOCK, region=Region.KOREA, sector=Sector.MARKET)
RULE = Said(BandRebalance(band=POLICY.defaults.band), "밴드")


class Chat:
    """대화 한 번을 흉내 낸다."""

    def __init__(self, panel: PricePanel, universe: Universe) -> None:
        self.universe = universe
        self.directory = EtfDirectory.from_panel(panel, universe.t, CATALOG)
        self.builder = DraftBuilder(panel, universe, CATALOG, POLICY)
        self.draft: Draft = new_draft("dr_1", CATALOG, POLICY)

    def say(self, *, out: list[OutOfScopeItem] | None = None, **slots: object) -> Draft:
        parsed = ParsedSlots(**slots)  # pyright: ignore[reportArgumentType]
        apply_message(
            self.draft,
            "문장",
            ParseResult([], out or [], parsed, [], []),
            self.directory,
            self.universe,
        )
        self.builder.advance(self.draft)
        return self.draft

    def answer(self, value: str) -> Draft:
        answer_question(self.draft, value, POLICY)
        self.builder.advance(self.draft)
        return self.draft

    def percents(self) -> dict[str, int]:
        return {h.etf_code: h.percent for h in self.draft.holdings}

    def checks(self, level: IssueLevel) -> list[str]:
        return [i.check_id for i in self.draft.issues if i.level is level]


ETFS = [*BASIC_ETFS, FakeEtf("305080", "가상 미국채10년선물", None, 0.004, 0.0)]


@pytest.fixture(scope="module")
def market() -> tuple[PricePanel, Universe]:
    panel = make_panel(ETFS, date(2022, 1, 3), date(2024, 12, 31))
    return panel, select_universe(
        panel, len(panel.days) - 1, load_universe_rules(), 104
    )


@pytest.fixture
def chat(market: tuple[PricePanel, Universe]) -> Chat:
    return Chat(*market)


def etf(
    name: str, percent: int | None = None, action: Action = Action.INCLUDE
) -> SaidEtf:
    return SaidEtf(name, percent, action, name)


def stock(percent: int, ac: AssetClass = AssetClass.STOCK) -> SaidAssetClass:
    return SaidAssetClass(ac, percent, Action.INCLUDE, f"{ac} {percent}%")


MONEY = Said(1_000_000, "100만원")


def test_문서_예시_흐름을_끝까지_간다(chat: Chat) -> None:
    draft = chat.say(
        capital_krw=MONEY,
        horizon_months=Said(24, "2년 뒤에"),
        etfs=[etf("S&P 그거"), etf("반도체")],
        out=[OutOfScopeItem(quote="삼성전자도요", reason=OutOfScopeReason.STOCK)],
    )
    # 리밸런싱 조건이 비어 되묻는다
    assert draft.status is DraftStatus.ASKING
    assert draft.open_question and draft.open_question.question_key == "rebalance"

    chat.answer("밴드")

    assert draft.status is DraftStatus.READY
    percents = chat.percents()
    assert {"360750", "395270"} < percents.keys() and len(percents) == 4
    assert sum(percents.values()) == 100
    assert chat.checks(IssueLevel.BLOCK) == ["out_of_scope"]
    assert chat.checks(IssueLevel.WARN) == ["horizon_risk"]
    assert draft.slots.rebalance and draft.slots.rebalance.source is SlotSource.ANSWER
    assert draft.confirm_text and "1,000,000원" in draft.confirm_text

    strategy = confirm(
        draft, portfolio_id="pf", name="전세금", now=datetime(2026, 1, 1)
    )

    assert strategy.target_weights() == {c: p / 100 for c, p in percents.items()}
    sources = {h.etf_code: h.source for h in strategy.holdings}
    assert sources["360750"] is HoldingSource.USER_ETF
    with pytest.raises(DraftError):
        confirm(draft, portfolio_id="pf", name="두 번", now=datetime(2026, 1, 1))


def test_투자금이_없으면_먼저_묻고_읽을_수_없는_답은_거부한다(chat: Chat) -> None:
    chat.say(rebalance=RULE)
    with pytest.raises(DraftError, match="금액"):
        chat.answer("많이요")
    assert chat.answer("5백만원").status is DraftStatus.READY
    assert (
        chat.draft.slots.capital_krw and chat.draft.slots.capital_krw.value == 5_000_000
    )


def test_선택지에_없는_답은_거부한다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY)
    with pytest.raises(DraftError, match="선택지"):
        chat.answer("아무거나")


def test_비중_합계가_110이면_비율대로_줄인다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        asset_classes=[stock(60), stock(50, AssetClass.BOND)],
    )
    assert "weight_sum" in chat.checks(IssueLevel.ADJUST)
    assert chat.draft.asset_classes == {AssetClass.STOCK: 55, AssetClass.BOND: 45}


def test_ETF_하나가_70이면_50으로_줄인다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("S&P", 70)])
    assert chat.percents()["360750"] == 50
    assert chat.checks(IssueLevel.ADJUST) == ["max_weight_per_etf"]


def test_자산군과_ETF_비중이_안_맞으면_묻고_답대로_맞춘다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        asset_classes=[stock(50)],
        etfs=[etf("S&P", 40), etf("코스피200", 30)],
    )
    assert chat.draft.open_question
    assert chat.draft.open_question.question_key == "weight_conflict"
    assert chat.checks(IssueLevel.ASK) == ["weight_conflict"]

    chat.answer("자산군비중")
    percents = chat.percents()
    assert percents["360750"] + percents["069500"] == 50
    assert percents["360750"] > percents["069500"]


def test_채권_70인데_묶음이_하나면_묻고_현금성을_더한다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        asset_classes=[stock(30), stock(70, AssetClass.BOND)],
    )
    question = chat.draft.open_question
    assert question and question.question_key == "weight_infeasible"
    assert len(question.choices) == 2

    chat.answer("현금성묶음추가")
    assert chat.percents()["357870"] == 20
    assert chat.draft.asset_classes[AssetClass.BOND] == 50


def test_같은_자산군의_다른_묶음을_더할_수도_있다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        asset_classes=[stock(30), stock(70, AssetClass.BOND)],
    )
    chat.answer("같은자산군묶음추가")
    percents = chat.percents()
    assert "305080" in percents  # 미국 국채 묶음
    assert chat.draft.asset_classes[AssetClass.BOND] == 70


def test_최소_비중을_맞출_수_없으면_뺄_묶음을_묻는다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        cash_percent=Said(90, "현금 90%"),
        etfs=[etf("S&P"), etf("반도체"), etf("금")],
    )
    question = chat.draft.open_question
    assert question and question.question_key == "weight_min_infeasible"
    assert {c.value for c in question.choices} == {"360750", "395270", "411060"}

    chat.answer("395270")
    assert chat.percents() == {"360750": 5, "411060": 5}
    assert chat.draft.cash_percent == 90


def test_묶음을_더하고_뺀다(chat: Chat) -> None:
    chat.say(
        capital_krw=MONEY,
        rebalance=RULE,
        groups=[
            SaidGroup(GOLD, Action.INCLUDE, "금"),
            SaidGroup(KR, Action.EXCLUDE, "국내 주식 빼고"),
        ],
    )
    groups = {h.group for h in chat.draft.holdings}
    assert GOLD in groups and KR not in groups


def test_다음_말에서_값을_바꾸면_예전_조정이_남지_않는다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("S&P", 70)])
    chat.say(etfs=[etf("S&P", 30)])
    assert chat.percents()["360750"] == 30
    assert not chat.checks(IssueLevel.ADJUST)

    chat.say(etfs=[etf("S&P", None, Action.EXCLUDE)])
    assert "360750" not in chat.percents()


def test_담을_수_없다는_같은_안내를_쌓지_않는다(chat: Chat) -> None:
    def stock_only(quote: str) -> OutOfScopeItem:
        return OutOfScopeItem(quote=quote, reason=OutOfScopeReason.STOCK)

    chat.say(etfs=[etf("하이일드")], out=[stock_only("테슬라")])
    chat.say(etfs=[etf("하이일드", 10)], out=[stock_only("삼성전자")])
    assert [i.quote for i in chat.draft.issues if i.level is IssueLevel.BLOCK] == [
        "테슬라",
        "하이일드",
        "삼성전자",
    ]


def test_폭으로_말하면_지금_값에_더한다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("나스닥", 20)])
    chat.say(etfs=[replace(etf("나스닥", 10), relative=True)])
    assert chat.percents()["133690"] == 30

    # 시스템이 정한 비중도 기준이 된다
    chat.say(etfs=[etf("금")])
    gold = chat.percents()["411060"]
    chat.say(etfs=[replace(etf("금", 5), relative=True)])
    assert chat.percents()["411060"] == gold + 5

    chat.say(capital_krw=Said(2_000_000, "200만원", relative=True))
    capital = chat.draft.slots.capital_krw
    assert capital and capital.value == 3_000_000


def test_대신하는_ETF는_앞_ETF의_비중을_이어받는다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("금", 20)])
    chat.say(
        etfs=[
            etf("금", None, Action.EXCLUDE),
            replace(etf("반도체"), replaces="금"),
        ]
    )
    percents = chat.percents()
    assert percents["395270"] == 20 and "411060" not in percents


def test_비중_없이_다시_말한_ETF는_비중을_잃지_않는다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("나스닥", 20)])
    chat.say(etfs=[etf("나스닥"), etf("금", 10)])
    assert chat.percents()["133690"] == 20


def test_자산군을_빼면_앞에서_담은_그_자산군의_ETF도_빠진다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("국채", 30), etf("금", 10)])
    chat.say(asset_classes=[SaidAssetClass(AssetClass.BOND, None, Action.EXCLUDE, "")])
    classes = {h.group.asset_class for h in chat.draft.holdings}
    assert AssetClass.BOND not in classes and AssetClass.COMMODITY in classes


def test_찾을_수_없거나_조건을_못_넘은_ETF는_이유를_알린다(chat: Chat) -> None:
    chat.say(capital_krw=MONEY, rebalance=RULE, etfs=[etf("없는이름"), etf("하이일드")])
    assert chat.checks(IssueLevel.BLOCK) == ["out_of_scope", "out_of_scope"]
    assert chat.draft.status is DraftStatus.READY


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("S&P 그거", "360750"),
        ("s&p500", "360750"),
        ("코스피 200", "069500"),
        ("가상 금현물", "411060"),
        ("금", "411060"),
        ("금리", "357870"),  # 금이 아니라 CD금리
        ("가상", None),  # 여러 개에 맞으면 고르지 않는다
    ],
)
def test_별칭과_종목명으로_ETF를_찾는다(
    chat: Chat, said: str, code: str | None
) -> None:
    assert chat.directory.find(said) == code
