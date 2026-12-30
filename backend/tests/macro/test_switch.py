"""국면 전환: ETF 고르기, 비중 물려받기, 기울이기, 알림 문장. 규칙은 docs/macro.md."""

from dataclasses import replace
from datetime import date, datetime

import numpy as np
import pytest

from app.backtest.service import MacroInputs, load_backtest_config, run_backtest
from app.core.clock import KST
from app.macro.indicators import Assessment
from app.macro.judge import JudgeKind, Judgement
from app.macro.matching import (
    Candidate,
    choose_combination,
    rank_by_sensitivity,
)
from app.macro.notice import switch_notice
from app.macro.regimes import Axis, Regimes
from app.macro.switch import SwitchContext, apply_regimes
from app.macro.tilt import tilt_slots
from app.portfolio.costs import CostModel
from app.portfolio.rebalance import Position, RebalanceKind
from app.portfolio.selection import Selector, Slot
from app.strategy.config import load_policy
from app.strategy.schema import CashWeight, HoldingSource, SlotSource, Strategy
from app.strategy.universe import load_universe_rules
from tests.backtest.test_backtest import BOND, KR, US, make_strategy
from tests.macro.fakes import make_data
from tests.synthetic import FakeEtf, make_panel

POLICY = load_policy()
START, END = date(2020, 1, 1), date(2024, 12, 27)
ETFS = [
    FakeEtf("069500", "가상 200", "코스피 200", 0.002, 1.0),
    FakeEtf("229200", "가상 코스피 고배당", "코스피 고배당", 0.002, 0.4),
    FakeEtf("360750", "가상 미국S&P500", "S&P 500", 0.008, 0.4),
    FakeEtf("114260", "가상 국고채3년", "KTB 3년", 0.0006, 0.0),
]
STRATEGY = make_strategy(
    [
        ("069500", KR, 0.3, "생성"),
        ("360750", US, 0.3, "사용자종목"),
        ("114260", BOND, 0.4, "생성"),
    ]
)


def free_cash(strategy: Strategy) -> Strategy:
    return strategy.model_copy(
        update={"cash": CashWeight(base=0.0, source=SlotSource.DEFAULT)}
    )


def judgement(risk: int, before: int = 0) -> Judgement:
    states = dict.fromkeys(Axis, 0)
    return Judgement(
        as_of=END,
        judged_at=datetime(2024, 12, 30, 9, tzinfo=KST),
        kind=JudgeKind.REGULAR,
        assessment=Assessment(scores={Axis.RISK: float(risk)}),
        before=Regimes(states=states | {Axis.RISK: before}),
        after=Regimes(states=states | {Axis.RISK: risk}),
    )


def context(strategy: Strategy = STRATEGY) -> SwitchContext:
    panel = make_panel(ETFS, START, END)
    selector = Selector(panel, strategy, load_universe_rules(), 104, POLICY.ranking)
    found = judgement(0)
    return SwitchContext(
        selector=selector,
        universe=selector.universe(len(panel.days) - 1),
        view=make_data().view(found.as_of, found.judged_at),
        policy=POLICY.macro,
        costs=CostModel(0.00015, 0.001, frozenset({"069500", "229200"})),
    )


def slots_of(strategy: Strategy) -> list[Slot]:
    return [
        Slot(h.group, h.source, round(h.base * 100), round(h.base * 100), h.etf_code)
        for h in strategy.holdings
    ]


def test_민감도_차이가_뚜렷할_때만_순위를_나눈다() -> None:
    rng = np.random.default_rng(1)
    x = rng.normal(0, 0.02, 104)
    noise = rng.normal(0, 0.001, (104, 3))
    returns = np.column_stack([0.1 * x, 1.0 * x, 1.0 * x]) + noise
    assert rank_by_sensitivity(returns, x).tolist() == [-1, 1, 1]
    assert rank_by_sensitivity(noise, x).tolist() == [0, 0, 0]
    assert rank_by_sensitivity(returns[:, :1], x).tolist() == [0]


def test_위험회피면_덜_출렁이는_ETF로_바꾸고_지정_ETF는_둔다() -> None:
    held = {"069500": Position(10, 10_000)}
    result, record = apply_regimes(context(), slots_of(STRATEGY), judgement(-1), held)
    assert [s.code for s in result] == ["229200", "360750", "114260"]
    assert record.kept == ["360750"]
    changed = next(s for s in record.selections if s.before != s.after)
    assert (changed.before, changed.after) == ("069500", "229200")
    assert changed.regime_fit == 1 and changed.switch_cost > 0.002


