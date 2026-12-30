"""금리·지수·증시자금 같은 날짜별 지표 수집. 설계는 docs/market-data.md 국면 지표."""

import logging
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlmodel import Session, col, func, select

from app.core.clock import KST, now_utc
from app.core.config import Settings
from app.market_data.budget import KrxCallBudget
from app.market_data.models import (
    CollectionStatus,
    IndicatorValue,
    PriceCollectionLog,
)
from app.market_data.sources import (
    CollectionReport,
    FetchError,
    IndicatorPoint,
    IndicatorSource,
    SourceUnavailableError,
    VkospiSource,
)

logger = logging.getLogger(__name__)

# 국면 지표의 기준 기간을 채우려고 시세보다 일찍부터 받는다
INDICATOR_START = date(2000, 1, 1)
# 나중에 고쳐진 값을 알아채려고 이미 받은 기간도 이만큼 다시 받아 비교한다
INDICATOR_RECHECK = timedelta(days=14)


@dataclass(frozen=True)
class ReleaseRule:
    """가정 공개 시각(잠정). 기준일에서 영업일이나 달력일로 며칠 뒤 몇 시인지."""

    at: time
    business_days: int = 0
    calendar_days: int = 0

    def released(self, period: date, calendar: Sequence[date]) -> datetime:
        day = period + timedelta(days=self.calendar_days)
        for _ in range(self.business_days):
            day = _next_business_day(day, calendar)
        return datetime.combine(day, self.at, KST)


@dataclass(frozen=True)
class Series:
    indicator_id: str
    release: ReleaseRule


_ECOS = ReleaseRule(time(12, 0), business_days=1)
_US_CLOSE = ReleaseRule(time(6, 0), calendar_days=1)
_KRX = ReleaseRule(time(8, 0), business_days=1)
_KOFIA = ReleaseRule(time(13, 0), business_days=3)

# 출처별로 받는 지표. 코드와 티커는 각 출처 파일에 있다
ECOS_SERIES = [Series(i, _ECOS) for i in ("cd91", "ktb10y", "ktb3y", "kospi", "usdkrw")]
US_SERIES = [Series(i, _US_CLOSE) for i in ("us10y", "us3m", "sp500")]
KOFIA_SERIES = [Series(i, _KOFIA) for i in ("margin_loan", "deposits")]
VKOSPI = Series("vkospi", _KRX)


def _next_business_day(day: date, calendar: Sequence[date]) -> date:
    """다음 영업일. 영업일 기록 밖의 날짜는 다음 평일로 본다."""
    i = bisect_right(calendar, day)
    if i < len(calendar) and calendar[0] <= day:
        return calendar[i]
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def past_business_days(session: Session) -> list[date]:
    """KRX 시세가 있었던 날. 과거 영업일 달력이다."""
    return list(
        session.exec(
            select(col(PriceCollectionLog.trade_date))
            .where(PriceCollectionLog.status == CollectionStatus.BUSINESS_DAY)
            .order_by(col(PriceCollectionLog.trade_date))
        )
    )


def save_points(
    session: Session,
    series: Series,
    points: Sequence[IndicatorPoint],
    source_name: str,
    calendar: Sequence[date],
    report: CollectionReport,
    *,
    history: bool,
) -> None:
    """저장하지 않은 날짜만 더한다. 이미 저장한 값이 달라져 오면 경고만 한다.

    `history`는 수집을 시작하기 전에 이미 공개된 과거 값이라는 뜻이다. 과거 값은 가정한 공개 시각을
    쓰고, 그 뒤로는 받은 시각이 더 늦으면 그것을 쓴다.
    """
    if not points:
        return
    indicator_id = series.indicator_id
    stored = {
        v.period: v.value
        for v in session.exec(
            select(IndicatorValue).where(
                IndicatorValue.indicator_id == indicator_id,
                col(IndicatorValue.period) >= min(p.period for p in points),
            )
        )
    }
    now = now_utc()
    for p in points:
        if p.period in stored:
            if stored[p.period] != p.value:
                report.warnings.append(
                    f"{indicator_id} {p.period} 값이 {stored[p.period]}에서 "
                    f"{p.value}로 바뀌어 왔지만 저장한 값을 유지했다"
                )
            continue
        released = series.release.released(p.period, calendar)
        session.add(
            IndicatorValue(
                indicator_id=indicator_id,
                period=p.period,
                value=p.value,
                source=source_name,
                released_at=released if history else max(released, now),
                fetched_at=now,
            )
        )
        report.indicator_rows += 1
    session.commit()


