"""사용자가 하는 일: 운용 시작·변경·종료, 모드 전환, 긴급 중지, 재개. 설계는 docs/trading.md.

조건은 모두 여기서 검사한다. 화면의 검사만으로 허용하지 않는다.
"""

import logging
from datetime import datetime

from pydantic import BaseModel, SecretStr
from sqlmodel import Session, col, select

from app.auth.models import User
from app.auth.service import verify_password
from app.backtest.jobs import get_job
from app.backtest.models import BacktestJob
from app.core.config import KisMode, Settings
from app.core.crypto import CryptoError
from app.market_data.calendar import MarketCalendar
from app.portfolio.costs import CostModel
from app.strategy.schema import Strategy
from app.strategy.service import get_version
from app.trading import credentials
from app.trading.broker import Balance, BrokerError
from app.trading.credentials import CredentialError, OpenBroker
from app.trading.execution import cancel_user_orders, describe_difference
from app.trading.lifecycle import (
    MODE_NAMES,
    begin,
    end,
    first_open,
    make_liquidation,
)
from app.trading.models import (
    BatchStatus,
    HaltReason,
    Operation,
    OperationStatus,
    OrderBatch,
)
from app.trading.planning import Market, is_risk_averse, order_day
from app.trading.records import (
    account_record,
    active_batch,
    add_event,
    discard_batches,
    halt,
    lock_operation,
)

logger = logging.getLogger(__name__)

RISK_WARNING = (
    "지금은 위험회피 국면입니다. 시장이 불안할 때 계획에 없던 매도를 하면 손실이 굳어질 수 "
    "있습니다. 정말 진행할지 한 번 더 생각해 주세요."
)


class OperationError(Exception):
    """할 수 없는 요청이다. 메시지를 사용자에게 보여 준다."""


class ConfirmationError(OperationError):
    """사용자의 확인이 필요하다."""


class SellEstimate(BaseModel):
    code: str
    name: str
    quantity: int
    amount: float
    tax: float


class Preview(BaseModel):
    """실행하기 전에 확인받을 내용."""

    cautions: list[str] = []
    sells: list[SellEstimate] = []
    needs_password: bool = False


def _estimate_sells(market: Market, balance: Balance) -> list[SellEstimate]:
    costs: CostModel = market.costs
    found: list[SellEstimate] = []
    for code, position in sorted(balance.positions.items()):
        price = market.last_price(code) or position.avg_price
        sold = costs.sell(code, price, position.quantity, position.avg_price)
        found.append(
            SellEstimate(
                code=code,
                name=market.name(code),
                quantity=position.quantity,
                amount=sold.amount,
                tax=sold.tax,
            )
        )
    return found


def _approved(session: Session, user_id: int, backtest_id: int) -> BacktestJob:
    job = get_job(session, user_id, backtest_id)
    if job.approved_at is None:
        raise OperationError("승인한 백테스트의 전략만 운용할 수 있습니다.")
    return job


def _cash_only(balance: Balance, mode: KisMode) -> None:
    if balance.positions:
        codes = ", ".join(sorted(balance.positions))
        raise OperationError(
            f"{MODE_NAMES[mode]} 계좌에 종목이 있어 시작할 수 없습니다({codes}). "
            "현금만 있어야 합니다. 종목을 모두 판 뒤 다시 시도해 주세요."
        )


def _start_cautions(strategy: Strategy, mode: KisMode, cash: int) -> list[str]:
    capital = strategy.amounts.capital_krw
    if mode is KisMode.REAL and cash != capital:
        return [
            (
                f"계좌 현금 {cash:,}원 전체로 운용합니다. 전략의 초기 투자금 {capital:,}원과 "
                f"{abs(cash - capital):,}원 차이가 나서, 승인한 백테스트와 결과가 다를 수 "
                "있습니다."
            )
        ]
    if mode is KisMode.MOCK and cash < capital:
        return [
            (
                f"모의 계좌의 현금({cash:,}원)이 초기 투자금({capital:,}원)보다 적어 있는 "
                "돈으로 시작합니다."
            )
        ]
    return []


