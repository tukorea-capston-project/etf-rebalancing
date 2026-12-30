"""예약 작업 워커. 시각표만 두고 로직은 각 도메인의 service가 맡는다(docs/architecture.md 예약 작업).

`backend/`에서: uv run python -m app.worker.scheduler
EC2에서 하나만 띄운다. 상태를 모두 DB에 두어 언제 다시 떠도 이어서 한다.
"""

import logging
import time as clock
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from sqlalchemy import Connection, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, col, func, select

from app.core.clock import now_kst
from app.core.config import LOCAL_DB_PORT, TEST_DB_PORT, Settings, get_settings
from app.core.db import get_engine
from app.macro import service as macro
from app.market_data.calendar import CalendarError, MarketCalendar
from app.market_data.models import CollectionStatus, PriceCollectionLog
from app.market_data.service import Sources, collect_evening, collect_morning
from app.trading.credentials import OpenBroker, open_broker
from app.trading.execution import run_orders
from app.trading.notices import send_pending
from app.trading.planning import after_morning, calculate_day, postpone_starts
from app.trading.service import start_waiting_changes
from app.worker.models import JobRun

logger = logging.getLogger(__name__)

TICK_SECONDS = 20
RETRY_SECONDS = 10
# 예약 작업 워커가 하나만 뜨게 하는 PostgreSQL 잠금 번호
_LOCK_ID = 7_305_001

MORNING = time(8, 0)
JUDGE_DEADLINE = time(14, 0)  # 국면 판단과 아침 계산의 재시도 마감
ORDERS_FROM = time(14, 30)
ORDERS_UNTIL = time(15, 40)  # 15:15에 취소한 주문의 결과까지 확인한다
CALCULATE = time(16, 0)
EVENING = time(18, 0)

_TEN_MINUTES = timedelta(minutes=10)


@dataclass(frozen=True)
class Job:
    name: str
    begin: time
    every: timedelta  # 끝나지 않았을 때 다시 하는 간격
    run: Callable[["Worker", Session, datetime], str | None]
    until: time = time.max
    open_days_only: bool = True


class NotFinishedError(Exception):
    """아직 끝나지 않아 간격을 두고 다시 한다. 메시지는 기록에 남긴다."""


@dataclass
class Worker:
    settings: Settings
    sources: Sources
    calendar: MarketCalendar
    open_broker: OpenBroker = open_broker
    clock: Callable[[], datetime] = now_kst
    _reported: set[tuple[str, date]] = field(default_factory=set)

    def tick(self, session: Session, now: datetime) -> None:
        """지금 할 일을 모두 한 번씩 한다. now는 한국 시간이다."""
        try:
            is_open = self.calendar.is_open(now.date())
        except CalendarError as e:
            # 영업일을 추측하지 않는다. 달력이 필요 없는 저녁 수집만 한다
            self._report_once("calendar", now.date(), str(e))
            is_open = False
        for job in JOBS:
            if job.open_days_only and not is_open:
                continue
            if job.begin <= now.time() <= job.until:
                self._run(session, job, now)
        send_pending(session, self.settings)

    def _run(self, session: Session, job: Job, now: datetime) -> None:
        record = session.get(JobRun, (job.name, now.date()))
        if record and (
            record.finished_at is not None or now - record.last_run_at < job.every
        ):
            return
        record = record or JobRun(job=job.name, day=now.date(), last_run_at=now)
        record.attempts += 1
        record.last_run_at = now
        session.add(record)
        session.commit()
        try:
            message = job.run(self, session, now)
        except NotFinishedError as e:
            session.rollback()
            finished, message = False, str(e)
        except OperationalError:
            raise  # DB가 끊겼으면 연결부터 다시 한다
        except Exception as e:
            # 한 작업이 실패해도 다른 작업(특히 주문)은 계속한다
            session.rollback()
            logger.exception("%s 실패", job.name)
            finished, message = False, f"오류: {type(e).__name__}"
        else:
            finished = True
        record = session.get_one(JobRun, (job.name, now.date()))
        if message and message != record.message:
            logger.warning("%s: %s", job.name, message)
        record.message = message
        if finished:
            record.finished_at = now
        session.add(record)
        session.commit()

    def _report_once(self, what: str, day: date, message: str) -> None:
        if (what, day) not in self._reported:
            self._reported.add((what, day))
            logger.error(message)


def _has_prices(session: Session, day: date) -> bool:
    log = session.get(PriceCollectionLog, day)
    return log is not None and log.status == CollectionStatus.BUSINESS_DAY


def _join(messages: list[str]) -> str | None:
    return " / ".join(messages) or None


