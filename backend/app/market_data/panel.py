"""시세를 (영업일 × 종목) 행렬로 담는다. 투자 대상 선정, 포트폴리오 생성, 백테스트가 함께 쓴다.

모든 조회는 날짜 위치(`t`)를 받아 그날까지의 데이터만 돌려준다(미래 정보 누설 방지).
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import Double, Integer, cast, or_
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlmodel import Session, col, func, select

from app.market_data.models import EtfDailyPrice, EtfDistribution

Matrix = NDArray[np.float64]


@dataclass(frozen=True)
class PriceRow:
    trade_date: date
    code: str
    name: str
    index_name: str | None
    close: float
    nav: float | None
    net_assets: float | None
    trade_value: float | None


@dataclass
class PricePanel:
    days: list[date]
    codes: list[str]
    close: Matrix  # 시세가 없는 날은 NaN
    nav: Matrix
    net_assets: Matrix
    trade_value: Matrix
    # 종목코드 → [(그 이름이 시작된 날짜 위치, 종목명, 기초지수명)]. 이름은 바뀔 수 있다.
    labels: dict[str, list[tuple[int, str, str | None]]]
    distributions: dict[str, dict[date, float]]  # 종목코드 → 분배락일 → 주당 분배금

    @classmethod
    def build(
        cls,
        rows: Iterable[PriceRow],
        distributions: Mapping[str, Mapping[date, float]] | None = None,
    ) -> "PricePanel":
        """행은 날짜순이 아니어도 된다."""
        ordered = sorted(rows, key=lambda r: r.trade_date)
        days = sorted({r.trade_date for r in ordered})
        codes = sorted({r.code for r in ordered})
        t_of = {d: i for i, d in enumerate(days)}
        j_of = {c: j for j, c in enumerate(codes)}
        matrices = [np.full((len(days), len(codes)), np.nan) for _ in range(4)]
        labels: dict[str, list[tuple[int, str, str | None]]] = {c: [] for c in codes}
        for r in ordered:
            t, j = t_of[r.trade_date], j_of[r.code]
            for m, value in zip(
                matrices, (r.close, r.nav, r.net_assets, r.trade_value), strict=True
            ):
                if value is not None:
                    m[t, j] = value
            history = labels[r.code]
            if not history or history[-1][1:] != (r.name, r.index_name):
                history.append((t, r.name, r.index_name))
        return cls(
            days,
            codes,
            *matrices,
            labels=labels,
            distributions={c: dict(v) for c, v in (distributions or {}).items()},
        )

    # --- 위치 찾기 ---

    @cached_property
    def index(self) -> dict[str, int]:
        return {c: j for j, c in enumerate(self.codes)}

    @cached_property
    def _ordinals(self) -> NDArray[np.int64]:
        return np.array([d.toordinal() for d in self.days], dtype=np.int64)

    def day_index(self, day: date) -> int:
        """그날 또는 그 전 마지막 영업일의 위치. 없으면 -1."""
        return bisect_right(self.days, day) - 1

    @cached_property
    def _listed(self) -> tuple[NDArray[np.intp], NDArray[np.intp]]:
        has = ~np.isnan(self.close)
        first = has.argmax(axis=0)
        last = len(self.days) - 1 - has[::-1].argmax(axis=0)
        return first, last

    def first_index(self, code: str) -> int:
        """상장일(시세가 처음 나타난 날)의 위치."""
        return int(self._listed[0][self.index[code]])

    def is_last_day(self, code: str, t: int) -> bool:
        """상장폐지일인지. 수집한 마지막 영업일까지 시세가 있으면 아직 상장 중이다."""
        last = int(self._listed[1][self.index[code]])
        return last == t and last < len(self.days) - 1

    # --- 값 ---

    @cached_property
    def _filled(self) -> Matrix:
        """시세가 없는 날을 직전 종가로 채운 종가. 상장 전은 NaN, 상장폐지 뒤는 마지막 값."""
        filled = self.close.copy()
        for t in range(1, len(filled)):
            missing = np.isnan(filled[t])
            filled[t, missing] = filled[t - 1, missing]
        return filled

    def price(self, code: str, t: int) -> float:
        """평가에 쓰는 종가. 그날 시세가 없으면 직전 종가."""
        return float(self._filled[t, self.index[code]])

    def traded(self, code: str, t: int) -> bool:
        return not np.isnan(self.close[t, self.index[code]])

    def net_assets_on(self, t: int) -> NDArray[np.float64]:
        """종목별로 t일까지 공개된 마지막 순자산총액. 최근 10영업일에 없으면 NaN."""
        window = self.net_assets[max(t - 10, 0) : t + 1]
        latest = window[0].copy()
        for row in window[1:]:
            known = ~np.isnan(row)
            latest[known] = row[known]
        return latest

    def label(self, code: str, t: int) -> tuple[str, str | None]:
        """그날의 종목명과 기초지수명."""
        history = self.labels[code]
        i = max(bisect_right([h[0] for h in history], t) - 1, 0)
        return history[i][1], history[i][2]

    def _distribution_sum(self, code: str, after: date, until: date) -> float:
        return sum(
            amount
            for day, amount in self.distributions.get(code, {}).items()
            if after < day <= until
        )

    def distribution_on(self, code: str, t: int) -> float:
        """t일이 분배락일이면 주당 분배금. 휴장일로 적힌 분배락일은 다음 영업일로 본다."""
        if t == 0:
            return 0.0
        return self._distribution_sum(code, self.days[t - 1], self.days[t])

    def total_return(self, code: str, start: int, end: int) -> float:
        """두 날짜 위치 사이의 수익률. 분배금을 더한다."""
        paid = self._distribution_sum(code, self.days[start], self.days[end])
        return (self.price(code, end) + paid) / self.price(code, start) - 1

    def week_points(self, t: int, weeks: int) -> list[int] | None:
        """t일부터 7일 간격으로 거슬러 간 날짜 위치 weeks+1개(오래된 순)."""
        wanted = self._ordinals[t] - 7 * np.arange(weeks, -1, -1)
        points = np.searchsorted(self._ordinals, wanted, side="right") - 1
        return points.tolist() if points[0] >= 0 else None

    def weekly_returns(self, codes: list[str], t: int, weeks: int) -> Matrix:
        """직전 weeks주의 주간 수익률(주 × 종목). 분배금을 더한 수익률이다.

        분배금을 더하지 않으면 분배락일의 가격 하락이 손실로 잡혀, 변동성이 작은
        채권 ETF의 변동성이 크게 부풀려진다.
        """
        points = self.week_points(t, weeks)
        if points is None:
            raise ValueError("선정 기간만큼의 시세가 없다")
        prices = self._filled[np.ix_(points, [self.index[c] for c in codes])]
        if np.isnan(prices).any():
            raise ValueError("선정 기간 전체의 시세가 없는 ETF가 있다")
        ends = [self.days[p] for p in points]
        paid = np.zeros((weeks, len(codes)))
        for j, code in enumerate(codes):
            for day, amount in self.distributions.get(code, {}).items():
                w = bisect_left(ends, day) - 1
                if 0 <= w < weeks:
                    paid[w, j] += amount
        return (prices[1:] + paid) / prices[:-1] - 1

    def nav_return(self, code: str, t: int, weeks: int) -> float:
        """선정 기간 동안 분배금을 더한 NAV 수익률. NAV가 없으면 종가를 쓴다."""
        points = self.week_points(t, weeks)
        if points is None:
            raise ValueError("선정 기간만큼의 시세가 없다")
        j = self.index[code]
        start, end = points[0], t

        def value(at: int) -> float:
            window = self.nav[max(at - 10, 0) : at + 1, j]
            valid = window[~np.isnan(window)]
            return float(valid[-1]) if len(valid) else float(self._filled[at, j])

        paid = self._distribution_sum(code, self.days[start], self.days[end])
        return (value(end) + paid) / value(start) - 1


def load_panel(session: Session, start: date, end: date) -> PricePanel:
    """DB에서 기간의 시세와 분배금을 읽는다.

    전체 기간은 200만 행이 넘으므로 행마다 객체를 만들지 않고 종목별 배열로 받는다.
    """
    price = EtfDailyPrice
    in_period = col(price.trade_date).between(start, end)

    def series(column: Any) -> Any:
        return func.array_agg(
            aggregate_order_by(cast(column, Double), col(price.trade_date))
        )

    by_code = session.execute(
        select(  # pyright: ignore[reportCallIssue]
            col(price.code),
            func.array_agg(
                aggregate_order_by(
                    cast(col(price.trade_date) - start, Integer), col(price.trade_date)
                )
            ),
            series(price.close),
            series(price.nav),
            series(price.net_assets),
            series(price.trade_value),
        )
        .where(in_period)
        .group_by(col(price.code))
        .order_by(col(price.code))
    ).all()
    offsets = sorted({d for row in by_code for d in row[1]})
    days = [start + timedelta(days=d) for d in offsets]
    position = np.full((end - start).days + 1, -1)
    position[offsets] = np.arange(len(offsets))
    codes = [row[0] for row in by_code]
    matrices = [np.full((len(days), len(codes)), np.nan) for _ in range(4)]
    for j, (_, at, *columns) in enumerate(by_code):
        rows = position[at]
        for m, values in zip(matrices, columns, strict=True):
            m[rows, j] = np.array(values, dtype=np.float64)  # 빈 값은 NaN이 된다

    # 종목명이나 기초지수명이 바뀐 날만 읽는다
    by_day = {"partition_by": col(price.code), "order_by": col(price.trade_date)}
    named = (
        select(  # pyright: ignore[reportCallIssue]
            col(price.code),
            col(price.trade_date),
            col(price.name),
            col(price.index_name),
            func.row_number().over(**by_day).label("n"),
            func.lag(col(price.name)).over(**by_day).label("old_name"),
            func.lag(col(price.index_name)).over(**by_day).label("old_index"),
        )
        .where(in_period)
        .subquery()
    )
    n = named.c
    labels: dict[str, list[tuple[int, str, str | None]]] = {c: [] for c in codes}
    for code, day, name, index_name in session.execute(
        select(n.code, n.trade_date, n.name, n.index_name)
        .where(
            or_(
                n.n == 1,
                n.name != n.old_name,
                n.index_name.is_distinct_from(n.old_index),
            )
        )
        .order_by(n.code, n.trade_date)
    ):
        labels[code].append((int(position[(day - start).days]), name, index_name))

    distributions: dict[str, dict[date, float]] = {}
    for item in session.exec(
        select(EtfDistribution).where(col(EtfDistribution.ex_date).between(start, end))
    ):
        distributions.setdefault(item.code, {})[item.ex_date] = float(item.amount)
    return PricePanel(
        days, codes, *matrices, labels=labels, distributions=distributions
    )
