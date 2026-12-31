"""KIS 계좌, 운용, 긴급 중지 API. 자격 증명 원문은 어떤 응답에도 넣지 않는다."""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlmodel import col, select

from app.auth.router import DbSession, UserId
from app.core.clock import now_kst
from app.core.config import KisMode, get_settings
from app.core.messages import InputError
from app.market_data.calendar import MarketCalendar
from app.portfolio.rebalance import CASH
from app.trading import credentials, service
from app.trading.broker import Broker
from app.trading.components import HeldEtf, LookThrough, look_through
from app.trading.credentials import OpenBroker, open_broker
from app.trading.kis import KisCredential
from app.trading.models import (
    Notification,
    Operation,
    OperationEvent,
    OperationStatus,
    OrderBatch,
    TradeOrder,
)
from app.trading.planning import Market, read_slots, strategy_cash
from app.trading.records import active_batch
from app.trading.service import Mismatch, Preview

router = APIRouter(prefix="/trading", tags=["trading"])


def get_open_broker() -> OpenBroker:
    return open_broker


Brokers = Annotated[OpenBroker, Depends(get_open_broker)]


class AccountRequest(BaseModel):
    app_key: SecretStr = Field(min_length=10, max_length=200)
    app_secret: SecretStr = Field(min_length=10, max_length=400)
    account_no: SecretStr

    @field_validator("account_no")
    @classmethod
    def _digits(cls, value: SecretStr) -> SecretStr:
        digits = value.get_secret_value().replace("-", "").strip()
        if len(digits) != 10 or not digits.isascii() or not digits.isdigit():
            raise InputError(
                "계좌번호는 앞 8자리와 상품코드 2자리를 합쳐 숫자 10자리로 적어 주세요."
            )
        return SecretStr(digits)


class AccountView(BaseModel):
    mode: KisMode
    account_masked: str
    registered_at: datetime


class StartRequest(BaseModel):
    backtest_id: int
    macro_enabled: bool = True
    confirmed: bool = False


class ChangeRequest(StartRequest):
    password: SecretStr | None = None


class StopRequest(BaseModel):
    liquidate: bool = False
    confirmed: bool = False
    password: SecretStr | None = None


class ResumeRequest(BaseModel):
    accept_balance: bool = False


class ModeRequest(BaseModel):
    mode: KisMode
    confirmed: bool = False
    password: SecretStr | None = None


class SettingsRequest(BaseModel):
    max_sell_ratio: float | None = Field(default=None, gt=0, le=1)


class HoldingView(BaseModel):
    code: str
    name: str
    target: float
    quantity: int = 0
    value: float = 0.0
    weight: float = 0.0


class PlannedOrder(BaseModel):
    code: str
    name: str
    quantity: int  # 매수는 양수, 매도는 음수


class BatchView(BaseModel):
    kind: str
    status: str
    order_on: date
    orders: list[PlannedOrder]


class OrderView(BaseModel):
    code: str
    name: str
    side: str
    quantity: int
    price: int
    filled: int
    filled_amount: int
    status: str
    error: str | None


class BatchRecord(BaseModel):
    """지난 주문 묶음과 KIS에 보낸 주문."""

    id: int
    mode: KisMode
    kind: str
    status: str
    calculated_on: date
    order_on: date
    note: str | None
    orders: list[OrderView]


class EventView(BaseModel):
    at: datetime
    kind: str
    text: str


class OperationView(BaseModel):
    status: OperationStatus
    mode: KisMode
    portfolio_id: str | None
    revision: int | None
    backtest_id: int | None
    strategy_name: str | None
    macro_enabled: bool
    started_on: date | None
    halt_reason: str | None
    halt_detail: str | None
    balance_mismatch: bool
    max_sell_ratio: float | None
    regimes: dict[str, str]
    targets: list[HoldingView]  # 목표 비중. 현금도 한 줄이다
    batch: BatchView | None
    events: list[EventView]
    accounts: list[AccountView]
    real_enabled: bool


class BalanceView(BaseModel):
    total: float
    cash: float
    holdings: list[HoldingView]


class NoticeView(BaseModel):
    id: int
    created_at: datetime
    subject: str
    body: str


class StopResult(BaseModel):
    cancelled: bool  # 미체결 주문까지 모두 취소했는지


def _accounts(session: DbSession, user_id: int) -> list[AccountView]:
    found = [credentials.find_account(session, user_id, m) for m in KisMode]
    return [
        AccountView(
            mode=KisMode(a.mode),
            account_masked=a.account_masked,
            registered_at=a.registered_at,
        )
        for a in found
        if a
    ]


