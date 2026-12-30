"""영업일 달력, VKOSPI, 금융투자협회, 미국 지표, KRX 하루 상한. 실제 API를 부르지 않는다."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from openpyxl import Workbook
from sqlmodel import Session, select
from yfinance.exceptions import YFTzMissingError

from app.core.clock import KST
from app.core.config import Settings
from app.market_data.budget import KrxCallBudget
from app.market_data.calendar import CalendarError, MarketCalendar, business_days
from app.market_data.indicators import US_SERIES, collect_indicators, collect_vkospi
from app.market_data.kofia import KofiaIndicatorSource, read_freesis
from app.market_data.models import (
    CollectionStatus,
    IndicatorValue,
    PriceCollectionLog,
)
from app.market_data.sources import (
    CollectionReport,
    FetchError,
    IndicatorPoint,
    SourceUnavailableError,
)
from app.market_data.yahoo import YahooIndicatorSource

CALENDAR = MarketCalendar([date(2026, 1, 1), date(2026, 1, 9)])
TODAY = date(2026, 1, 12)


def log(session: Session, *days: date) -> None:
    for day in days:
        session.add(
            PriceCollectionLog(
                trade_date=day,
                status=CollectionStatus.BUSINESS_DAY,
                checked_at=datetime.now(UTC),
            )
        )
    session.commit()


# --- 달력 -------------------------------------------------------------------------


def test_휴장일과_주말을_건너뛴다() -> None:
    assert CALENDAR.next_open(date(2026, 1, 8)) == date(2026, 1, 12)
    assert CALENDAR.previous_open(date(2026, 1, 12)) == date(2026, 1, 8)
    # 금요일이 휴장이면 목요일이 그 주의 마지막 영업일이다
    assert CALENDAR.is_week_end(date(2026, 1, 8))
    assert not CALENDAR.is_week_end(date(2026, 1, 7))


def test_휴장일을_모르는_해는_추측하지_않고_멈춘다() -> None:
    with pytest.raises(CalendarError, match="2027"):
        CALENDAR.next_open(date(2026, 12, 31))


def test_지금_쓰는_휴장일_파일로_다음_해까지_정할_수_있다() -> None:
    calendar = MarketCalendar.load()
    assert not calendar.is_open(date(2026, 12, 25))
    assert calendar.next_open(date(2026, 12, 30)).year == 2027


def test_지난_날은_수집_기록으로_앞날은_파일로_정한다(session: Session) -> None:
    log(session, date(2026, 1, 7), date(2026, 1, 9))  # 9일은 실제로 열렸다
    found = business_days(session, CALENDAR, date(2026, 1, 13))
    assert found == [date(2026, 1, d) for d in (7, 9, 12, 13)]
    [warning] = CALENDAR.warnings(session, TODAY)
    assert "2026-01-09" in warning


# --- KRX 한도와 VKOSPI ---------------------------------------------------------------


class FakeVkospi:
    name = "krx"

    def __init__(self, **answers: Any) -> None:
        self.answers = answers
        self.calls: list[date] = []

    def fetch_vkospi(self, trade_date: date) -> Decimal | None:
        self.calls.append(trade_date)
        answer = self.answers.get(f"d{trade_date.day}", Decimal("20.5"))
        if isinstance(answer, Exception):
            raise answer
        return answer


def saved(session: Session) -> dict[int, IndicatorValue]:
    return {v.period.day: v for v in session.exec(select(IndicatorValue))}


def test_하루_상한은_여러_번_실행해도_이어서_센다(
    session: Session, settings: Settings
) -> None:
    limited = settings.model_copy(update={"krx_max_calls_per_day": 3})
    first = KrxCallBudget(session, TODAY, limited, CollectionReport())
    first.spend()
    first.spend()
    again = KrxCallBudget(session, TODAY, limited, CollectionReport())
    assert again.exhausted_reason() is None
    again.spend()
    assert again.exhausted_reason()
    later = KrxCallBudget(session, TODAY, limited, CollectionReport())
    assert later.exhausted_reason()
    tomorrow = KrxCallBudget(session, date(2026, 1, 13), limited, CollectionReport())
    assert tomorrow.exhausted_reason() is None


def test_VKOSPI는_값이_없는_영업일만_받고_못_받은_날은_다시_받는다(
    session: Session, settings: Settings
) -> None:
    log(session, *(date(2026, 1, d) for d in (5, 6, 7)))
    source = FakeVkospi(d6=FetchError("끊김"), d7=None)
    report = CollectionReport()
    collect_vkospi(session, source, TODAY, settings, report)
    assert set(saved(session)) == {5} and len(report.warnings) == 2
    source = FakeVkospi()
    collect_vkospi(session, source, TODAY, settings, CollectionReport())
    assert source.calls == [date(2026, 1, 6), date(2026, 1, 7)]
    # 과거 값은 다음 영업일 08:00에 공개된 것으로 본다
    assert saved(session)[5].released_at == datetime(2026, 1, 6, 8, tzinfo=KST)


def test_KRX가_오류로_답하면_VKOSPI도_바로_멈춘다(
    session: Session, settings: Settings
) -> None:
    log(session, *(date(2026, 1, d) for d in (5, 6)))
    source = FakeVkospi(d5=SourceUnavailableError("한도 초과"))
    report = CollectionReport()
    collect_vkospi(session, source, TODAY, settings, report)
    assert len(source.calls) == 1 and report.stopped_reason
    collect_vkospi(session, source, TODAY, settings, report)
    assert len(source.calls) == 1


def test_KRX에_연달아_연결하지_못하면_멈춘다(
    session: Session, settings: Settings
) -> None:
    log(session, *(date(2026, 1, d) for d in (5, 6, 7, 8, 9)))
    down = FetchError("끊김")
    source = FakeVkospi(d5=down, d6=down, d8=down, d9=down)
    report = CollectionReport()
    collect_vkospi(session, source, TODAY, settings, report)
    assert len(source.calls) == 5  # 7일에 이어졌으므로 끝까지 간다
    source = FakeVkospi(**{f"d{d}": down for d in range(5, 10)})
    report = CollectionReport()
    collect_vkospi(session, source, TODAY, settings, report)
    assert len(source.calls) == 3
    assert report.stopped_reason and "3번" in report.stopped_reason


# --- 금융투자협회 --------------------------------------------------------------------


def kofia(body: Any) -> KofiaIndicatorSource:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    return KofiaIndicatorSource(
        "KEY-SECRET",
        timeout_seconds=1,
        max_retries=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def response(items: Any, code: str = "00") -> dict[str, Any]:
    body = {"totalCount": 2, "items": items}
    return {"response": {"header": {"resultCode": code}, "body": body}}


def test_신용융자_잔고를_날짜순으로_읽는다() -> None:
    items = {
        "item": [
            {"basDt": "20260106", "crdTrFingWhl": "200"},
            {"basDt": "20260105", "crdTrFingWhl": "100"},
        ]
    }
    found = kofia(response(items)).fetch_series("margin_loan", TODAY, TODAY)
    assert found == [
        IndicatorPoint(date(2026, 1, 5), Decimal(100)),
        IndicatorPoint(date(2026, 1, 6), Decimal(200)),
    ]
    assert kofia(response("")).fetch_series("deposits", TODAY, TODAY) == []


def test_공공데이터포털_오류에_인증키를_남기지_않는다() -> None:
    for body in (response({}, "30"), ["이상한 응답"]):
        with pytest.raises(SourceUnavailableError) as e:
            kofia(body).fetch_series("deposits", TODAY, TODAY)
        assert "KEY-SECRET" not in str(e.value)


def test_FreeSIS_엑셀은_백만원_단위를_원으로_바꾼다(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    for row in (
        ["신용공여 잔고"], ["단위 : 백만원"], ["일자", "신용융자"], [None, "전체"],
        ["2021/10/29", "23,456"], ["2021/10/28", 23_000], ["2021/10/27", "-"],
    ):  # fmt: skip
        sheet.append(row)
    book.save(tmp_path / "credit_balance_2021.xlsx")
    assert read_freesis("margin_loan", tmp_path) == [
        IndicatorPoint(date(2021, 10, 28), Decimal(23_000_000_000)),
        IndicatorPoint(date(2021, 10, 29), Decimal(23_456_000_000)),
    ]
    assert read_freesis("deposits", tmp_path) == []


# --- 미국 지표 ---------------------------------------------------------------------


def test_야후에_연결하지_못하면_수집이_죽지_않고_경고로_남는다(
    session: Session,
) -> None:
    def fetch(*_: object) -> list[tuple[date, float]]:
        raise YFTzMissingError("^TNX")

    source = YahooIndicatorSource(timeout_seconds=1, max_retries=0, fetch=fetch)
    report = CollectionReport()
    collect_indicators(session, source, US_SERIES, TODAY, report)
    assert len(report.warnings) == len(US_SERIES)


def test_장이_끝나지_않은_날의_미국_값은_받지_않는다() -> None:
    raw = [(date(2026, 1, 8), 4.1234567), (date(2026, 1, 9), 4.2)]
    source = YahooIndicatorSource(
        timeout_seconds=1,
        max_retries=0,
        fetch=lambda *_: raw,
        now=lambda: datetime(2026, 1, 10, 5, 59, tzinfo=KST),
    )
    assert source.fetch_series("us10y", TODAY, TODAY) == [
        IndicatorPoint(date(2026, 1, 8), Decimal("4.1235"))
    ]
