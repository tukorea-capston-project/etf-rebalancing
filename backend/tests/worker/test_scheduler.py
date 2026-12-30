"""예약 작업의 시각, 재시도, 놓친 작업. 규칙은 docs/architecture.md."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from typing import Any

import pytest
from sqlmodel import Session, select

from app.auth.service import sign_up
from app.core.clock import KST
from app.core.config import get_settings
from app.macro.models import MarketState
from app.macro.service import judge_day, latest_state, read, skip_day
from app.market_data import prices
from app.market_data.calendar import MarketCalendar
from app.market_data.service import Sources
from app.market_data.sources import CollectionReport, DailyQuote, IndicatorPoint
from app.trading.notices import send_pending
from app.trading.records import notify
from app.worker import scheduler
from app.worker.models import JobRun
from tests.macro.fakes import save_indicators
from tests.synthetic import BASIC_ETFS, save_prices

FRIDAY, MONDAY = date(2025, 9, 5), date(2025, 9, 8)
CALENDAR = MarketCalendar([date(2025, 1, 1), date(2026, 1, 1)])


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST)


class Calls:
    """작업이 언제 불렸는지 센다."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.names: list[str] = []
        self.finish = {"아침": True, "저녁수집": True}
        jobs = [
            scheduler.Job(
                j.name, j.begin, j.every, self._make(j.name), j.until, j.open_days_only
            )
            for j in scheduler.JOBS
        ]
        monkeypatch.setattr(scheduler, "JOBS", jobs)

    def _make(self, name: str) -> Callable[..., str | None]:
        def run(*_: object) -> str | None:
            self.names.append(name)
            if not self.finish.get(name, False):
                raise scheduler.NotFinishedError("아직")
            return None

        return run


def worker(**changed: Any) -> scheduler.Worker:
    settings = get_settings().model_copy(update={"smtp_host": ""})
    sources = changed.pop("sources", None)
    return scheduler.Worker(settings, sources, CALENDAR, **changed)  # type: ignore[arg-type]


def test_시각마다_맞는_작업만_한다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, w = Calls(monkeypatch), worker()

    def tick(day: date, hour: int, minute: int = 0) -> list[str]:
        calls.names.clear()
        w.tick(db, at(day, hour, minute))
        return list(calls.names)

    assert tick(MONDAY, 7, 59) == []
    assert tick(MONDAY, 8) == ["아침"]
    assert tick(MONDAY, 8, 10) == []  # 끝난 작업은 다시 하지 않는다
    assert tick(MONDAY, 14, 30) == ["주문"]
    assert tick(MONDAY, 14, 31) == ["주문"]  # 주문은 시간 내내 되풀이한다
    assert tick(MONDAY, 15, 50) == []
    assert tick(MONDAY, 16) == ["계산"]
    assert tick(MONDAY, 18) == ["계산", "저녁수집"]
    saturday = MONDAY + timedelta(days=5)
    assert tick(saturday, 10) == [] and tick(saturday, 18) == ["저녁수집"]


def test_끝나지_않은_아침_작업은_10분마다_다시_한다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, w = Calls(monkeypatch), worker()
    calls.finish["아침"] = False
    for minute in (0, 5, 10, 11, 20):
        w.tick(db, at(MONDAY, 8, minute))
    assert calls.names == ["아침"] * 3
    record = db.get_one(JobRun, ("아침", MONDAY))
    assert (record.attempts, record.finished_at) == (3, None)


def test_한_작업이_실패해도_주문은_한다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, w = Calls(monkeypatch), worker()

    def broken(*_: object) -> None:
        raise RuntimeError("비밀이 섞인 메시지")

    scheduler.JOBS[0] = scheduler.Job(
        "아침", scheduler.MORNING, timedelta(minutes=10), broken
    )
    w.tick(db, at(MONDAY, 14, 30))
    assert calls.names == ["주문"]
    assert db.get_one(JobRun, ("아침", MONDAY)).message == "오류: RuntimeError"


def test_휴장일을_모르는_해에는_주문하지_않는다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls, w = Calls(monkeypatch), worker()
    w.tick(db, at(date(2027, 1, 4), 14, 30))
    assert calls.names == []


def test_서비스_DB에는_허용한_서버에서만_붙는다() -> None:
    settings = get_settings().model_copy(
        update={"postgres_port": 15432, "worker_enabled": False}
    )
    with pytest.raises(SystemExit):
        scheduler.check_allowed(settings)
    scheduler.check_allowed(settings.model_copy(update={"worker_enabled": True}))


# --- 아침 작업 ----------------------------------------------------------------------


