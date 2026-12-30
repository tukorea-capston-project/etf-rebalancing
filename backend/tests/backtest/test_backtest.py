"""고정비중 백테스트 테스트. 규칙은 docs/backtest.md."""

from datetime import date, datetime
from typing import Any

import numpy as np
import pytest

from app.backtest.metrics import compute_metrics
from app.backtest.service import (
    BacktestConfig,
    BacktestError,
    BacktestResult,
    load_backtest_config,
    run_backtest,
)
from app.market_data.panel import PricePanel
from app.portfolio.rebalance import RebalanceKind
from app.strategy.schema import Group, Strategy
from app.strategy.universe import load_universe_rules
from tests.synthetic import BASIC_ETFS, FakeEtf, make_panel

START, END = date(2020, 1, 1), date(2024, 12, 31)
KR = {"asset_class": "주식", "region": "국내", "sector": "시장대표"}
US = {"asset_class": "주식", "region": "미국", "sector": "시장대표"}
BOND = {"asset_class": "채권", "region": "국내", "sector": "국채"}
BAND = {"condition": "밴드", "band": {"abs": 0.05, "rel": 0.25}}
FREE = BacktestConfig(fee_rate=0, slippage=0)


def make_strategy(
    holdings: list[tuple[str, dict[str, str], float, str]],
    *,
    rebalance: dict[str, Any] = BAND,
    capital: int = 10_000_000,
    cash: float = 0.0,
    **amounts: int,
) -> Strategy:
    return Strategy.model_validate(
        {
            "portfolio_id": "pf",
            "name": "테스트",
            "revision": 1,
            "origin": {"type": "생성", "draft_id": "dr"},
            "catalog_version": 1,
            "policy_version": 1,
            "created_at": datetime(2026, 1, 1),
            "amounts": {"capital_krw": capital, **amounts},
            "cash": {"base": cash, "source": "사용자발화"},
            "holdings": [
                {"etf_code": c, "group": g, "base": w, "source": s}
                for c, g, w, s in holdings
            ],
            "rules": {"rebalance": rebalance},
        }
    )


GENERATED = make_strategy(
    [
        ("069500", KR, 0.25, "생성"),
        ("360750", US, 0.25, "생성"),
        ("114260", BOND, 0.5, "생성"),
    ]
)
FIXED = make_strategy(
    [("069500", KR, 0.5, "사용자비중"), ("114260", BOND, 0.5, "사용자비중")]
)


def run(
    panel: PricePanel,
    strategy: Strategy,
    config: BacktestConfig | None = None,
    **kwargs: Any,
) -> BacktestResult:
    return run_backtest(
        panel,
        strategy,
        load_universe_rules(),
        config=config or load_backtest_config(),
        selection_weeks=104,
        **kwargs,
    )


@pytest.fixture(scope="module")
def panel() -> PricePanel:
    return make_panel(BASIC_ETFS, START, END)


def flat(code: str, name: str, **kwargs: Any) -> FakeEtf:
    return FakeEtf(code, name, None, 0.0, **kwargs)


def test_체결_기록만으로_최종_평가액을_다시_계산할_수_있다(panel: PricePanel) -> None:
    result = run(panel, GENERATED)
    config = load_backtest_config()

    cash, held = 10_000_000.0, dict.fromkeys(panel.codes, 0)
    fees = 0.0
    for trade in result.trades:
        cash -= trade.quantity * trade.price
        fees += abs(trade.quantity) * trade.price * config.fee_rate
        held[trade.code] += trade.quantity
    cash -= fees + result.costs.gains_tax
    t = panel.day_index(result.end)
    value = cash + sum(q * panel.price(c, t) for c, q in held.items())

    assert result.costs.fee == pytest.approx(fees)
    assert result.daily[-1].value == pytest.approx(value)
    assert result.rebalances[RebalanceKind.BAND] > 0


def test_선정_기간이_지난_뒤에_시작하고_이유를_남긴다(panel: PricePanel) -> None:
    result = run(panel, GENERATED, start=date(2020, 6, 1))
    assert result.start == date(2021, 12, 29)  # 첫 시세(2020-01-01)에서 104주 뒤
    assert result.start_adjusted_reason
    assert run(panel, GENERATED, start=date(2023, 1, 2)).start_adjusted_reason is None


