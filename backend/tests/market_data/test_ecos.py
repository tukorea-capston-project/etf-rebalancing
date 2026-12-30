"""ECOS 금리 수집 테스트. 실제 API 대신 정해 둔 응답을 쓴다."""

from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from sqlmodel import Session, col, select

from app.market_data.ecos import EcosIndicatorSource
from app.market_data.indicators import (
    ECOS_SERIES,
    average_rate,
    collect_indicators,
)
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

KEY = "secret-key"


def source(handler: httpx.MockTransport) -> EcosIndicatorSource:
    return EcosIndicatorSource(
        KEY,
        timeout_seconds=1,
        max_retries=1,
        client=httpx.Client(transport=handler),
        sleep=lambda _: None,
    )


def fetch(body: object, status: int = 200) -> list[IndicatorPoint]:
    handler = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    return source(handler).fetch_series("cd91", date(2026, 12, 1), date(2026, 12, 2))


def test_금리를_읽는다() -> None:
    rows = [
        {"TIME": "20261201", "DATA_VALUE": "3.4"},
        {"TIME": "20261202", "DATA_VALUE": "3.42"},
    ]
    points = fetch({"StatisticSearch": {"list_total_count": 2, "row": rows}})
    assert points == [
        IndicatorPoint(date(2026, 12, 1), Decimal("3.4")),
        IndicatorPoint(date(2026, 12, 2), Decimal("3.42")),
    ]


def test_자료가_없으면_빈_목록이고_오류는_구분한다() -> None:
    assert fetch({"RESULT": {"CODE": "INFO-200", "MESSAGE": "없음"}}) == []
    with pytest.raises(SourceUnavailableError, match="INFO-100"):
        fetch({"RESULT": {"CODE": "INFO-100", "MESSAGE": "인증키 오류"}})
    with pytest.raises(SourceUnavailableError, match="500"):
        fetch({}, status=500)


def test_인증키를_예외에_남기지_않는다() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot open {request.url}")

    with pytest.raises(FetchError) as e:
        source(httpx.MockTransport(fail)).fetch_series(
            "cd91", date(2026, 12, 1), date(2026, 12, 2)
        )
    assert KEY not in str(e.value) and e.value.__cause__ is None


class FakeEcos:
    name = "ecos"

    def __init__(self, *points: tuple[date, str]) -> None:
        self.points = [IndicatorPoint(d, Decimal(v)) for d, v in points]
        self.asked: list[tuple[date, date]] = []

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        self.asked.append((start, end))
        return [p for p in self.points if start <= p.period <= end]


CD91 = [s for s in ECOS_SERIES if s.indicator_id == "cd91"]
FRIDAY, MONDAY = date(2024, 3, 8), date(2024, 3, 11)


def test_새_날짜만_더하고_바뀐_값은_경고만_한다(session: Session) -> None:
    session.add(
        PriceCollectionLog(
            trade_date=MONDAY,
            status=CollectionStatus.BUSINESS_DAY,
            checked_at=datetime.now(UTC),
        )
    )
    session.commit()
    report = CollectionReport()
    collect_indicators(session, FakeEcos((FRIDAY, "3.6")), CD91, MONDAY, report)
    first = session.exec(select(IndicatorValue)).one()
    # 처음 받는 과거 값은 다음 영업일(월요일) 낮 12시에 공개된 것으로 본다
    assert first.released_at == datetime(2024, 3, 11, 3, tzinfo=UTC)

    later = FakeEcos((FRIDAY, "3.7"), (MONDAY, "3.8"))
    collect_indicators(session, later, CD91, MONDAY, report)
    values = session.exec(
        select(IndicatorValue).order_by(col(IndicatorValue.period))
    ).all()
    assert [v.value for v in values] == [Decimal("3.6"), Decimal("3.8")]
    # 늦게 받은 값은 받은 시각부터 알 수 있었다
    assert values[1].released_at == values[1].fetched_at
    assert report.indicator_rows == 2 and len(report.warnings) == 1


def test_기간의_평균_금리를_비율로_돌려준다(session: Session) -> None:
    ecos = FakeEcos((FRIDAY, "3.0"), (MONDAY, "4.0"))
    collect_indicators(session, ecos, CD91, MONDAY, CollectionReport())
    assert average_rate(session, "cd91", FRIDAY, MONDAY) == pytest.approx(0.035)
    assert average_rate(session, "cd91", MONDAY, MONDAY) == pytest.approx(0.04)
    assert average_rate(session, "cd91", date(2020, 1, 1), date(2020, 2, 1)) is None
