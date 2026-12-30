"""운용의 시작과 청산이 상태를 바꾸는 방법. 조건 검사는 service.py가 한다."""

from datetime import date, datetime

from sqlmodel import Session

from app.backtest.models import BacktestJob
from app.core.clock import now_utc
from app.core.config import KisMode
from app.market_data.calendar import MarketCalendar
from app.strategy.schema import Strategy
from app.strategy.service import get_version
from app.trading.broker import Balance
from app.trading.models import (
    BatchKind,
    Operation,
    OperationStatus,
    OrderBatch,
)
from app.trading.planning import Market, order_day
from app.trading.records import (
    account_record,
    add_event,
    day_text,
    discard_batches,
    notify,
)

MODE_NAMES = {KisMode.MOCK: "모의", KisMode.REAL: "실전"}


def first_open(calendar: MarketCalendar, day: date) -> date:
    """그날이 영업일이면 그날, 휴장일이면 다음 영업일."""
    return day if calendar.is_open(day) else calendar.next_open(day)


def begin(
    session: Session,
    operation: Operation,
    job: BacktestJob,
    macro_enabled: bool,
    cash: int,
    calendar: MarketCalendar,
    now: datetime,
    event: str,
) -> None:
    """현금만 있는 계좌에서 시작한다. 첫 목표 비중은 다음 영업일 아침에 정한다."""
    version = get_version(session, operation.user_id, job.portfolio_id, job.revision)
    strategy = Strategy.model_validate(version.data)
    mode = KisMode(operation.mode)
    capital = strategy.amounts.capital_krw
    record = account_record(session, operation.user_id, mode)
    record.holdings = {}
    record.reserve_krw = max(cash - capital, 0) if mode is KisMode.MOCK else 0
    session.add(record)

    operation.status = OperationStatus.STARTING
    operation.portfolio_id, operation.revision = job.portfolio_id, job.revision
    operation.backtest_id = job.id
    operation.macro_enabled = macro_enabled
    operation.started_on = first_open(calendar, now.date())
    operation.next_backtest_id = None
    operation.slots, operation.regimes = [], {}
    operation.regime_since = operation.full_due = None
    operation.last_calculated = operation.last_deposit = None
    session.add(operation)
    discard_batches(session, operation.user_id)

    text = (
        f"'{strategy.name}' 전략의 {MODE_NAMES[mode]} 운용을 시작합니다. "
        f"{day_text(operation.started_on)} 종가로 계산해 다음 영업일 오후에 주문합니다."
    )
    if mode is KisMode.MOCK and cash < capital:
        text += (
            f"\n모의 계좌의 현금({cash:,}원)이 초기 투자금({capital:,}원)보다 적어 "
            "있는 돈으로 시작합니다."
        )
    add_event(
        session,
        operation.user_id,
        event,
        text,
        portfolio_id=job.portfolio_id,
        revision=job.revision,
        mode=mode.value,
    )
    notify(session, operation.user_id, event, text)


def end(session: Session, operation: Operation, text: str) -> None:
    operation.status = OperationStatus.ENDED
    operation.portfolio_id = operation.revision = operation.backtest_id = None
    operation.next_backtest_id = None
    operation.slots, operation.regimes = [], {}
    operation.started_on = operation.regime_since = operation.full_due = None
    operation.halt_reason = operation.halt_detail = operation.halted_at = None
    operation.balance_mismatch = False
    session.add(operation)
    discard_batches(session, operation.user_id)
    add_event(session, operation.user_id, "운용종료", text)
    notify(session, operation.user_id, "운용을 종료했습니다", text)


def make_liquidation(
    session: Session,
    operation: Operation,
    balance: Balance,
    calendar: MarketCalendar,
    now: datetime,
) -> None:
    """지금 들고 있는 종목을 모두 파는 주문을 만든다."""
    market = Market.load(session)
    prices = {c: market.last_price(c) or 0.0 for c in balance.positions}
    session.add(
        OrderBatch(
            user_id=operation.user_id,
            mode=operation.mode,
            kind=BatchKind.LIQUIDATION,
            calculated_on=now.date(),
            order_on=order_day(calendar, now),
            orders={c: -p.quantity for c, p in balance.positions.items()},
            prices=prices,
            weights={},
            total_krw=balance.cash
            + sum(p.quantity * prices[c] for c, p in balance.positions.items()),
            krx_checked=True,
            created_at=now_utc(),
        )
    )
    session.flush()


def finish_liquidation(
    session: Session, operation: Operation, calendar: MarketCalendar, now: datetime
) -> None:
    """모두 팔렸다. 바꿀 전략이 있으면 이어서 시작하고, 없으면 종료한다.

    새 전략의 예비금은 매도 대금이 들어온 잔고로 정해야 해서, 시작은 service가 잔고를 보고 한다.
    """
    if operation.next_backtest_id is None:
        end(session, operation, "보유 종목을 모두 팔고 운용을 종료했습니다.")
    else:
        add_event(
            session,
            operation.user_id,
            "청산완료",
            "보유 종목을 모두 팔았습니다. 새 전략을 시작합니다.",
        )