def _last_period(session: Session, indicator_id: str) -> date | None:
    return session.exec(
        select(func.max(IndicatorValue.period)).where(
            IndicatorValue.indicator_id == indicator_id
        )
    ).one()


def collect_indicators(
    session: Session,
    source: IndicatorSource,
    series: Sequence[Series],
    today: date,
    report: CollectionReport,
) -> None:
    """기간으로 한 번에 받을 수 있는 출처(ECOS, yfinance, 공공데이터포털)의 지표를 받는다."""
    calendar = past_business_days(session)
    for s in series:
        last = _last_period(session, s.indicator_id)
        start = last - INDICATOR_RECHECK if last else INDICATOR_START
        try:
            points = source.fetch_series(s.indicator_id, start, today)
        except (FetchError, SourceUnavailableError) as e:
            report.warnings.append(f"{s.indicator_id} 값을 받지 못했다: {e}")
            continue
        save_points(
            session, s, points, source.name, calendar, report, history=last is None
        )


def collect_vkospi(
    session: Session,
    source: VkospiSource,
    today: date,
    settings: Settings,
    report: CollectionReport,
) -> None:
    """VKOSPI는 날짜마다 한 번씩 받아야 한다. 영업일 중 값이 없는 날을 오래된 것부터 받는다."""
    if report.stopped_reason:
        return  # 시세 수집이 멈췄으면 같은 한도를 쓰는 VKOSPI도 받지 않는다
    calendar = past_business_days(session)
    stored = select(IndicatorValue).where(
        IndicatorValue.indicator_id == VKOSPI.indicator_id
    )
    saved: set[date] = set()
    first_fetched: datetime | None = None
    for v in session.exec(stored):
        saved.add(v.period)
        first_fetched = min(first_fetched or v.fetched_at, v.fetched_at)
    budget = KrxCallBudget(session, today, settings, report)
    missing = [d for d in calendar if d not in saved]
    for i, day in enumerate(missing, 1):
        if i % 100 == 0:
            logger.info("VKOSPI 수집 %d/%d (%s)", i, len(missing), day)
        if reason := budget.exhausted_reason():
            report.stopped_reason = reason
            return
        budget.spend()
        try:
            value = source.fetch_vkospi(day)
        except SourceUnavailableError as e:
            report.stopped_reason = f"KRX 오류 응답으로 멈췄다: {e}"
            return
        except FetchError as e:
            budget.record(connected=False)
            report.warnings.append(f"{day} VKOSPI를 받지 못했다: {e}")
            continue
        budget.record(connected=True)
        if value is None:
            # 시세보다 늦게 올라올 수 있어 다음 실행 때 다시 받는다
            report.warnings.append(f"{day} KRX 응답에 VKOSPI가 없다")
            continue
        released = VKOSPI.release.released(day, calendar)
        save_points(
            session,
            VKOSPI,
            [IndicatorPoint(day, value)],
            source.name,
            calendar,
            report,
            # 여러 번에 나눠 받는 과거 값도, 처음 받기 시작한 때보다 먼저 공개됐으면 과거 값이다
            history=first_fetched is None or released <= first_fetched,
        )
        first_fetched = first_fetched or now_utc()


def average_rate(
    session: Session, indicator_id: str, start: date, end: date
) -> float | None:
    """기간 안에서 값이 있는 날의 평균 금리(비율). 연 3.4%면 0.034다."""
    value = session.exec(
        select(func.avg(IndicatorValue.value)).where(
            IndicatorValue.indicator_id == indicator_id,
            col(IndicatorValue.period).between(start, end),
        )
    ).one()
    return None if value is None else float(value) / 100
