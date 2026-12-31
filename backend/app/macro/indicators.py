"""국면 지표와 축 점수. 설계는 docs/macro.md 국면 지표, 축 점수.

모든 값은 "날짜가 기준일 이하이고 판단 시각 전에 발표된 것"만 읽는다. 운용과 백테스트가 같은 함수를
쓰고, 기준일과 판단 시각만 다르다.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel
from sqlmodel import Session, col, func, select

from app.macro.regimes import Axis, MacroPolicy
from app.macro.statements import last_fetched, load_stances
from app.market_data.models import IndicatorValue

Array = NDArray[np.float64]
Days = NDArray[np.int64]  # date.toordinal()

RAW_SERIES = (
    "ktb10y",
    "ktb3y",
    "cd91",
    "kospi",
    "usdkrw",
    "us10y",
    "us3m",
    "sp500",
    "vkospi",
    "margin_loan",
    "deposits",
)
POLICY_STANCE = "bok_statement"
_TURBULENCE = ("kospi", "ktb10y", "usdkrw", "sp500", "us10y")
_YIELDS = {"ktb10y", "us10y"}
_MAD_TO_STD = 1.4826


@dataclass(frozen=True)
class RawSeries:
    periods: Days
    values: Array
    released: Array  # UTC 초


@dataclass(frozen=True)
class IndicatorData:
    """지표 원자료 전체. 읽을 때는 반드시 `view`로 시점을 정한다."""

    series: Mapping[str, RawSeries]

    def view(self, as_of: date, judged_at: datetime) -> "IndicatorView":
        day, moment = as_of.toordinal(), judged_at.timestamp()
        seen: dict[str, tuple[Days, Array]] = {}
        for name, raw in self.series.items():
            known = (raw.periods <= day) & (raw.released < moment)
            seen[name] = raw.periods[known], raw.values[known]
        return IndicatorView(day, seen)


def load_indicators(session: Session) -> IndicatorData:
    rows: dict[str, list[tuple[int, float, float]]] = {i: [] for i in RAW_SERIES}
    query = (
        select(IndicatorValue)
        .where(col(IndicatorValue.indicator_id).in_(RAW_SERIES))
        .order_by(col(IndicatorValue.period))
    )
    for v in session.exec(query):
        rows[v.indicator_id].append(
            (v.period.toordinal(), float(v.value), v.released_at.timestamp())
        )
    if stances := load_stances(session):
        rows[POLICY_STANCE] = [
            (s.meeting_date.toordinal(), s.direction, s.released_at.timestamp())
            for s in stances
        ]
    return IndicatorData(
        {
            name: RawSeries(
                np.array([r[0] for r in items], dtype=np.int64),
                np.array([r[1] for r in items], dtype=np.float64),
                np.array([r[2] for r in items], dtype=np.float64),
            )
            for name, items in rows.items()
        }
    )


def latest_fetch(session: Session) -> datetime | None:
    """국면 지표를 마지막으로 받은 시각. 국고채·미국 금리가 없으면 국면을 판단할 수 없어 None."""
    fetched = [
        session.exec(
            select(func.max(col(IndicatorValue.fetched_at))).where(
                IndicatorValue.indicator_id == name
            )
        ).one()
        for name in RAW_SERIES
    ]
    known = [f for f in [*fetched, last_fetched(session)] if f is not None]
    needed = fetched[RAW_SERIES.index("ktb10y")], fetched[RAW_SERIES.index("us10y")]
    return max(known) if None not in needed else None


@dataclass(frozen=True)
class IndicatorView:
    """한 판단 시점에 알 수 있던 값."""

    day: int
    known: Mapping[str, tuple[Days, Array]]

    def last_day(self, names: Sequence[str], stale_days: int) -> int | None:
        """지표가 모두 있는 가장 최근 날짜. 너무 오래됐으면 받지 못한 것으로 보고 None."""
        recent = [
            {int(d) for d in periods[np.searchsorted(periods, self.day - stale_days) :]}
            for periods, _ in (self.known[n] for n in names)
        ]
        return max(set.intersection(*recent), default=None)

    def at(self, name: str, days: Days, stale_days: int) -> Array:
        """날짜마다 그날 이전의 마지막 값. 없거나 너무 오래된 값이면 NaN이다."""
        periods, values = self.known[name]
        if not len(periods):
            return np.full(len(days), np.nan)
        i = np.searchsorted(periods, days, side="right") - 1
        found = values[np.maximum(i, 0)]
        too_old = days - periods[np.maximum(i, 0)] > stale_days
        return np.where((i < 0) | too_old, np.nan, found)

    def stance(self, weeks: int) -> Array | None:
        """주마다의 금통위 정책 방향. 다음 결정문까지 유지하므로 오래된 값도 쓴다."""
        periods, values = self.known.get(POLICY_STANCE, (np.array([]), np.array([])))
        if not len(periods):
            return None
        days = self.day - 7 * np.arange(weeks - 1, -1, -1)
        i = np.searchsorted(periods, days, side="right") - 1
        return np.where(i < 0, np.nan, values[np.maximum(i, 0)])

    def weekly(
        self, names: Sequence[str], weeks: int, stale_days: int
    ) -> list[Array] | None:
        """가장 최근 날짜에서 7일씩 거슬러 간 weeks개의 값(오래된 순)."""
        last = self.last_day(names, stale_days)
        if last is None:
            return None
        days = last - 7 * np.arange(weeks - 1, -1, -1)
        return [self.at(n, days, stale_days) for n in names]


class IndicatorReading(BaseModel):
    """판단에 쓴 지표 하나. 화면과 알림이 읽는다."""

    value: float
    z: float | None = None  # 방향을 곱하기 전
    contribution: float | None = None  # 방향을 곱한 Z-Score
    period: date


class Assessment(BaseModel):
    """한 시점의 축 점수. 점수를 낼 수 없는 축은 들어 있지 않다."""

    scores: dict[Axis, float] = {}
    correlations: dict[Axis, float] = {}
    readings: dict[str, IndicatorReading] = {}
    missing: list[str] = []


# --- 지표마다의 계산 ----------------------------------------------------------


def _z(values: Array, clip: float) -> Array | None:
    """중앙값과 MAD로 만든 Z-Score. 기준 기간을 채우지 못했거나 MAD가 0이면 None."""
    if np.isnan(values[0]) or np.isnan(values[-1]):
        return None
    median = np.nanmedian(values)
    mad = np.nanmedian(np.abs(values - median)) * _MAD_TO_STD
    if mad <= 0:
        return None
    return np.clip((values - median) / mad, -clip, clip)


def _level(series: Array, policy: MacroPolicy) -> Array | None:
    return _z(series, policy.z_clip)


def _change(series: Array, policy: MacroPolicy, *, relative: bool) -> Array | None:
    """4·13·52주 변화의 Z-Score 평균."""
    window = policy.zscore_window_weeks
    found: list[Array] = []
    for weeks in policy.change_windows_weeks:
        now, before = series[-window:], series[-window - weeks : -weeks]
        z = _z(now / before - 1 if relative else now - before, policy.z_clip)
        if z is None:
            return None
        found.append(z)
    return np.mean(found, axis=0)


def _turbulence(series: Sequence[Array], window: int) -> Array:
    """주마다, 그 주를 뺀 직전 기간의 평균·공분산에서 벗어난 정도(마할라노비스 거리)."""
    returns = np.column_stack(
        [
            -np.diff(s) if name in _YIELDS else s[1:] / s[:-1] - 1
            for name, s in zip(_TURBULENCE, series, strict=True)
        ]
    )
    # 기간마다 평균·공분산을 새로 더하지 않고 누적합의 차이로 구한다
    bad = np.isnan(returns).any(axis=1)
    filled = np.where(bad[:, None], 0.0, returns)
    total = _running_sum(filled)
    products = _running_sum(filled[:, :, None] * filled[:, None, :])
    bad_weeks = _running_sum(bad.astype(np.float64))

    result = np.full(window, np.nan)
    usable = (bad_weeks[window:-1] - bad_weeks[: -window - 1] == 0) & ~bad[window:]
    if usable.any():
        mean = (total[window:-1] - total[: -window - 1])[usable] / window
        square = (products[window:-1] - products[: -window - 1])[usable]
        cov = (square - window * mean[:, :, None] * mean[:, None, :]) / (window - 1)
        gap = returns[window:][usable] - mean
        solved = np.linalg.solve(cov, gap[:, :, None])[:, :, 0]
        result[usable] = (gap * solved).sum(axis=1)
    return result


def _running_sum(values: Array) -> Array:
    """앞에 0을 붙인 누적합. i부터 j 전까지의 합은 [j] − [i]다."""
    return np.concatenate([np.zeros((1, *values.shape[1:])), values.cumsum(axis=0)])


def _daily_correlation(
    view: IndicatorView, stock: str, bond_yield: str, policy: MacroPolicy
) -> tuple[float, int] | None:
    """주가 수익률과 금리 변화(부호를 바꿈)의 상관계수와 마지막 날짜."""
    last = view.last_day([stock, bond_yield], policy.stale_days)
    if last is None:
        return None
    # 함께 있는 날이 모자라지 않게 넉넉히 잘라 비교한다
    recent = slice(-2 * policy.correlation_days, None)
    stock_days, stock_values = (a[recent] for a in view.known[stock])
    bond_days, bond_values = (a[recent] for a in view.known[bond_yield])
    _, i, j = np.intersect1d(
        stock_days, bond_days, assume_unique=True, return_indices=True
    )
    n = policy.correlation_days + 1
    if len(i) < n:
        return None
    price, rate = stock_values[i[-n:]], bond_values[j[-n:]]
    stock_return, bond_return = price[1:] / price[:-1] - 1, -np.diff(rate)
    if stock_return.std() == 0 or bond_return.std() == 0:
        return None
    return float(np.corrcoef(stock_return, bond_return)[0, 1]), last


@dataclass(frozen=True)
class _Indicator:
    """축 점수에 들어가는 지표. compute는 (지금 값, 기준 기간의 Z-Score)를 돌려준다."""

    indicator_id: str
    name: str
    axes: tuple[Axis, ...]
    direction: int
    inputs: tuple[str, ...]
    compute: Callable[[list[Array], MacroPolicy], tuple[float, Array | None]]
    extra_weeks: Callable[[MacroPolicy], int] = field(default=lambda p: 0)


def _longest(policy: MacroPolicy) -> int:
    return max(policy.change_windows_weeks)


INDICATORS = [
    _Indicator(
        "ktb_yield_change",
        "국고채 10년 금리 변화",
        (Axis.RATE,),
        1,
        ("ktb10y",),
        lambda s, p: (float(s[0][-1]), _change(s[0], p, relative=False)),
        _longest,
    ),
    _Indicator(
        "us_10y",
        "미국 10년 국채 금리 변화",
        (Axis.RATE, Axis.US_RATE),
        1,
        ("us10y",),
        lambda s, p: (float(s[0][-1]), _change(s[0], p, relative=False)),
        _longest,
    ),
    _Indicator(
        "term_spread",
        "장단기 금리차(국고채 10년 − 3년)",
        (Axis.RATE,),
        -1,
        ("ktb10y", "ktb3y"),
        lambda s, p: (float((s[0] - s[1])[-1]), _level(s[0] - s[1], p)),
    ),
    _Indicator(
        "us_term_spread",
        "미국 장단기 금리차(10년 − 3개월)",
        (Axis.US_RATE,),
        -1,
        ("us10y", "us3m"),
        lambda s, p: (float((s[0] - s[1])[-1]), _level(s[0] - s[1], p)),
    ),
    _Indicator(
        "vkospi",
        "VKOSPI",
        (Axis.RISK,),
        -1,
        ("vkospi",),
        lambda s, p: (float(s[0][-1]), _level(s[0], p)),
    ),
    _Indicator(
        "margin_loan",
        "신용융자 잔고 변화",
        (Axis.RISK,),
        1,
        ("margin_loan",),
        lambda s, p: (float(s[0][-1]), _change(s[0], p, relative=True)),
        _longest,
    ),
    _Indicator(
        "deposits",
        "투자자예탁금 변화",
        (Axis.RISK,),
        1,
        ("deposits",),
        lambda s, p: (float(s[0][-1]), _change(s[0], p, relative=True)),
        _longest,
    ),
    _Indicator(
        "turbulence",
        "금융난류 지수",
        (Axis.RISK,),
        -1,
        _TURBULENCE,
        lambda s, p: _with_level(_turbulence(s, p.zscore_window_weeks), p),
        lambda p: p.zscore_window_weeks + 1,
    ),
]
NEWS_MOOD = "news_mood"  # 아직 수집하지 않아 늘 받지 못한 지표로 남긴다
INDICATOR_NAMES = {i.indicator_id: i.name for i in INDICATORS} | {
    "hedge_cost": "환헤지 비용(한미 단기금리차)",
    "stock_bond_corr": "주식·채권 상관계수",
    "us_stock_bond_corr": "미국 주식·채권 상관계수",
    NEWS_MOOD: "뉴스 헤드라인 분위기 점수",
    POLICY_STANCE: "금통위 정책 방향",
}
INDICATOR_AXES = {i.indicator_id: i.axes for i in INDICATORS} | {
    POLICY_STANCE: (Axis.RATE,)
}


def _with_level(series: Array, policy: MacroPolicy) -> tuple[float, Array | None]:
    return float(series[-1]), _level(series, policy)


# --- 축 점수 ------------------------------------------------------------------


def assess(view: IndicatorView, policy: MacroPolicy) -> Assessment:
    result = Assessment()
    window = policy.zscore_window_weeks
    by_axis: dict[Axis, list[Array]] = {}
    for item in INDICATORS:
        series = view.weekly(
            item.inputs, window + item.extra_weeks(policy), policy.stale_days
        )
        value, z = item.compute(series, policy) if series else (np.nan, None)
        if z is None:
            result.missing.append(item.indicator_id)
            continue
        signed = item.direction * z
        last = view.last_day(item.inputs, policy.stale_days)
        assert last is not None
        result.readings[item.indicator_id] = IndicatorReading(
            value=value,
            z=float(z[-1]),
            contribution=float(signed[-1]),
            period=date.fromordinal(last),
        )
        for axis in item.axes:
            by_axis.setdefault(axis, []).append(signed)

    # 금통위 정책 방향은 범주라 Z-Score 없이 ±1을 그대로 평균에 넣는다
    stance = view.stance(window)
    if stance is None:
        result.missing.append(POLICY_STANCE)
    else:
        by_axis.setdefault(Axis.RATE, []).append(stance)
        result.readings[POLICY_STANCE] = IndicatorReading(
            value=float(stance[-1]),
            contribution=float(stance[-1]),
            period=date.fromordinal(int(view.known[POLICY_STANCE][0][-1])),
        )

    for axis, columns in by_axis.items():
        score = _restandardize(np.mean(columns, axis=0))
        if score is not None:
            result.scores[axis] = score

    # 환헤지 축은 Z-Score 없이 비용의 크기(연 %p)로 판단한다
    last = view.last_day(["us3m", "cd91"], policy.stale_days)
    if last is None:
        result.missing.append("hedge_cost")
    else:
        us, kr = view.weekly(["us3m", "cd91"], 1, policy.stale_days) or ([], [])
        cost = float(us[0] - kr[0])
        result.scores[Axis.HEDGE] = cost
        result.readings["hedge_cost"] = IndicatorReading(
            value=cost, period=date.fromordinal(last)
        )

    for axis, name, stock, bond in (
        (Axis.RATE, "stock_bond_corr", "kospi", "ktb10y"),
        (Axis.US_RATE, "us_stock_bond_corr", "sp500", "us10y"),
    ):
        found = _daily_correlation(view, stock, bond, policy)
        if found is None:
            result.missing.append(name)
            continue
        result.correlations[axis] = found[0]
        result.readings[name] = IndicatorReading(
            value=found[0], period=date.fromordinal(found[1])
        )
    result.missing.append(NEWS_MOOD)
    return result


def _restandardize(average: Array) -> float | None:
    """지표 평균을 같은 기준 기간으로 다시 표준화한다. 지표가 모두 있는 주만 쓴다."""
    known = average[~np.isnan(average)]
    median = np.median(known)
    mad = np.median(np.abs(known - median)) * _MAD_TO_STD
    return float((average[-1] - median) / mad) if mad > 0 else None
