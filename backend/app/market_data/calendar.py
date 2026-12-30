"""미래 영업일 달력. 휴장일 YAML로 판별한다(docs/market-data.md 미래 영업일 달력).

휴장일이 적혀 있지 않은 연도는 추측하지 않고 CalendarError로 멈춘다.
"""

from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlmodel import Session, col, select

from app.market_data.indicators import past_business_days
from app.market_data.models import CollectionStatus, PriceCollectionLog

HOLIDAYS_PATH = Path(__file__).resolve().parents[2] / "config" / "market_holidays.yaml"
# 이 날부터 다음 해 휴장일이 없으면 경고한다
_NEXT_YEAR_CHECK = (12, 1)


class CalendarError(Exception):
    """휴장일을 몰라 영업일을 정할 수 없다."""


class Holiday(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    name: str
    source: str  # 근거(공지 URL 등)

    @field_validator("name", "source")
    @classmethod
    def _required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name과 source(근거)는 비울 수 없다")
        return value


class _HolidayFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    holidays: list[Holiday]

    @model_validator(mode="after")
    def _check(self) -> Self:
        days = [h.date for h in self.holidays]
        if len(set(days)) != len(days):
            raise ValueError("휴장일이 중복되어 있다")
        if weekend := [str(d) for d in days if d.weekday() >= 5]:
            raise ValueError(f"주말은 적지 않는다: {weekend}")
        return self


class MarketCalendar:
    def __init__(self, holidays: Sequence[date]) -> None:
        self._holidays = set(holidays)
        self._years = {d.year for d in holidays}

    @classmethod
    def load(cls, path: Path = HOLIDAYS_PATH) -> "MarketCalendar":
        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f)
        return cls([h.date for h in _HolidayFile.model_validate(data).holidays])

    def is_open(self, day: date) -> bool:
        if day.year not in self._years:
            raise CalendarError(
                f"market_holidays.yaml에 {day.year}년 휴장일이 없어 영업일을 정할 수 없다"
            )
        return day.weekday() < 5 and day not in self._holidays

    def next_open(self, day: date) -> date:
        """그날 뒤의 첫 영업일."""
        day += timedelta(days=1)
        while not self.is_open(day):
            day += timedelta(days=1)
        return day

    def previous_open(self, day: date) -> date:
        """그날 앞의 마지막 영업일."""
        day -= timedelta(days=1)
        while not self.is_open(day):
            day -= timedelta(days=1)
        return day

    def is_week_end(self, day: date) -> bool:
        """그 주의 마지막 영업일인지."""
        following = self.next_open(day)
        return following.isocalendar()[:2] != day.isocalendar()[:2]

    def open_days(self, start: date, end: date) -> list[date]:
        days = (start + timedelta(days=i) for i in range((end - start).days + 1))
        return [d for d in days if self.is_open(d)]

    def warnings(self, session: Session, today: date) -> list[str]:
        """다음 해 휴장일이 빠졌거나, KRX가 알려 준 휴장일과 YAML이 어긋나면 알린다."""
        found: list[str] = []
        if (today.month, today.day) >= _NEXT_YEAR_CHECK and (
            today.year + 1 not in self._years
        ):
            found.append(f"market_holidays.yaml에 {today.year + 1}년 휴장일이 없다")
        logs = session.exec(
            select(PriceCollectionLog).where(
                col(PriceCollectionLog.trade_date) >= today - timedelta(days=14),
                col(PriceCollectionLog.status).in_(
                    [CollectionStatus.BUSINESS_DAY, CollectionStatus.HOLIDAY]
                ),
            )
        )
        for log in logs:
            if log.trade_date.year not in self._years:
                continue
            was_open = log.status == CollectionStatus.BUSINESS_DAY
            if was_open != self.is_open(log.trade_date):
                actual = "영업일" if was_open else "휴장일"
                found.append(
                    f"{log.trade_date}는 KRX에서 {actual}인데 market_holidays.yaml과 다르다"
                )
        return found


def business_days(
    session: Session, calendar: MarketCalendar, until: date
) -> list[date]:
    """지난 영업일(수집 기록)과 앞으로의 영업일(휴장일 YAML)을 이은 달력."""
    past = [d for d in past_business_days(session) if d <= until]
    if not past:
        raise CalendarError("수집한 시세가 없어 지난 영업일을 알 수 없다")
    return past + calendar.open_days(past[-1] + timedelta(days=1), until)