def _confirm(preview: Preview, confirmed: bool) -> None:
    if preview.cautions and not confirmed:
        raise ConfirmationError(" ".join(preview.cautions))


def _check_password(session: Session, user_id: int, password: SecretStr | None) -> None:
    user = session.get(User, user_id)
    if (
        user is None
        or password is None
        or not verify_password(password.get_secret_value(), user.password_hash)
    ):
        raise OperationError("비밀번호가 맞지 않습니다.")


# --- 시작 -----------------------------------------------------------------------


def preview_start(
    session: Session, user_id: int, backtest_id: int, open_broker: OpenBroker
) -> Preview:
    operation = lock_operation(session, user_id)
    job = _approved(session, user_id, backtest_id)
    mode = KisMode(operation.mode)
    balance = open_broker(session, user_id, mode).balance()
    _cash_only(balance, mode)
    return Preview(
        cautions=_start_cautions(_strategy(session, user_id, job), mode, balance.cash)
    )


def _strategy(session: Session, user_id: int, job: BacktestJob) -> Strategy:
    row = get_version(session, user_id, job.portfolio_id, job.revision)
    return Strategy.model_validate(row.data)


def start(
    session: Session,
    user_id: int,
    backtest_id: int,
    *,
    macro_enabled: bool,
    confirmed: bool,
    now: datetime,
    calendar: MarketCalendar,
    settings: Settings,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    if operation.status != OperationStatus.ENDED:
        raise OperationError("이미 운용 중인 전략이 있습니다.")
    job = _approved(session, user_id, backtest_id)
    mode = KisMode(operation.mode)
    if mode is KisMode.REAL and not settings.real_trading_enabled:
        raise OperationError("서버의 실전 스위치가 꺼져 있습니다.")
    balance = open_broker(session, user_id, mode).balance()
    _cash_only(balance, mode)
    cautions = _start_cautions(_strategy(session, user_id, job), mode, balance.cash)
    _confirm(Preview(cautions=cautions), confirmed)
    begin(
        session,
        operation,
        job,
        macro_enabled,
        balance.cash,
        calendar,
        now,
        "운용시작",
    )
    session.commit()


def start_waiting_changes(
    session: Session,
    now: datetime,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> list[str]:
    """청산이 끝난 사용자의 새 전략을 시작한다. 예약 작업 워커가 부른다."""
    user_ids = session.exec(
        select(Operation.user_id).where(
            Operation.status == OperationStatus.LIQUIDATING,
            col(Operation.next_backtest_id).is_not(None),
            col(Operation.halt_reason).is_(None),
        )
    ).all()
    problems: list[str] = []
    for user_id in user_ids:
        try:
            operation = lock_operation(session, user_id)
            if active_batch(session, user_id) or operation.next_backtest_id is None:
                session.rollback()
                continue
            mode = KisMode(operation.mode)
            balance = open_broker(session, user_id, mode).balance()
            if balance.positions:
                session.rollback()
                continue
            job = _approved(session, user_id, operation.next_backtest_id)
            macro = operation.next_macro_enabled
            begin(
                session,
                operation,
                job,
                macro,
                balance.cash,
                calendar,
                now,
                "운용전략변경",
            )
            session.commit()
        except (BrokerError, CredentialError, CryptoError, OperationError) as e:
            session.rollback()
            problems.append(f"사용자 {user_id} 전략 변경: {e}")
    return problems


# --- 변경·종료·청산 ----------------------------------------------------------------


def preview_liquidation(
    session: Session, user_id: int, open_broker: OpenBroker
) -> Preview:
    operation = lock_operation(session, user_id)
    mode = KisMode(operation.mode)
    balance = open_broker(session, user_id, mode).balance()
    return Preview(
        cautions=[RISK_WARNING] if is_risk_averse(operation) else [],
        sells=_estimate_sells(Market.load(session), balance),
        needs_password=mode is KisMode.REAL,
    )


def _check_idle(session: Session, user_id: int) -> None:
    """주문이 나가 있는 동안에는 바꾸지 않는다."""
    batch = active_batch(session, user_id)
    if batch and batch.status != BatchStatus.WAITING:
        raise OperationError(
            "지금 주문이 진행 중입니다. 주문이 끝난 뒤(15:15 이후) 하거나, 급하면 긴급 중지를 "
            "눌러 주세요."
        )


def stop(
    session: Session,
    user_id: int,
    *,
    liquidate: bool,
    confirmed: bool,
    password: SecretStr | None,
    now: datetime,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    if operation.status == OperationStatus.ENDED:
        raise OperationError("운용 중인 전략이 없습니다.")
    _check_idle(session, user_id)
    if is_risk_averse(operation):
        _confirm(Preview(cautions=[RISK_WARNING]), confirmed)
    if liquidate:
        _liquidate(session, operation, None, True, password, now, calendar, open_broker)
    else:
        end(
            session,
            operation,
            "운용을 종료했습니다. 보유 종목과 현금은 계좌에 그대로 있습니다.",
        )
    session.commit()


def change(
    session: Session,
    user_id: int,
    backtest_id: int,
    *,
    macro_enabled: bool,
    confirmed: bool,
    password: SecretStr | None,
    now: datetime,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> None:
    """지금 전략을 청산한 뒤 새 전략을 시작한다."""
    operation = lock_operation(session, user_id)
    if operation.status not in (OperationStatus.RUNNING, OperationStatus.STARTING):
        raise OperationError("운용 중일 때만 전략을 바꿀 수 있습니다.")
    _approved(session, user_id, backtest_id)
    _check_idle(session, user_id)
    if is_risk_averse(operation):
        _confirm(Preview(cautions=[RISK_WARNING]), confirmed)
    _liquidate(
        session,
        operation,
        backtest_id,
        macro_enabled,
        password,
        now,
        calendar,
        open_broker,
    )
    session.commit()


def _liquidate(
    session: Session,
    operation: Operation,
    next_backtest_id: int | None,
    next_macro_enabled: bool,
    password: SecretStr | None,
    now: datetime,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> None:
    if operation.halt_reason is not None:
        raise OperationError("자동 주문이 정지되어 있습니다. 먼저 재개해 주세요.")
    if operation.status == OperationStatus.LIQUIDATING:
        raise OperationError("이미 청산하고 있습니다.")
    mode = KisMode(operation.mode)
    if mode is KisMode.REAL:
        _check_password(session, operation.user_id, password)
    balance = open_broker(session, operation.user_id, mode).balance()
    operation.next_backtest_id = next_backtest_id
    operation.next_macro_enabled = next_macro_enabled
    if not balance.positions:
        if next_backtest_id is None:
            end(session, operation, "보유 종목이 없어 바로 운용을 종료했습니다.")
        else:
            job = _approved(session, operation.user_id, next_backtest_id)
            begin(
                session,
                operation,
                job,
                next_macro_enabled,
                balance.cash,
                calendar,
                now,
                "운용전략변경",
            )
        return
    # 미뤄 둔 주문은 청산을 취소하면 되살린다
    discard_batches(session, operation.user_id, BatchStatus.HELD)
    operation.status = OperationStatus.LIQUIDATING
    session.add(operation)
    make_liquidation(session, operation, balance, calendar, now)
    add_event(
        session,
        operation.user_id,
        "청산요청",
        f"{order_day(calendar, now):%m.%d} 14:30부터 보유 종목을 모두 팝니다. "
        "그 전까지 취소할 수 있습니다.",
    )


def cancel_liquidation(
    session: Session, user_id: int, now: datetime, calendar: MarketCalendar
) -> None:
    operation = lock_operation(session, user_id)
    batch = active_batch(session, user_id)
    sold = batch and (
        batch.status != BatchStatus.WAITING or batch.note is not None  # 넘어온 매도
    )
    if operation.status != OperationStatus.LIQUIDATING or batch is None or sold:
        raise OperationError("청산 매도를 시작한 뒤에는 취소할 수 없습니다.")
    batch.status = BatchStatus.DISCARDED
    session.add(batch)
    operation.status = OperationStatus.RUNNING
    operation.next_backtest_id = None
    session.add(operation)
    held = session.exec(
        select(OrderBatch)
        .where(OrderBatch.user_id == user_id, OrderBatch.status == BatchStatus.HELD)
        .order_by(col(OrderBatch.id).desc())
    ).first()
    if held:
        held.status = BatchStatus.WAITING
        held.order_on = max(held.order_on, order_day(calendar, now))
        session.add(held)
    add_event(session, user_id, "청산취소", "청산을 취소하고 운용을 이어 갑니다.")
    session.commit()


# --- 긴급 중지·재개 -----------------------------------------------------------------


def emergency_stop(
    session: Session, user_id: int, now: datetime, open_broker: OpenBroker
) -> bool:
    """자동 주문을 즉시 멈추고 미체결 주문을 취소한다. 취소까지 확인했으면 True."""
    operation = lock_operation(session, user_id)
    if operation.status == OperationStatus.ENDED:
        raise OperationError("운용 중인 전략이 없습니다.")
    halt(session, operation, HaltReason.EMERGENCY, "사용자가 긴급 중지를 눌렀습니다.")
    session.commit()  # 취소가 실패해도 정지는 남는다
    try:
        return cancel_user_orders(session, user_id, now, open_broker)
    except (BrokerError, CredentialError, CryptoError) as e:
        session.rollback()
        logger.warning("긴급 중지 뒤 주문 취소를 워커가 이어서 한다: %s", e)
        return False


class Mismatch(BaseModel):
    text: str
    sells: list[str]  # 받아들이면 팔게 되는 종목


def find_mismatch(
    session: Session, user_id: int, open_broker: OpenBroker
) -> Mismatch | None:
    """재개하기 전에 보여 줄 계좌와 기록의 차이."""
    operation = lock_operation(session, user_id)
    mode = KisMode(operation.mode)
    balance = open_broker(session, user_id, mode).balance()
    record = account_record(session, user_id, mode)
    actual = {c: p.quantity for c, p in balance.positions.items()}
    if actual == record.holdings:
        return None
    targets = {s["code"] for s in operation.slots}
    liquidating = operation.status == OperationStatus.LIQUIDATING
    market = Market.load(session)
    return Mismatch(
        text=describe_difference(record.holdings, actual),
        sells=[
            f"{market.name(c)} {q}주"
            for c, q in actual.items()
            if liquidating or c not in targets
        ],
    )


def resume(
    session: Session,
    user_id: int,
    *,
    accept_balance: bool,
    now: datetime,
    calendar: MarketCalendar,
    settings: Settings,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    if operation.halt_reason is None:
        raise OperationError("정지되어 있지 않습니다.")
    mode = KisMode(operation.mode)
    if mode is KisMode.REAL and not settings.real_trading_enabled:
        raise OperationError("서버의 실전 스위치가 꺼져 있어 재개할 수 없습니다.")
    batch = active_batch(session, user_id)
    if batch and batch.status != BatchStatus.WAITING:
        raise OperationError(
            "정지 전에 낸 주문을 취소하고 있습니다. 잠시 뒤 다시 시도해 주세요."
        )
    balance = open_broker(session, user_id, mode).balance()
    record = account_record(session, user_id, mode)
    actual = {c: p.quantity for c, p in balance.positions.items()}
    if actual != record.holdings:
        if operation.status == OperationStatus.STARTING:
            _cash_only(balance, mode)
        if not accept_balance:
            raise ConfirmationError(
                "계좌의 보유 종목이 시스템의 기록과 다릅니다: "
                + describe_difference(record.holdings, actual)
            )
        record.holdings = actual
        session.add(record)
    operation.halt_reason = operation.halt_detail = operation.halted_at = None
    operation.balance_mismatch = False
    discard_batches(session, user_id)
    today = first_open(calendar, now.date())
    if operation.status == OperationStatus.LIQUIDATING:
        # 전체 리밸런싱하면 팔던 종목을 다시 산다. 청산 매도를 이어서 낸다
        if balance.positions:
            make_liquidation(session, operation, balance, calendar, now)
        elif operation.next_backtest_id is None:
            end(session, operation, "보유 종목이 없어 운용을 종료했습니다.")
    elif operation.status == OperationStatus.STARTING:
        operation.started_on = today
    else:
        operation.full_due = today
    session.add(operation)
    add_event(session, user_id, "재개", "자동 주문을 재개했습니다.")
    session.commit()


# --- 모드 전환 --------------------------------------------------------------------


def switch_mode(
    session: Session,
    user_id: int,
    to: KisMode,
    *,
    confirmed: bool,
    password: SecretStr | None,
    now: datetime,
    calendar: MarketCalendar,
    settings: Settings,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    if operation.mode == to:
        raise OperationError(f"이미 {MODE_NAMES[to]} 모드입니다.")
    if operation.status == OperationStatus.LIQUIDATING:
        raise OperationError("청산이 끝난 뒤에 모드를 바꿀 수 있습니다.")
    if to is KisMode.REAL:
        if not settings.real_trading_enabled:
            raise OperationError("서버의 실전 스위치가 꺼져 있습니다.")
        if credentials.find_account(session, user_id, to) is None:
            raise OperationError("실전투자 계좌를 먼저 등록해 주세요.")
        _check_password(session, user_id, password)
        if not confirmed:
            raise ConfirmationError(
                "실제 돈으로 사람의 승인 없이 자동 주문이 나갑니다. 확인해 주세요."
            )
        _check_idle(session, user_id)
    balance = open_broker(session, user_id, to).balance()
    _cash_only(balance, to)
    if to is KisMode.MOCK:
        batch = active_batch(session, user_id)
        if batch and batch.status != BatchStatus.WAITING:
            # 실전 주문을 먼저 멈추고 취소한다. 다 취소되기 전에는 바꾸지 않는다
            emergency_stop(session, user_id, now, open_broker)
            operation = lock_operation(session, user_id)
            left = active_batch(session, user_id)
            if left and left.status != BatchStatus.WAITING:
                raise OperationError(
                    "실전 주문을 취소하고 있습니다. 잠시 뒤 다시 시도해 주세요."
                )
    before = KisMode(operation.mode)
    operation.mode = to
    session.add(operation)
    add_event(
        session,
        user_id,
        "모드전환",
        f"{MODE_NAMES[before]}에서 {MODE_NAMES[to]}(으)로 바꿨습니다. "
        "이전 계좌의 종목은 그대로 있습니다.",
        before=before.value,
        after=to.value,
    )
    if operation.status != OperationStatus.ENDED:
        assert operation.backtest_id is not None
        job = _approved(session, user_id, operation.backtest_id)
        macro = operation.macro_enabled
        begin(
            session,
            operation,
            job,
            macro,
            balance.cash,
            calendar,
            now,
            "운용시작",
        )
    session.commit()


def delete_credential(
    session: Session,
    user_id: int,
    mode: KisMode,
    *,
    now: datetime,
    calendar: MarketCalendar,
    settings: Settings,
    open_broker: OpenBroker,
) -> None:
    """쓰고 있는 실전 계좌를 지우면 모의로 바꾼다. 쓰고 있는 모의 계좌는 운용을 끝내야 지운다."""
    operation = lock_operation(session, user_id)
    using = operation.mode == mode and operation.status != OperationStatus.ENDED
    if using and mode is KisMode.MOCK:
        raise OperationError("이 계좌로 운용하고 있습니다. 운용을 먼저 종료해 주세요.")
    if using:
        switch_mode(
            session,
            user_id,
            KisMode.MOCK,
            confirmed=True,
            password=None,
            now=now,
            calendar=calendar,
            settings=settings,
            open_broker=open_broker,
        )
    elif operation.mode == mode:
        operation.mode = KisMode.MOCK
        session.add(operation)
    credentials.delete(session, user_id, mode)


def set_sell_limit(session: Session, user_id: int, ratio: float | None) -> None:
    """한 회차 매도 상한(평가액 대비). 기본은 꺼져 있다."""
    operation = lock_operation(session, user_id)
    operation.max_sell_ratio = ratio
    session.add(operation)
    session.commit()


def strategy_name(session: Session, operation: Operation) -> str | None:
    if operation.portfolio_id is None or operation.revision is None:
        return None
    row = get_version(
        session, operation.user_id, operation.portfolio_id, operation.revision
    )
    return Strategy.model_validate(row.data).name