def test_중립으로_돌아와도_ETF는_되돌리지_않고_비중만_되돌린다() -> None:
    held = {"229200": Position(10, 10_000)}
    slots = slots_of(STRATEGY)
    now = [replace(slots[0], code="229200", pct=24), *slots[1:]]
    result, _ = apply_regimes(context(), now, judgement(0, before=-1), held)
    assert [s.code for s in result] == ["229200", "360750", "114260"]
    assert [s.pct for s in result] == [30, 30, 40]


def test_교체_비용이_이득보다_크면_바꾸지_않는다() -> None:
    # 세금을 내는 ETF가 크게 올랐으면 파는 비용이 순위 2점보다 커진다
    c = context()
    taxed = replace(c, costs=CostModel(0.00015, 0.001))
    held = {"069500": Position(10, 1.0)}
    result, _ = apply_regimes(taxed, slots_of(STRATEGY), judgement(-1), held)
    assert result[0].code == "069500"
    # 운용을 시작할 때는 현금에서 사므로 비용을 보지 않는다
    result, _ = apply_regimes(
        taxed, slots_of(STRATEGY), judgement(-1), held, starting=True
    )
    assert result[0].code == "229200"


def test_선정_조건에서_떨어진_ETF는_전환_때_바꾼다() -> None:
    c = context()
    universe = replace(
        c.universe,
        candidates={
            g: [x for x in codes if x != "069500"]
            for g, codes in c.universe.candidates.items()
        },
        group_of={k: v for k, v in c.universe.group_of.items() if k != "069500"},
    )
    result, record = apply_regimes(
        replace(c, universe=universe),
        slots_of(STRATEGY),
        judgement(1),
        {"069500": Position(10, 10_000)},
    )
    assert result[0].code == "229200"
    assert [s.dropped for s in record.selections] == [True, False]


def test_조합은_지금보다_최대_상관이_커지지_않는_것_중_점수가_가장_높다() -> None:
    corr = np.eye(4)
    corr[0, 1] = corr[1, 0] = 0.5  # 지금 조합
    corr[2, 1] = corr[1, 2] = 0.9  # 점수는 높지만 상관이 커진다

    def option(index: int, score: float, changed: bool) -> Candidate:
        return Candidate(index, str(index), score, changed, 0.0)

    groups = [[option(0, 0.0, False), option(2, 1.0, True)], [option(1, 0.0, False)]]
    picked = choose_combination(corr, [], [0, 1], groups)
    assert [c.index for c in picked] == [0, 1]
    groups[0].append(option(3, 0.5, True))
    picked = choose_combination(corr, [], [0, 1], groups)
    assert [c.index for c in picked] == [3, 1]
    # 지금 ETF가 후보에서 빠져 지킬 수 없으면, 넘는 정도가 가장 작은 조합을 고른다
    only = [[option(2, 1.0, True)], [option(1, 0.0, False)]]
    assert [c.index for c in choose_combination(corr, [], [0, 1], only)] == [2, 1]


# --- 기울이기 ------------------------------------------------------------------


def tilted(strategy: Strategy, state: int) -> list[int]:
    return [s.pct for s in tilt_slots(slots_of(strategy), strategy, state, 0.2)]


def test_회피면_위험자산의_20퍼센트를_안전자산으로_옮긴다() -> None:
    assert tilted(STRATEGY, 0) == [30, 30, 40]
    # 채권은 최대 50%라 넘치는 2%p는 현금으로 두고, 현금을 사용자가 정했으면 덜 옮긴다
    assert tilted(free_cash(STRATEGY), -1) == [24, 24, 50]
    assert tilted(STRATEGY, -1) == [25, 25, 50]
    assert sum(tilted(STRATEGY, 1)) == 100
    assert tilted(STRATEGY, 1) == [34, 34, 32]