def _morning(worker: Worker, session: Session, now: datetime) -> str | None:
    """아침 수집 → 국면 판단 → 오늘 낼 주문 정하기."""
    today = now.date()
    as_of = worker.calendar.previous_open(today)
    warnings: list[str] = []
    if not _has_prices(session, as_of) or not _collected(session, today):
        report = collect_morning(session, worker.sources, worker.settings, today)
        warnings = report.warnings
        if report.stopped_reason:
            warnings.append(report.stopped_reason)
    if not _has_prices(session, as_of):
        if now.time() >= JUDGE_DEADLINE:
            macro.skip_day(session, as_of, now, "KRX 데이터가 들어오지 않았다")
            postpone_starts(session, today)
        raise NotFinishedError(
            _join([f"{as_of} KRX 시세가 아직 없다", *warnings]) or ""
        )
    if now.time() >= JUDGE_DEADLINE:
        # 늦게 들어온 데이터로 판단하지 않는다. 주문은 전날 계산한 대로 나간다
        macro.skip_day(session, as_of, now, "14:00까지 판단하지 못했다")
        postpone_starts(session, today)
        return _join(["14:00까지 끝내지 못해 국면 판단을 건너뛰었다", *warnings])
    # 방금 받은 값은 받은 시각이 발표 시각이다. 작업을 시작한 시각으로 판단하면 그 값을 못 본다
    judgement = macro.judge_day(session, as_of, worker.clock(), worker.calendar)
    problems = after_morning(session, as_of, today, judgement, worker.open_broker)
    if problems:
        raise NotFinishedError(_join([*problems, *warnings]) or "")
    return _join(warnings)


def _collected(session: Session, today: date) -> bool:
    """오늘 이미 아침 수집을 했는지. 계산만 다시 할 때 KRX를 또 부르지 않는다."""
    last = session.exec(select(func.max(col(PriceCollectionLog.checked_at)))).one()
    return last is not None and last.astimezone(now_kst().tzinfo).date() == today


def _orders(worker: Worker, session: Session, now: datetime) -> str | None:
    problems = run_orders(
        session, now, worker.settings, worker.calendar, worker.open_broker
    )
    problems += start_waiting_changes(session, now, worker.calendar, worker.open_broker)
    raise NotFinishedError(_join(problems) or "")  # 주문 시간 내내 되풀이한다


def _calculate(worker: Worker, session: Session, now: datetime) -> str | None:
    problems = calculate_day(session, now.date(), worker.calendar, worker.open_broker)
    # 16:00 뒤에 재개한 사용자도 계산하도록 저녁까지 되풀이한다
    raise NotFinishedError(_join(problems) or "")


def _evening(worker: Worker, session: Session, now: datetime) -> str | None:
    return _join(collect_evening(session, worker.sources, now.date()).warnings)


JOBS = [
    Job("아침", MORNING, _TEN_MINUTES, _morning),
    Job("주문", ORDERS_FROM, timedelta(seconds=55), _orders, until=ORDERS_UNTIL),
    Job("계산", CALCULATE, _TEN_MINUTES, _calculate),
    Job("저녁수집", EVENING, timedelta(hours=1), _evening, open_days_only=False),
]


def check_allowed(settings: Settings) -> None:
    """팀원 PC에서 서비스 DB의 예약 작업을 돌리면 수집과 주문이 겹친다."""
    if not settings.worker_enabled and settings.postgres_port not in (
        TEST_DB_PORT,
        LOCAL_DB_PORT,
    ):
        raise SystemExit(
            "예약 작업 워커는 EC2(WORKER_ENABLED=true)나 자기 PC의 DB"
            f"(POSTGRES_PORT={TEST_DB_PORT} 또는 {LOCAL_DB_PORT})에서만 실행합니다."
        )


def _lock(connection: Connection) -> bool:
    return bool(
        connection.execute(
            text("SELECT pg_try_advisory_lock(:id)"), {"id": _LOCK_ID}
        ).scalar_one()
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    # 요청 주소에 인증키가 들어가는 출처가 있다
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = get_settings()
    check_allowed(settings)
    try:
        sources = Sources.from_settings(settings)
    except ValueError as e:
        raise SystemExit(str(e)) from e  # 인증키가 없다
    worker = Worker(settings, sources, MarketCalendar.load())
    while True:
        try:
            with get_engine().connect() as connection:
                if not _lock(connection):
                    logger.warning("다른 예약 작업 워커가 실행 중이라 기다립니다")
                    clock.sleep(RETRY_SECONDS)
                    continue
                connection.commit()
                logger.info("예약 작업 워커 시작")
                while True:
                    connection.execute(text("SELECT 1"))  # 잠금을 쥔 연결이 살아 있는지
                    connection.commit()
                    with Session(get_engine()) as session:
                        worker.tick(session, now_kst())
                    clock.sleep(TICK_SECONDS)
        except OperationalError as e:
            logger.warning("DB에 연결할 수 없어 다시 시도합니다: %s", type(e).__name__)
            clock.sleep(RETRY_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