class FakeMarket:
    """KRX와 야후. ready가 거짓이면 KRX가 아직 비어 있다."""

    name = "test"

    def __init__(self, ready: bool) -> None:
        self.ready = ready
        self.calls = 0

    def fetch_daily(self, trade_date: date) -> list[DailyQuote]:
        self.calls += 1
        if not self.ready:
            return []
        return [
            DailyQuote(
                trade_date=trade_date, code="069500", name="가상 200",
                close=10_000, change=0, change_rate=None, nav=None, open=None,
                high=None, low=None, volume=None, trade_value=10**9,
                market_cap=None, net_assets=10**11, listed_shares=None,
                index_name="코스피 200", index_close=None, index_change=None,
                index_change_rate=None,
            )
        ]  # fmt: skip

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        value = {"us10y": "3", "us3m": "2.5", "sp500": "1000"}[indicator_id]
        return [IndicatorPoint(FRIDAY, Decimal(value))]


@pytest.fixture
def market(db: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    # 시세를 넣어 둔 날부터만 수집하게 한다
    monkeypatch.setattr(prices, "COLLECTION_START", date(2025, 7, 1))
    thursday = FRIDAY - timedelta(days=1)
    save_prices(db, BASIC_ETFS[:1], date(2025, 7, 1), thursday)
    save_indicators(db, date(2018, 1, 1), thursday)
    return db


def last(session: Session) -> MarketState:
    state = latest_state(session)
    assert state is not None
    return state


def test_방금_받은_값까지_써서_판단한다(market: Session) -> None:
    fake = FakeMarket(ready=True)
    w = worker(sources=Sources(prices=fake, distributions=None, us=fake))  # type: ignore[arg-type]
    w.settings = w.settings.model_copy(update={"krx_request_interval_seconds": 0})
    w.clock = lambda: datetime.now(KST) + timedelta(seconds=1)
    w.tick(market, at(MONDAY, 8))
    state = last(market)
    assert state.as_of == FRIDAY
    found = read(state)
    assert found.kind == "정기"  # 금요일은 그 주의 마지막 영업일이다
    assert found.assessment.readings["us_10y"].period == FRIDAY
    assert market.get_one(JobRun, ("아침", MONDAY)).finished_at is not None


def test_KRX가_비어_있으면_14시까지_기다리고_국면을_유지한다(market: Session) -> None:
    judge_day(market, FRIDAY - timedelta(days=1), at(FRIDAY, 9), CALENDAR)
    before = read(last(market)).after
    fake = FakeMarket(ready=False)
    w = worker(sources=Sources(prices=fake, distributions=None))  # type: ignore[arg-type]
    for hour in (8, 13):
        w.tick(market, at(MONDAY, hour))
        assert last(market).as_of < FRIDAY
    w.tick(market, at(MONDAY, 14))
    state = last(market)
    assert state.as_of == FRIDAY and state.skipped
    assert read(state).after == before
    # 뒤늦게 들어와도 이미 건너뛴 판단은 다시 하지 않는다
    fake.ready = True
    w.tick(market, at(MONDAY, 14, 10))
    assert last(market).skipped


def test_처음에는_과거를_이어서_판단하고_다시_하지_않는다(market: Session) -> None:
    thursday = FRIDAY - timedelta(days=1)
    first = judge_day(market, thursday, at(FRIDAY, 9), CALENDAR)
    rows = market.exec(select(MarketState)).all()
    assert rows[-1].as_of == thursday or len(rows) > 1
    assert first is not None and not market.get_one(MarketState, thursday).replayed
    again = judge_day(market, thursday, at(FRIDAY, 10), CALENDAR)
    assert again == first
    skip_day(market, thursday, at(FRIDAY, 14), "이미 판단했다")
    assert market.get_one(MarketState, thursday).skipped is None


# --- 알림 메일 -----------------------------------------------------------------------


def test_알림은_한_번만_보내고_실패하면_다시_보낸다(db: Session) -> None:
    user_id = sign_up(db, "a@example.com", "password-1234").id
    assert user_id is not None
    notify(db, user_id, "제목", "본문")
    db.commit()
    settings = get_settings().model_copy(
        update={"smtp_host": "smtp.example.com", "smtp_from": "bot@example.com"}
    )
    sent: list[EmailMessage] = []

    def fail(*_: object) -> None:
        raise OSError("연결 실패")

    assert send_pending(db, settings, fail) == 0
    assert send_pending(db, settings, lambda _, m: sent.append(m)) == 1
    assert send_pending(db, settings, lambda _, m: sent.append(m)) == 0
    assert sent[0]["To"] == "a@example.com" and "제목" in sent[0]["Subject"]


def test_메일_서버를_정하지_않으면_보내지_않는다(db: Session) -> None:
    settings = get_settings().model_copy(update={"smtp_host": ""})
    assert send_pending(db, settings, lambda *_: pytest.fail("보냈다")) == 0


def test_워커가_부르는_수집_결과의_경고를_남긴다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def collect(*_: object) -> CollectionReport:
        return CollectionReport(warnings=["경고 하나"])

    monkeypatch.setattr(scheduler, "collect_evening", collect)
    worker().tick(db, at(MONDAY + timedelta(days=5), 18))
    saturday = MONDAY + timedelta(days=5)
    assert db.get_one(JobRun, ("저녁수집", saturday)).message == "경고 하나"