def test_사용자가_정한_비중은_기울이지_않는다() -> None:
    fixed = make_strategy(
        [
            ("069500", KR, 0.3, "사용자비중"),
            ("360750", US, 0.3, "생성"),
            ("114260", BOND, 0.4, "생성"),
        ]
    )
    assert tilted(fixed, -1) == [30, 24, 46]
    classes = STRATEGY.model_copy(
        update={
            "asset_classes": Strategy.model_validate(
                {
                    **STRATEGY.model_dump(),
                    "asset_classes": [
                        {"asset_class": "주식", "weight": 0.6},
                        {"asset_class": "채권", "weight": 0.4},
                    ],
                }
            ).asset_classes
        }
    )
    assert tilted(classes, -1) == tilted(classes, 1) == [30, 30, 40]


def test_옮길_곳이_없을_때() -> None:
    stocks = make_strategy([("069500", KR, 0.5, "생성"), ("360750", US, 0.5, "생성")])
    # 현금을 사용자가 정했으면(0%) 옮길 곳이 없고, 정하지 않았으면 현금으로 둔다
    assert tilted(stocks, -1) == [50, 50]
    assert tilted(free_cash(stocks), -1) == [40, 40]
    assert tilted(stocks, 1) == [50, 50]


def test_알림_문장은_기록으로만_만든다() -> None:
    _, record = apply_regimes(
        context(free_cash(STRATEGY)),
        slots_of(STRATEGY),
        judgement(-1),
        {"069500": Position(10, 10_000)},
    )
    text = switch_notice(record, lambda c: f"이름{c[:2]}({c})")
    assert text.startswith("위험선호 축이 회피 국면으로 바뀌었습니다(정기 판단).")
    assert "이름06(069500) → 이름22(229200)" in text
    assert "이름36(360750)(사용자 지정)" in text
    assert "현금 0% → 2%" in text and "14:30부터" in text
    assert "주문하지 않습니다" in switch_notice(record, str, halted=True)


# --- 백테스트 연결 --------------------------------------------------------------


def backtest(macro: MacroInputs | None, strategy: Strategy = STRATEGY):
    return run_backtest(
        make_panel(ETFS, START, END),
        strategy,
        load_universe_rules(),
        config=load_backtest_config(),
        selection_weeks=104,
        macro=macro,
    )


def test_국면이_계속_중립이면_고정비중_운용과_같다() -> None:
    days = make_panel(ETFS, START, END).days
    calm = MacroInputs(make_data(), {}, POLICY.macro)
    fixed, same = backtest(None), backtest(calm)
    assert same.daily == fixed.daily and same.switches == []
    assert days[-1] == END


def test_국면이_바뀐_다음_영업일에_주문한다() -> None:
    day = date(2023, 6, 2)
    found = judgement(-1).model_copy(update={"as_of": day})
    macro = MacroInputs(make_data(), {day: found}, POLICY.macro)
    result = backtest(macro)
    assert [s.as_of for s in result.switches] == [day]
    after = [t for t in result.trades if t.day > day]
    assert min(t.day for t in after) == date(2023, 6, 5)
    assert "229200" in result.target_weights
    before = [t for t in result.trades if t.day <= day]
    assert before == [t for t in backtest(None).trades if t.day <= day]
    assert result.rebalances[RebalanceKind.FULL] >= 2


def test_지정_ETF는_출처로_가린다() -> None:
    by_source = {s.source: s.fixed_etf for s in slots_of(STRATEGY)}
    assert by_source == {HoldingSource.GENERATED: False, HoldingSource.USER_ETF: True}


@pytest.mark.parametrize("state", [-1, 1])
def test_기울여도_제한과_합계를_지킨다(state: int) -> None:
    rng = np.random.default_rng(0)
    kinds = [KR, US, BOND, {"asset_class": "원자재", "sector": "금"}]
    codes = ["069500", "360750", "114260", "411060"]
    for _ in range(200):
        cuts = np.sort(rng.choice(np.arange(1, 17), 3, replace=False)) * 5
        parts = np.diff([0, *cuts, 85]) + 0
        if parts.max() > 50:
            continue
        strategy = free_cash(
            make_strategy(
                [
                    (c, k, float(p) / 100, "생성")
                    for c, k, p in zip(codes, kinds, parts, strict=True)
                ],
                cash=0.15,
            )
        ).model_copy(update={"cash": CashWeight(base=0.15)})
        found = tilted(strategy, state)
        assert all(5 <= p <= 50 for p in found) and sum(found) <= 100
