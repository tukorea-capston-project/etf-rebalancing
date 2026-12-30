"""백테스트 기간과, 순위로 고른 전략·제외한 ETF의 과거 재현 테스트. 규칙은 docs/backtest.md."""

from datetime import date
from typing import Any

import pytest

from app.backtest.metrics import worst_drawdown, yearly_returns
from app.backtest.report import make_report
from app.backtest.service import (
    BacktestError,
    BacktestResult,
    load_backtest_config,
    run_backtest,
)
from app.market_data.panel import PricePanel
from app.strategy.config import load_policy
from app.strategy.ranking import rank_etfs
from app.strategy.schema import (
    Area,
    AssetClass,
    Ranking,
    RankMetric,
    RankScope,
    Region,
    Strategy,
)
from app.strategy.universe import load_universe_rules, select_universe
from tests.backtest.test_backtest import BOND, GENERATED, make_strategy
from tests.demo_data import DEMO_ETFS
from tests.synthetic import make_panel

RULES = load_universe_rules()
IT = {"asset_class": "주식", "region": "국내", "sector": "정보기술"}
HEALTH = {"asset_class": "주식", "region": "국내", "sector": "헬스케어"}
RANKING = Ranking(
    metric=RankMetric.TRADE_VALUE,
    scope=RankScope.SECTOR,
    region=Region.KOREA,
    count=2,
)
# 오늘의 순위로 고른 전략. 과거의 어느 날에는 다른 업종이 앞섰을 수 있다
RANKED = make_strategy(
    [
        ("395270", IT, 0.25, "순위선정"),
        ("244580", HEALTH, 0.25, "순위선정"),
        ("114260", BOND, 0.5, "생성"),
    ]
).model_copy(update={"ranking": RANKING})


@pytest.fixture(scope="module")
def panel() -> PricePanel:
    return make_panel(DEMO_ETFS, date(2020, 1, 1), date(2024, 12, 31), seed=11)


def run(panel: PricePanel, strategy: Strategy, **kwargs: Any) -> BacktestResult:
    return run_backtest(
        panel,
        strategy,
        RULES,
        config=load_backtest_config(),
        selection_weeks=104,
        **kwargs,
    )


def ranked_codes(panel: PricePanel, day: date) -> set[str]:
    universe = select_universe(panel, panel.day_index(day), RULES, 104)
    etfs = rank_etfs(panel, universe, RANKING, load_policy().ranking)
    return {e.code for e in etfs}


def test_순위는_시작일_데이터로_다시_매긴다(panel: PricePanel) -> None:
    seen = []
    for start in (date(2022, 6, 1), date(2023, 3, 2), date(2024, 1, 2)):
        result = run(panel, RANKED, start=start)
        stocks = set(result.start_weights) - {"114260", "148070", "439870"}
        assert stocks == ranked_codes(panel, start)
        seen.append(stocks)
    assert seen[0] != seen[1] or seen[1] != seen[2]  # 날마다 순위가 달라야 뜻이 있다


def test_빼_달라고_한_ETF는_과거에도_담지_않는다(panel: PricePanel) -> None:
    start = date(2023, 1, 2)
    before = set(run(panel, GENERATED, start=start).start_weights)
    kr = next(c for c in before if c in ("069500", "226490", "292150", "229200"))
    strategy = GENERATED.model_copy(update={"excluded": [kr]})
    after = run(panel, strategy, start=start)
    assert kr not in {t.code for t in after.trades} and kr not in after.start_weights


def test_빼_달라고_한_범위는_과거_순위에도_넣지_않는다(panel: PricePanel) -> None:
    everything = Ranking(metric=RankMetric.TRADE_VALUE, scope=RankScope.ALL, count=2)
    strategy = RANKED.model_copy(
        update={
            "ranking": everything,
            "excluded_areas": [Area(asset_class=AssetClass.STOCK, region=Region.KOREA)],
        }
    )
    result = run(panel, strategy, start=date(2023, 1, 2))
    t = panel.day_index(result.start)
    groups = [RULES.classify(c, *panel.label(c, t)).group for c in result.start_weights]
    assert len(groups) == 3
    assert all(g and (g.asset_class, g.region) != ("주식", "국내") for g in groups)


def test_고른_기간_그대로_계산한다(panel: PricePanel) -> None:
    result = run(panel, GENERATED, start=date(2023, 1, 1), end=date(2023, 12, 31))
    # 휴일이면 시작은 다음 영업일, 끝은 앞 영업일이고 시작이 밀렸다고 알리지 않는다
    assert (result.start, result.end) == (date(2023, 1, 2), date(2023, 12, 29))
    assert result.start_adjusted_reason is None


def test_시작이_밀리면_요청한_날과_이유를_알린다(panel: PricePanel) -> None:
    result = run(panel, GENERATED, start=date(2020, 3, 2))
    reason = result.start_adjusted_reason
    assert reason and "2020.03.02" in reason and "2년의 시세" in reason
    assert result.requested_start == date(2020, 3, 2)


def test_시세보다_늦은_시작일은_범위를_알려_준다(panel: PricePanel) -> None:
    with pytest.raises(BacktestError, match="2020.01.01부터 2024.12.31까지"):
        run(panel, GENERATED, start=date(2025, 3, 3))


def test_해마다의_수익률과_가장_크게_떨어진_구간() -> None:
    days = [date(2022, 7, 1), date(2022, 12, 30), date(2023, 6, 1), date(2023, 12, 29)]
    returns = [0.10, -0.20, 0.30]
    first, second = yearly_returns(days, returns)
    assert (first.year, first.partial) == (2022, True)
    assert first.total_return == pytest.approx(0.10)
    assert not second.partial and second.total_return == pytest.approx(0.8 * 1.3 - 1)
    fall = worst_drawdown(days, returns)
    assert fall and (fall.peak, fall.bottom) == (days[1], days[2])
    assert fall.recovered == days[3]
    assert worst_drawdown(days, [0.1, 0.1, 0.1]) is None


def test_보고서의_요약이_서로_맞는다(panel: PricePanel) -> None:
    result = run(panel, GENERATED, start=date(2022, 6, 1))
    report = make_report(result, panel, RULES, GENERATED)
    growth = 1.0
    for year in report.yearly:
        growth *= 1 + year.total_return
    assert growth - 1 == pytest.approx(report.metrics.total_return)
    assert report.final_value == result.daily[-1].value
    # 전략에 있던 ETF는 백테스트에 안 쓰였어도 이름을 보여 줄 수 있다
    assert set(GENERATED.target_weights()) <= set(report.names)
