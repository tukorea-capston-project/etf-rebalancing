"""순위 매기기 테스트. 규칙은 docs/strategy-schema.md 순위로 고르기."""

from collections.abc import Mapping
from datetime import date

import pytest

from app.market_data.panel import PricePanel
from app.strategy.config import load_catalog, load_policy
from app.strategy.ranking import rank_etfs, ranking_text, value_text
from app.strategy.schema import AssetClass, Ranking, RankMetric, RankScope, Region
from app.strategy.universe import Universe, load_universe_rules, select_universe
from tests.demo_data import DEMO_ETFS
from tests.synthetic import make_panel

POLICY = load_policy().ranking


@pytest.fixture(scope="module")
def panel() -> PricePanel:
    return make_panel(DEMO_ETFS, date(2022, 1, 3), date(2024, 12, 31), seed=11)


def universe_at(panel: PricePanel, t: int) -> Universe:
    return select_universe(panel, t, load_universe_rules(), 104)


@pytest.fixture(scope="module")
def universe(panel: PricePanel) -> Universe:
    return universe_at(panel, len(panel.days) - 1)


def ranking(metric: RankMetric = RankMetric.TRADE_VALUE, **changed: object) -> Ranking:
    values: Mapping[str, object] = {
        "scope": RankScope.SECTOR,
        "region": Region.KOREA,
        "count": 3,
    }
    return Ranking.model_validate({"metric": metric, **values, **changed})


def test_별칭으로_말한_ETF는_모두_데모에서_담을_수_있다(universe: Universe) -> None:
    assert not [c for c in load_catalog().aliases if c not in universe]


def test_최근_평균_거래대금이_큰_업종부터_고른다(
    panel: PricePanel, universe: Universe
) -> None:
    picked = rank_etfs(panel, universe, ranking(), POLICY)
    recent = panel.trade_value[
        universe.t - POLICY.trade_value_days + 1 : universe.t + 1
    ]
    averages = {
        c: float(recent[:, panel.index[c]].mean())
        for g, codes in universe.candidates.items()
        if g.asset_class is AssetClass.STOCK
        and g.region is Region.KOREA
        and g.sector != "시장대표"
        for c in codes
    }
    assert picked[0].code == max(averages, key=lambda c: averages[c])
    assert picked[0].value == pytest.approx(averages[picked[0].code])
    assert [e.value for e in picked] == sorted((e.value for e in picked), reverse=True)
    # 같이 움직이는 ETF가 몰리지 않게 묶음마다 하나만 고른다
    assert len({e.group for e in picked}) == len(picked) == 3


@pytest.mark.parametrize("metric", list(RankMetric))
def test_모든_기준이_순서대로_나온다(
    panel: PricePanel, universe: Universe, metric: RankMetric
) -> None:
    values = [
        e.value for e in rank_etfs(panel, universe, ranking(metric, count=5), POLICY)
    ]
    low_first = metric in (RankMetric.FALL, RankMetric.CALM)
    assert len(values) == 5 and values == sorted(values, reverse=not low_first)


def test_지역과_범위를_지키고_현금성은_고르지_않는다(
    panel: PricePanel, universe: Universe
) -> None:
    overseas = rank_etfs(
        panel, universe, ranking(region=Region.OVERSEAS, count=10), POLICY
    )
    assert overseas and all(e.group.region is not Region.KOREA for e in overseas)
    everything = rank_etfs(
        panel,
        universe,
        ranking(RankMetric.CALM, scope=RankScope.ALL, region=None, count=10),
        POLICY,
    )
    assert all(e.group.asset_class is not AssetClass.CASH_LIKE for e in everything)
    skipped = {everything[0].group}
    again = rank_etfs(
        panel,
        universe,
        ranking(RankMetric.CALM, scope=RankScope.ALL, region=None, count=10),
        POLICY,
        skip=skipped,
    )
    assert everything[0].code not in [e.code for e in again]


def test_그날까지의_데이터만_쓴다(panel: PricePanel) -> None:
    t = panel.day_index(date(2024, 6, 28))
    cut = make_panel(DEMO_ETFS, date(2022, 1, 3), date(2024, 6, 28), seed=11)
    for metric in RankMetric:
        full = rank_etfs(panel, universe_at(panel, t), ranking(metric), POLICY)
        past = rank_etfs(cut, universe_at(cut, t), ranking(metric), POLICY)
        assert [e.code for e in full] == [e.code for e in past]


def test_순위와_값을_읽기_쉬운_말로_쓴다() -> None:
    assert ranking_text(ranking(), POLICY) == (
        "국내 섹터 ETF 중 최근 20영업일 평균 거래대금이 큰 순서로 3개"
    )
    assert value_text(ranking(), 81_200_000_000) == "812억 원"
    assert value_text(ranking(RankMetric.NET_ASSETS), 2.34e12) == "2.3조 원"
    assert value_text(ranking(RankMetric.RISE), 0.1234) == "+12.3%"
    assert value_text(ranking(RankMetric.CALM), 0.1234) == "12.3%"
