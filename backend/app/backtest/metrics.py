"""백테스트 성과 지표. 정의는 docs/backtest.md 성과 지표."""

import math
from collections.abc import Sequence
from datetime import date

import numpy as np
from pydantic import BaseModel

TRADING_DAYS = 252
DAYS_PER_YEAR = 365


class Metrics(BaseModel):
    """1년 미만이면 연율 지표는 None이다. 무위험수익률이 없으면 샤프·소르티노도 None이다."""

    total_return: float
    mdd: float
    cagr: float | None = None
    volatility: float | None = None
    sharpe: float | None = None
    sortino: float | None = None
    turnover: float | None = None


def daily_returns(values: Sequence[float], deposits: Sequence[float]) -> list[float]:
    """일별 시간가중수익률 = (당일 평가액 − 당일 입금) ÷ 전일 평가액 − 1."""
    return [
        (values[i] - deposits[i]) / values[i - 1] - 1 for i in range(1, len(values))
    ]


def compute_metrics(
    days: Sequence[date],
    values: Sequence[float],
    deposits: Sequence[float],
    *,
    bought: float,
    sold: float,
    risk_free_rate: float | None,
) -> Metrics:
    returns = np.array(daily_returns(values, deposits))
    curve = np.concatenate([[1.0], np.cumprod(1 + returns)])
    total = float(curve[-1] - 1)
    mdd = float((curve / np.maximum.accumulate(curve) - 1).min())
    years = (days[-1] - days[0]).days / DAYS_PER_YEAR
    if years < 1:
        return Metrics(total_return=total, mdd=mdd)

    cagr = float(curve[-1]) ** (1 / years) - 1
    volatility = float(returns.std(ddof=1)) * math.sqrt(TRADING_DAYS)
    # 하방 변동성: 손실이 난 날만 남기고(이익은 0) 전체 일수로 평균한다
    downside = math.sqrt(float((np.minimum(returns, 0) ** 2).mean()) * TRADING_DAYS)
    excess = None if risk_free_rate is None else cagr - risk_free_rate
    return Metrics(
        total_return=total,
        mdd=mdd,
        cagr=cagr,
        volatility=volatility,
        sharpe=excess / volatility if excess is not None and volatility else None,
        sortino=excess / downside if excess is not None and downside else None,
        turnover=min(bought, sold) / years / float(np.mean(values)),
    )


class YearReturn(BaseModel):
    year: int
    total_return: float
    partial: bool  # 1월 1일이나 연말까지 다 채우지 못한 해


class Drawdown(BaseModel):
    """가장 크게 떨어진 구간."""

    peak: date
    bottom: date
    recovered: date | None  # 종료일까지 되찾지 못했으면 None


def yearly_returns(days: Sequence[date], returns: Sequence[float]) -> list[YearReturn]:
    """해마다의 시간가중수익률. returns[i]는 days[i]에서 days[i+1]까지의 수익률이다."""
    growth: dict[int, float] = {}
    for day, value in zip(days[1:], returns, strict=True):
        growth[day.year] = growth.get(day.year, 1.0) * (1 + value)
    first, last = days[0], days[-1]
    return [
        YearReturn(
            year=year,
            total_return=total - 1,
            partial=(year == first.year and (first.month, first.day) > (1, 5))
            or (year == last.year and (last.month, last.day) < (12, 28)),
        )
        for year, total in growth.items()
    ]


def worst_drawdown(days: Sequence[date], returns: Sequence[float]) -> Drawdown | None:
    curve = np.concatenate([[1.0], np.cumprod(1 + np.array(returns))])
    top = np.maximum.accumulate(curve)
    bottom = int((curve / top - 1).argmin())
    if curve[bottom] >= top[bottom]:
        return None
    peak = int(curve[: bottom + 1].argmax())
    after = np.flatnonzero(curve[bottom:] >= top[bottom])
    return Drawdown(
        peak=days[peak],
        bottom=days[bottom],
        recovered=days[bottom + int(after[0])] if len(after) else None,
    )