def _view(session: DbSession, user_id: int) -> OperationView:
    operation = session.get(Operation, user_id) or Operation(user_id=user_id)
    batch = active_batch(session, user_id)
    slots = read_slots(operation)
    market = Market.load(session) if slots or batch else None
    targets = [
        HoldingView(code=s.code, name=market.name(s.code), target=s.pct / 100)
        for s in slots
        if s.code and market
    ]
    if slots:
        rest = 1 - sum(t.target for t in targets)
        targets.append(HoldingView(code=CASH, name=CASH, target=round(max(rest, 0), 2)))
    events = session.exec(
        select(OperationEvent)
        .where(OperationEvent.user_id == user_id)
        .order_by(col(OperationEvent.id).desc())
        .limit(100)
    )
    return OperationView(
        status=OperationStatus(operation.status),
        mode=KisMode(operation.mode),
        portfolio_id=operation.portfolio_id,
        revision=operation.revision,
        backtest_id=operation.backtest_id,
        strategy_name=service.strategy_name(session, operation),
        macro_enabled=operation.macro_enabled,
        started_on=operation.started_on,
        halt_reason=operation.halt_reason,
        halt_detail=operation.halt_detail,
        balance_mismatch=operation.balance_mismatch,
        max_sell_ratio=operation.max_sell_ratio,
        regimes=operation.regimes,
        targets=targets,
        batch=BatchView(
            kind=batch.kind,
            status=batch.status,
            order_on=batch.order_on,
            orders=[
                PlannedOrder(code=c, name=market.name(c), quantity=q)
                for c, q in batch.orders.items()
                if q
            ],
        )
        if batch and market
        else None,
        events=[EventView(at=e.at, kind=e.kind, text=e.text) for e in events],
        accounts=_accounts(session, user_id),
        real_enabled=get_settings().real_trading_enabled,
    )


# --- 계좌 ------------------------------------------------------------------------


@router.put("/accounts/{mode}")
def register_account(
    mode: KisMode, body: AccountRequest, session: DbSession, user_id: UserId
) -> list[AccountView]:
    credentials.register(
        session,
        user_id,
        mode,
        KisCredential(body.app_key, body.app_secret, body.account_no),
    )
    return _accounts(session, user_id)


@router.delete("/accounts/{mode}")
def delete_account(
    mode: KisMode, session: DbSession, user_id: UserId, brokers: Brokers
) -> list[AccountView]:
    service.delete_credential(
        session,
        user_id,
        mode,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        settings=get_settings(),
        open_broker=brokers,
    )
    return _accounts(session, user_id)


# --- 운용 ------------------------------------------------------------------------


@router.get("/operation")
def get_operation(session: DbSession, user_id: UserId) -> OperationView:
    return _view(session, user_id)


@router.get("/balance")
def get_balance(session: DbSession, user_id: UserId, brokers: Brokers) -> BalanceView:
    """KIS 잔고. 모의는 전략이 쓰지 않는 예비금을 빼고 보여 준다."""
    return _balance(session, user_id, brokers)[0]


@router.get("/components")
def get_components(
    session: DbSession, user_id: UserId, brokers: Brokers
) -> LookThrough:
    """보유 ETF가 지금 담고 있는 종목. 저장하지 않고 볼 때마다 KIS에 묻는다."""
    view, broker = _balance(session, user_id, brokers)
    held = [HeldEtf(code=h.code, name=h.name, weight=h.weight) for h in view.holdings]
    return look_through(broker, held, view.cash / view.total if view.total else 0.0)


def _balance(
    session: DbSession, user_id: int, brokers: OpenBroker
) -> tuple[BalanceView, Broker]:
    operation = session.get(Operation, user_id) or Operation(user_id=user_id)
    broker = brokers(session, user_id, KisMode(operation.mode))
    balance = broker.balance()
    market = Market.load(session)
    cash = (
        float(balance.cash)
        if operation.status == OperationStatus.ENDED
        else strategy_cash(session, operation, balance)
    )
    targets = {s.code: s.pct / 100 for s in read_slots(operation) if s.code}
    values = {
        c: p.quantity * (market.last_price(c) or p.avg_price)
        for c, p in balance.positions.items()
    }
    total = sum(values.values()) + cash
    holdings = [
        HoldingView(
            code=c,
            name=market.name(c),
            target=targets.get(c, 0.0),
            quantity=p.quantity,
            value=values[c],
            weight=values[c] / total if total else 0.0,
        )
        for c, p in balance.positions.items()
    ]
    session.commit()
    return BalanceView(total=total, cash=cash, holdings=holdings), broker


@router.get("/operation/start-preview")
def preview_start(
    backtest_id: int, session: DbSession, user_id: UserId, brokers: Brokers
) -> Preview:
    return service.preview_start(session, user_id, backtest_id, brokers)