def test_만들_수_없는_전략은_빠진_묶음을_알린다(panel: PricePanel) -> None:
    reit = {"asset_class": "리츠", "region": "국내"}
    strategy = make_strategy(
        [("069500", KR, 0.5, "생성"), ("329200", reit, 0.5, "생성")]
    )
    with pytest.raises(BacktestError, match="국내 리츠"):
        run(panel, strategy)


def test_시작일에_계산하고_다음_영업일_종가에_산다() -> None:
    panel = make_panel(
        [flat("069500", "가상 200"), flat("114260", "가상 국고채")], START, END
    )
    result = run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 1, 4))

    assert {t.day for t in result.trades} == {date(2023, 1, 3)}
    assert result.daily[0].value == 10_000_000


def test_종료일에_계산한_주문은_체결하지_않는다() -> None:
    panel = make_panel(
        [flat("069500", "가상 200"), flat("114260", "가상 국고채")], START, END
    )
    result = run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 1, 3))
    assert len(result.trades) == 2
    with pytest.raises(BacktestError):
        run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 1, 2))


def test_적립금은_수익률에_들어가지_않는다() -> None:
    panel = make_panel(
        [flat("069500", "가상 200"), flat("114260", "가상 국고채")], START, END
    )
    strategy = make_strategy(
        [("069500", KR, 0.5, "사용자비중"), ("114260", BOND, 0.5, "사용자비중")],
        monthly_contribution_krw=500_000,
        monthly_contribution_day=10,
    )
    result = run(panel, strategy, FREE, start=date(2023, 1, 2), end=date(2023, 12, 28))

    assert sum(d.deposit for d in result.daily) == 12 * 500_000
    assert result.daily[-1].value == 10_000_000 + 12 * 500_000
    assert result.metrics.total_return == pytest.approx(0)


def test_분배금은_세금을_떼고_분배락일_종가에_다시_산다() -> None:
    panel = make_panel(
        [flat("069500", "가상 200"), flat("114260", "가상 국고채")],
        START,
        END,
        distributions={"069500": {date(2023, 4, 27): 500.0}},
    )
    result = run(panel, FIXED, FREE, start=date(2023, 1, 2), end=date(2023, 6, 30))

    # 500주 × 500원 = 25만 원, 세금 38,500원, 남은 211,500원으로 10,000원짜리 21주
    again = [t for t in result.trades if t.reason == "분배금"]
    assert [(t.day, t.code, t.quantity) for t in again] == [
        (date(2023, 4, 27), "069500", 21)
    ]
    assert result.costs.distribution_tax == pytest.approx(38_500)
    assert result.daily[-1].value == pytest.approx(10_211_500)


def test_상장폐지되면_같은_묶음의_다른_ETF로_바꾼다() -> None:
    gone = date(2023, 5, 31)
    panel = make_panel(
        [
            flat("069500", "가상 200", delisted=gone),
            FakeEtf("229200", "가상 코스닥150", None, 0.01),
            flat("114260", "가상 국고채"),
        ],
        START,
        END,
    )
    result = run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 12, 28))

    assert [(r.day, r.before, r.after) for r in result.replacements] == [
        (gone, "069500", "229200")
    ]
    redeemed = next(t for t in result.trades if t.reason == "상환")
    assert (redeemed.day, redeemed.price) == (gone, 10_000)
    assert next(t.day for t in result.trades if t.code == "229200") == date(2023, 6, 1)


def test_바꿀_후보가_없으면_현금으로_두고_생기면_산다() -> None:
    panel = make_panel(
        [
            flat("069500", "가상 200", delisted=date(2023, 5, 31)),
            flat("229200", "가상 코스닥150", listed=date(2021, 9, 1)),
            flat("114260", "가상 국고채"),
        ],
        START,
        END,
    )
    result = run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 12, 28))

    assert [r.after for r in result.replacements] == [None, "229200"]
    assert result.replacements[1].day == date(2023, 8, 30)  # 상장 104주 뒤
    assert result.end_weights["229200"] == pytest.approx(0.5, abs=0.01)


