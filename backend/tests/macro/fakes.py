"""거시판단 테스트용 가상 지표."""

from datetime import date, datetime, time, timedelta
from typing import Any

import numpy as np
from sqlalchemy import insert
from sqlmodel import Session

from app.core.clock import KST
from app.macro.indicators import RAW_SERIES, IndicatorData, RawSeries
from app.market_data.models import IndicatorValue
from tests.synthetic import business_days

FIRST, LAST = date(2008, 1, 1), date(2024, 12, 31)


def make_data(
    start: date = FIRST,
    end: date = LAST,
    *,
    shift: dict[str, tuple[date, float]] | None = None,
    without: tuple[str, ...] = (),
    seed: int = 3,
) -> IndicatorData:
    """평소에는 조금씩 움직이는 지표. shift는 {지표: (날짜, 그날부터 더할 값)}이다."""
    days = business_days(start, end)
    base = dict.fromkeys(RAW_SERIES, 1000.0) | {
        "ktb10y": 3.0, "ktb3y": 2.5, "cd91": 2.5, "us10y": 3.0, "us3m": 2.5,
        "vkospi": 18.0,
    }  # fmt: skip
    series: dict[str, RawSeries] = {}
    for n, name in enumerate(RAW_SERIES):
        if name in without:
            continue
        rng = np.random.default_rng([seed, n])
        scale = 0.02 if base[name] < 10 else base[name] * 0.005
        # 평균으로 돌아오는 움직임이라 오래 두면 축이 중립에 머문다
        level, values = 0.0, []
        for step in rng.normal(0, 1, len(days)):
            level = 0.97 * level + step
            values.append(base[name] + scale * level)
        found = np.array(values)
        if shift and name in shift:
            since, amount = shift[name]
            found[[d >= since for d in days]] += amount
        released = [
            datetime.combine(d + timedelta(days=1), time(6), KST).timestamp()
            for d in days
        ]
        series[name] = RawSeries(
            np.array([d.toordinal() for d in days]), found, np.array(released)
        )
    empty = RawSeries(np.array([], dtype=np.int64), np.array([]), np.array([]))
    return IndicatorData({name: series.get(name, empty) for name in RAW_SERIES})


def save_indicators(session: Session, start: date, end: date, **options: Any) -> None:
    """가상 지표를 DB에 넣는다. 처음 받은 시각은 가정 공개 시각과 같게 둔다."""
    for name, raw in make_data(start, end, **options).series.items():
        rows = [
            {
                "indicator_id": name,
                "period": date.fromordinal(int(period)),
                "value": round(float(value), 6),
                "source": "가상",
                "released_at": (moment := datetime.fromtimestamp(released, KST)),
                "fetched_at": moment,
            }
            for period, value, released in zip(
                raw.periods, raw.values, raw.released, strict=True
            )
        ]
        if rows:
            session.execute(insert(IndicatorValue), rows)
    session.commit()
