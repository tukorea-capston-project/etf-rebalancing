"""운용 테스트 준비: 가상 시세, 승인한 전략, 가짜 계좌, 시간을 앞으로 돌리는 도구."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import Any

import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

from app.auth.service import sign_up
from app.backtest.models import BacktestJob, JobStatus
from app.core.clock import KST
from app.core.config import KisMode, Settings, get_settings
from app.core.db import get_engine
from app.macro.judge import Judgement
from app.market_data.cache import clear_cache
from app.market_data.calendar import MarketCalendar
from app.market_data.models import EtfDailyPrice
from app.market_data.panel import PricePanel, load_panel
from app.strategy.models import StrategyDraft, StrategyVersion
from app.trading import planning, service
from app.trading.execution import run_orders
from app.trading.models import (
    AccountRecord,
    BatchStatus,
    Notification,
    Operation,
    OrderBatch,
    TradeOrder,
)
from app.trading.planning import after_morning, calculate_day
from tests.backtest.test_backtest import BOND, KR, US, make_strategy
from tests.conftest import empty_tables
from tests.synthetic import FakeEtf, save_prices
from tests.trading.fakes import FakeAccounts, FakeBroker

ETFS = [
    # 시작할 때는 상관이 낮은 069500이, 위험회피 국면에는 덜 출렁이는 229200이 뽑힌다.
    # 지정 ETF 두 개의 상관이 가장 높아 어느 쪽을 골라도 최대 상관은 커지지 않는다
    FakeEtf("069500", "가상 200", "코스피 200", 0.008, 1.0),
    FakeEtf("229200", "가상 코스피 고배당", "코스피 고배당", 0.002, 0.4),
    FakeEtf("360750", "가상 미국S&P500", "S&P 500", 0.003, 1.0),
    FakeEtf("133690", "가상 미국나스닥100", "NASDAQ 100", 0.003, 1.2),
    FakeEtf("114260", "가상 국고채3년", "KTB 3년", 0.0006, 0.0),
]
FIRST, LAST = date(2022, 1, 3), date(2025, 12, 30)
# 테스트는 주말만 쉬는 달력을 쓴다. 해마다 휴장일이 하나는 있어야 달력이 그 해를 안다
CALENDAR = MarketCalendar([date(y, 1, 1) for y in range(2022, 2027)])
MONDAY = date(2025, 9, 1)
PASSWORD = "password-1234"


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), KST)


@pytest.fixture(scope="session")
def _prices(tables: None) -> None:
    clear_cache()
    with Session(get_engine()) as session:
        empty_tables(session)
        save_prices(session, ETFS, FIRST, LAST)


@pytest.fixture
def db(_prices: None) -> Iterator[Session]:
    with Session(get_engine()) as session:
        empty_tables(session, keep=("etf_daily_price", "price_collection_log"))
        yield session


@dataclass
class Desk:
    """한 사용자의 운용을 시간 순서대로 진행한다."""

    db: Session
    user_id: int
    accounts: FakeAccounts
    settings: Settings
    day: date = MONDAY
    collected: date = MONDAY  # KRX 시세가 들어온 마지막 날

    @property
    def broker(self) -> FakeBroker:
        return self.accounts(self.db, self.user_id, KisMode(self.operation.mode))

    @property
    def operation(self) -> Operation:
        self.db.expire_all()
        return self.db.get(Operation, self.user_id) or Operation(user_id=self.user_id)

    @property
    def record(self) -> AccountRecord:
        self.db.expire_all()
        return self.db.get_one(
            AccountRecord, (self.user_id, KisMode(self.operation.mode))
        )

    def set_prices(self, day: date) -> None:
        rows = self.db.exec(
            select(EtfDailyPrice).where(EtfDailyPrice.trade_date == day)
        )
        prices = {r.code: r.close for r in rows}
        for broker in (self.accounts.mock, self.accounts.real):
            broker.prices = prices

    def approve(self, **changed: Any) -> int:
        """승인한 백테스트를 만들고 작업 ID를 돌려준다."""
        n = len(self.db.exec(select(BacktestJob)).all()) + 1
        holdings = changed.pop(
            "holdings",
            [
                ("069500", KR, 0.2, "생성"),
                ("360750", US, 0.2, "사용자종목"),
                ("133690", US, 0.2, "사용자종목"),
                ("114260", BOND, 0.4, "생성"),
            ],
        )
        strategy = make_strategy(holdings, **changed).model_copy(
            update={"portfolio_id": f"pf{n}"}
        )
        now = datetime.now(UTC)
        self.db.add(
            StrategyDraft(id=f"dr{n}", user_id=self.user_id, data={}, updated_at=now)
        )
        self.db.flush()
        self.db.add(
            StrategyVersion(
                portfolio_id=f"pf{n}",
                revision=1,
                user_id=self.user_id,
                draft_id=f"dr{n}",
                data=strategy.model_dump(mode="json"),
                created_at=now,
            )
        )
        self.db.flush()
        job = BacktestJob(
            user_id=self.user_id,
            portfolio_id=f"pf{n}",
            revision=1,
            status=JobStatus.DONE,
            requested_at=now,
            approved_at=now,
        )
        self.db.add(job)
        self.db.commit()
        assert job.id is not None
        return job.id

    def start(self, job_id: int | None = None, **changed: Any) -> None:
        self.set_prices(self.day)
        service.start(
            self.db,
            self.user_id,
            job_id or self.approve(),
            macro_enabled=changed.pop("macro_enabled", True),
            confirmed=changed.pop("confirmed", True),
            now=at(self.day, 10),
            calendar=CALENDAR,
            settings=self.settings,
            open_broker=self.accounts,
        )

    def close(self) -> list[str]:
        """16:00 계산."""
        self.set_prices(self.day)
        return calculate_day(self.db, self.day, CALENDAR, self.accounts)

    def morning(self, judgement: Judgement | None = None) -> list[str]:
        """다음 영업일 아침."""
        as_of, self.day = self.day, CALENDAR.next_open(self.day)
        self.collected = as_of
        for broker in (self.accounts.mock, self.accounts.real):
            broker.new_day()
        return after_morning(self.db, as_of, self.day, judgement, self.accounts)

    def orders(self, hour: int = 14, minute: int = 30) -> list[str]:
        return run_orders(
            self.db,
            at(self.day, hour, minute),
            self.settings,
            CALENDAR,
            self.accounts,
        )

    def trade(self) -> None:
        """주문 시간 내내 1분마다."""
        for minute in range(30, 60):
            self.orders(14, minute)
        for minute in range(20):
            self.orders(15, minute)

    def run_until_started(self, job_id: int | None = None, **changed: Any) -> None:
        self.start(job_id, **changed)
        self.close()
        self.morning()
        self.trade()

    def batches(self, *statuses: BatchStatus) -> list[OrderBatch]:
        self.db.expire_all()
        rows = self.db.exec(select(OrderBatch).order_by(OrderBatch.id))  # pyright: ignore[reportArgumentType]
        return [b for b in rows if not statuses or b.status in statuses]

    def trade_orders(self) -> list[TradeOrder]:
        self.db.expire_all()
        return list(self.db.exec(select(TradeOrder).order_by(TradeOrder.id)))  # pyright: ignore[reportArgumentType]

    def notices(self) -> list[str]:
        rows = self.db.exec(select(Notification).order_by(Notification.id))  # pyright: ignore[reportArgumentType]
        return [f"{n.subject}\n{n.body}" for n in rows]


@pytest.fixture
def desk(db: Session, monkeypatch: pytest.MonkeyPatch) -> Desk:
    user = sign_up(db, "a@example.com", PASSWORD)
    assert user.id is not None
    settings = get_settings().model_copy(update={"real_trading_enabled": False})
    made = Desk(db, user.id, FakeAccounts(), settings)
    # 시세는 미리 다 넣어 두었으므로, 그 시점까지 들어온 것만 보이게 한다
    monkeypatch.setattr(
        planning, "get_panel", lambda session, days: _panel(made.collected, days)
    )
    return made


@lru_cache(maxsize=64)
def _panel(until: date, days: int) -> PricePanel:
    with Session(get_engine()) as session:
        return load_panel(session, until - timedelta(days=days), until)


SECRET = SecretStr(PASSWORD)
