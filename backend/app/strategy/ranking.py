"""순위로 ETF 고르기: "요즘 거래대금 높은 섹터". 설계는 docs/strategy-schema.md 순위로 고르기.

순위는 universe.t까지의 데이터로만 매긴다. 전략을 만들 때와 백테스트 시작일이 같은 함수를 쓴다.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date

import numpy as np

from app.market_data.panel import PricePanel
from app.strategy.config import RankingPolicy
from app.strategy.schema import (
    AssetClass,
    Group,
    Ranking,
    RankMetric,
    RankScope,
    Region,
    Sector,
)
from app.strategy.universe import Universe

_WEEKS_PER_MONTH = 52 / 12


@dataclass(frozen=True)
class RankedEtf:
    code: str
    group: Group
    value: float  # 거래대금·순자산은 원, 나머지는 비율


def rank_etfs(
    panel: PricePanel,
    universe: Universe,
    ranking: Ranking,
    policy: RankingPolicy,
    *,
    skip: Collection[Group] = (),
) -> list[RankedEtf]:
    """묶음마다 가장 앞선 ETF 하나를 뽑아 앞에서부터 count개를 돌려준다. 모자랄 수 있다."""
    best: list[RankedEtf] = []
    for group, codes in universe.candidates.items():
        if group in skip or not in_scope(group, ranking):
            continue
        values = {c: _value(panel, universe.t, c, ranking, policy) for c in codes}
        if values:
            code = min(values, key=lambda c: (_order(ranking, values[c]), c))
            best.append(RankedEtf(code, group, values[code]))
    best.sort(key=lambda e: (_order(ranking, e.value), e.code))
    return best[: ranking.count]


def in_scope(group: Group, ranking: Ranking) -> bool:
    if ranking.scope is RankScope.SECTOR and (
        group.asset_class is not AssetClass.STOCK or group.sector is Sector.MARKET
    ):
        return False
    if group.asset_class is AssetClass.CASH_LIKE:
        return False  # 예금처럼 쓰는 ETF라 거래대금과 변동성 순위를 휩쓴다
    if ranking.region is Region.OVERSEAS:
        return group.region not in (Region.KOREA, None)
    return ranking.region is None or group.region is ranking.region


def _order(ranking: Ranking, value: float) -> float:
    """작을수록 앞선 순위가 되는 값."""
    lowest_first = ranking.metric in (RankMetric.FALL, RankMetric.CALM)
    return value if lowest_first else -value


def _value(
    panel: PricePanel, t: int, code: str, ranking: Ranking, policy: RankingPolicy
) -> float:
    j = panel.index[code]
    match ranking.metric:
        case RankMetric.TRADE_VALUE:
            first = (
                panel.day_index(_months_before(panel.days[t], ranking.months)) + 1
                if ranking.months
                else t - policy.trade_value_days + 1
            )
            # 거래가 없던 날도 하루로 센다
            return float(
                np.nan_to_num(panel.trade_value[max(first, 0) : t + 1, j]).mean()
            )
        case RankMetric.NET_ASSETS:
            return float(panel.net_assets_on(t)[j])
        case RankMetric.CALM:
            months = ranking.months or policy.volatility_months
            returns = panel.weekly_returns([code], t, round(months * _WEEKS_PER_MONTH))
            return float(returns.std(ddof=1)) * np.sqrt(52)
        case RankMetric.RISE | RankMetric.FALL:
            months = ranking.months or policy.return_months
            start = panel.day_index(_months_before(panel.days[t], months))
            return panel.total_return(code, max(start, panel.first_index(code)), t)


def _months_before(day: date, months: int) -> date:
    month = day.year * 12 + day.month - 1 - months
    year, month = divmod(month, 12)
    for last in (day.day, 30, 29, 28):
        try:
            return date(year, month + 1, last)
        except ValueError:
            continue
    raise AssertionError


def ranking_text(ranking: Ranking, policy: RankingPolicy) -> str:
    """확인 문장에 쓸 말. 예: "국내 섹터 ETF 중 최근 20일 평균 거래대금이 큰 순서로 3개"."""
    months = ranking.months
    basis = {
        RankMetric.TRADE_VALUE: (
            f"최근 {months}개월" if months else f"최근 {policy.trade_value_days}영업일"
        )
        + " 평균 거래대금이 큰",
        RankMetric.NET_ASSETS: "순자산이 큰",
        RankMetric.RISE: f"최근 {months or policy.return_months}개월 수익률이 높은",
        RankMetric.FALL: f"최근 {months or policy.return_months}개월 수익률이 낮은",
        RankMetric.CALM: f"최근 {months or policy.volatility_months}개월 변동성이 작은",
    }[ranking.metric]
    where = f"{ranking.region} " if ranking.region else ""
    what = "섹터 ETF" if ranking.scope is RankScope.SECTOR else "ETF"
    return f"{where}{what} 중 {basis} 순서로 {ranking.count}개"


def value_text(ranking: Ranking, value: float) -> str:
    """순위를 매긴 값. 예: "812억 원", "+12.3%"."""
    if ranking.metric in (RankMetric.TRADE_VALUE, RankMetric.NET_ASSETS):
        if value >= 1e12:
            return f"{value / 1e12:,.1f}조 원"
        return f"{value / 1e8:,.0f}억 원"
    sign = "" if ranking.metric is RankMetric.CALM else "+"
    return f"{value * 100:{sign}.1f}%"