@router.post("/operation/start")
def start(
    body: StartRequest, session: DbSession, user_id: UserId, brokers: Brokers
) -> OperationView:
    service.start(
        session,
        user_id,
        body.backtest_id,
        macro_enabled=body.macro_enabled,
        confirmed=body.confirmed,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        settings=get_settings(),
        open_broker=brokers,
    )
    return _view(session, user_id)


@router.get("/operation/sell-preview")
def preview_sell(session: DbSession, user_id: UserId, brokers: Brokers) -> Preview:
    """청산이나 전략 변경을 하면 팔게 되는 내역."""
    return service.preview_liquidation(session, user_id, brokers)


@router.post("/operation/change")
def change(
    body: ChangeRequest, session: DbSession, user_id: UserId, brokers: Brokers
) -> OperationView:
    service.change(
        session,
        user_id,
        body.backtest_id,
        macro_enabled=body.macro_enabled,
        confirmed=body.confirmed,
        password=body.password,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        open_broker=brokers,
    )
    return _view(session, user_id)


@router.post("/operation/stop")
def stop(
    body: StopRequest, session: DbSession, user_id: UserId, brokers: Brokers
) -> OperationView:
    service.stop(
        session,
        user_id,
        liquidate=body.liquidate,
        confirmed=body.confirmed,
        password=body.password,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        open_broker=brokers,
    )
    return _view(session, user_id)


@router.post("/operation/cancel-liquidation")
def cancel_liquidation(session: DbSession, user_id: UserId) -> OperationView:
    service.cancel_liquidation(session, user_id, now_kst(), MarketCalendar.load())
    return _view(session, user_id)


@router.post("/operation/emergency-stop")
def emergency_stop(session: DbSession, user_id: UserId, brokers: Brokers) -> StopResult:
    done = service.emergency_stop(session, user_id, now_kst(), brokers)
    return StopResult(cancelled=done)


@router.get("/operation/mismatch")
def get_mismatch(
    session: DbSession, user_id: UserId, brokers: Brokers
) -> Mismatch | None:
    return service.find_mismatch(session, user_id, brokers)


@router.post("/operation/resume")
def resume(
    body: ResumeRequest, session: DbSession, user_id: UserId, brokers: Brokers
) -> OperationView:
    service.resume(
        session,
        user_id,
        accept_balance=body.accept_balance,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        settings=get_settings(),
        open_broker=brokers,
    )
    return _view(session, user_id)


@router.post("/operation/mode")
def switch_mode(
    body: ModeRequest, session: DbSession, user_id: UserId, brokers: Brokers
) -> OperationView:
    service.switch_mode(
        session,
        user_id,
        body.mode,
        confirmed=body.confirmed,
        password=body.password,
        now=now_kst(),
        calendar=MarketCalendar.load(),
        settings=get_settings(),
        open_broker=brokers,
    )
    return _view(session, user_id)


@router.put("/operation/settings")
def update_settings(
    body: SettingsRequest, session: DbSession, user_id: UserId
) -> OperationView:
    service.set_sell_limit(session, user_id, body.max_sell_ratio)
    return _view(session, user_id)


@router.get("/orders")
def list_orders(session: DbSession, user_id: UserId) -> list[BatchRecord]:
    batches = session.exec(
        select(OrderBatch)
        .where(OrderBatch.user_id == user_id)
        .order_by(col(OrderBatch.id).desc())
        .limit(100)
    ).all()
    if not batches:
        return []
    orders: dict[int, list[TradeOrder]] = {b.id: [] for b in batches if b.id}
    for order in session.exec(
        select(TradeOrder)
        .where(col(TradeOrder.batch_id).in_(orders))
        .order_by(col(TradeOrder.id))
    ):
        orders[order.batch_id].append(order)
    market = Market.load(session)
    return [
        BatchRecord(
            id=b.id or 0,
            mode=KisMode(b.mode),
            kind=b.kind,
            status=b.status,
            calculated_on=b.calculated_on,
            order_on=b.order_on,
            note=b.note,
            orders=[
                OrderView(
                    code=o.code,
                    name=market.name(o.code),
                    side=o.side,
                    quantity=o.quantity,
                    price=o.price,
                    filled=o.filled,
                    filled_amount=o.filled_amount,
                    status=o.status,
                    error=o.error,
                )
                for o in orders[b.id or 0]
            ],
        )
        for b in batches
    ]


@router.get("/notices")
def list_notices(session: DbSession, user_id: UserId) -> list[NoticeView]:
    rows = session.exec(
        select(Notification)
        .where(Notification.user_id == user_id)
        .order_by(col(Notification.id).desc())
        .limit(50)
    )
    return [
        NoticeView(
            id=n.id or 0, created_at=n.created_at, subject=n.subject, body=n.body
        )
        for n in rows
    ]