def test_지정_ETF를_아직_쓸_수_없으면_대용_ETF로_시작해_나중에_바꾼다() -> None:
    panel = make_panel(
        [
            flat("069500", "가상 200", listed=date(2021, 9, 1)),
            FakeEtf("229200", "가상 코스닥150", None, 0.01),
            flat("114260", "가상 국고채"),
        ],
        START,
        END,
    )
    strategy = make_strategy(
        [("069500", KR, 0.5, "사용자종목"), ("114260", BOND, 0.5, "생성")]
    )
    result = run(panel, strategy, start=date(2023, 1, 2), end=date(2023, 12, 28))

    assert "229200" in result.start_weights
    [item] = result.substitutions
    assert (item.etf, item.substitute, item.until) == (
        "069500",
        "229200",
        date(2023, 8, 30),
    )
    assert result.end_weights.keys() == {"069500", "114260"}


def test_거래정지된_ETF의_주문은_시세가_돌아오는_날_체결한다() -> None:
    panel = make_panel(
        [flat("069500", "가상 200"), flat("114260", "가상 국고채")], START, END
    )
    halted = [panel.day_index(date(2023, 1, d)) for d in (3, 4)]
    panel.close[halted, panel.index["069500"]] = np.nan

    result = run(panel, FIXED, start=date(2023, 1, 2), end=date(2023, 1, 5))

    days = {t.code: t.day for t in result.trades}
    assert days == {"114260": date(2023, 1, 3), "069500": date(2023, 1, 5)}


def test_미래_시세를_바꿔도_그_전까지의_결과는_같다() -> None:
    cut = date(2023, 12, 28)
    results: list[BacktestResult] = []
    for factor in (1, 5):
        panel = make_panel(BASIC_ETFS, START, END)
        t = panel.day_index(cut)
        for matrix in (panel.close, panel.nav, panel.net_assets, panel.trade_value):
            matrix[t + 1 :] *= factor
        results.append(run(panel, GENERATED))
    before = [[p for p in r.daily if p.day <= cut] for r in results]
    assert before[0] == before[1]
    assert results[0].daily[-1] != results[1].daily[-1]


def test_지표를_손으로_계산한_값과_비교한다() -> None:
    days = [date(2023, 1, 1), date(2023, 7, 2), date(2024, 1, 1)]
    metrics = compute_metrics(
        days,
        [100, 90, 119],
        [0, 0, 20],  # 마지막 날 20을 입금 → 실제 수익률은 99/90
        bought=50,
        sold=30,
        risk_free_rate=0.02,
    )
    assert metrics.total_return == pytest.approx(-0.01)
    assert metrics.cagr == pytest.approx(-0.01)
    assert metrics.mdd == pytest.approx(-0.1)
    std = np.std([-0.1, 0.1], ddof=1) * np.sqrt(252)
    assert metrics.volatility == pytest.approx(std)
    assert metrics.sharpe == pytest.approx(-0.03 / std)
    assert metrics.sortino == pytest.approx(-0.03 / np.sqrt(0.01 / 2 * 252))
    assert metrics.turnover == pytest.approx(30 / 103)


def test_1년_미만이면_연율_지표를_내지_않는다(panel: PricePanel) -> None:
    result = run(panel, GENERATED, start=date(2023, 1, 2), end=date(2023, 6, 30))
    assert result.metrics.cagr is None and result.metrics.volatility is None
    assert result.metrics.mdd <= 0


def test_묶음의_비중만_정했으면_시작할_때_종목만_다시_고른다(panel: PricePanel) -> None:
    strategy = make_strategy(
        [
            ("069500", KR, 0.3, "생성"),
            ("360750", US, 0.2, "묶음비중"),
            ("114260", BOND, 0.5, "생성"),
        ]
    )
    weights = run(panel, strategy).start_weights
    codes = {
        c
        for c in weights
        if load_universe_rules().classify(c, *panel.label(c, len(panel.days) - 1)).group
        == Group.model_validate(US)
    }
    assert [weights[c] for c in codes] == [0.2]
