"""운용 상태를 읽고 쓰는 공통 함수: 잠금, 이력, 알림, 정지."""

from datetime import date
from typing import Any

from sqlmodel import Session, col, select

from app.core.clock import now_utc
from app.core.config import KisMode
from app.trading.models import (
    AccountRecord,
    BatchStatus,
    HaltReason,
    Notification,
    Operation,
    OperationEvent,
    OrderBatch,
)

ACTIVE = (BatchStatus.WAITING, BatchStatus.SELLING, BatchStatus.BUYING)


def lock_operation(session: Session, user_id: int) -> Operation:
    """그 사용자의 운용 상태를 잠그고 최신 값을 읽는다. 커밋하면 풀린다.

    API 서버의 긴급 중지와 워커의 주문이 같은 행을 잠가, 정지한 뒤에 주문이 나가지 않는다.
    """
    query = (
        select(Operation)
        .where(Operation.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    found = session.exec(query).one_or_none()
    if found is None:
        found = Operation(user_id=user_id)
        session.add(found)
        session.flush()
    return found


def account_record(session: Session, user_id: int, mode: KisMode) -> AccountRecord:
    found = session.get(AccountRecord, (user_id, mode))
    if found is None:
        found = AccountRecord(user_id=user_id, mode=mode, holdings={})
        session.add(found)
        session.flush()
    return found


def active_batch(session: Session, user_id: int) -> OrderBatch | None:
    return session.exec(
        select(OrderBatch)
        .where(OrderBatch.user_id == user_id, col(OrderBatch.status).in_(ACTIVE))
        .order_by(col(OrderBatch.id).desc())
        .limit(1)
    ).one_or_none()


def discard_batches(
    session: Session, user_id: int, to: BatchStatus = BatchStatus.DISCARDED
) -> None:
    """아직 주문을 시작하지 않은 묶음을 버린다. 주문 중인 묶음은 execution이 마무리한다."""
    for batch in session.exec(
        select(OrderBatch).where(
            OrderBatch.user_id == user_id, OrderBatch.status == BatchStatus.WAITING
        )
    ):
        batch.status = to
        session.add(batch)


def add_event(
    session: Session, user_id: int, kind: str, text: str, **data: Any
) -> None:
    session.add(
        OperationEvent(user_id=user_id, at=now_utc(), kind=kind, text=text, data=data)
    )


def notify(session: Session, user_id: int, subject: str, body: str) -> None:
    """이메일로 보낼 알림을 쌓는다. 실제 발송은 예약 작업 워커가 한다(notices.py)."""
    session.add(
        Notification(user_id=user_id, created_at=now_utc(), subject=subject, body=body)
    )


def halt(
    session: Session,
    operation: Operation,
    reason: HaltReason,
    detail: str,
    *,
    mismatch: bool = False,
) -> None:
    """자동 주문을 정지한다. 이미 정지했으면 처음 사유를 남긴다."""
    if operation.halt_reason is not None:
        return
    operation.halt_reason = reason
    operation.halt_detail = detail
    operation.halted_at = now_utc()
    operation.balance_mismatch = mismatch
    session.add(operation)
    discard_batches(session, operation.user_id)
    add_event(session, operation.user_id, reason.value, detail)
    notify(
        session,
        operation.user_id,
        f"자동 주문이 정지되었습니다({reason.value})",
        f"{detail}\n확인한 뒤 운용 화면에서 재개해야 다시 자동으로 주문합니다.",
    )


def day_text(day: date) -> str:
    return f"{day.year}년 {day.month}월 {day.day}일"
