"""운용 상태, 계좌 기록, 주문. 설계는 docs/trading.md, 필드의 뜻은 docs/json-files.md."""

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKeyConstraint, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

import app.backtest.models  # noqa: F401  외래키 대상(사용자·전략 버전 포함)
from app.core.config import KisMode


class KisAccount(SQLModel, table=True):
    """사용자·모드마다 하나인 계좌: 암호화한 자격 증명과 접근 토큰."""

    __tablename__ = "kis_account"  # pyright: ignore[reportAssignmentType]

    user_id: int = Field(foreign_key="app_user.id", primary_key=True)
    mode: KisMode = Field(sa_type=String, primary_key=True)
    credential: str  # 봉투 암호화한 앱키·시크릿·계좌번호
    account_masked: str  # 화면에 보여 줄 값(****1234)
    registered_at: datetime = Field(sa_type=DateTime(timezone=True))
    token: str | None = None  # 봉투 암호화한 접근 토큰
    token_expires_at: datetime | None = Field(
        default=None, sa_type=DateTime(timezone=True)
    )
    token_requested_at: datetime | None = Field(
        default=None, sa_type=DateTime(timezone=True)
    )


class AccountRecord(SQLModel, table=True):
    """계좌의 내부 기록. 자격 증명을 지워도 남는다."""

    __tablename__ = "account_record"  # pyright: ignore[reportAssignmentType]

    user_id: int = Field(foreign_key="app_user.id", primary_key=True)
    mode: KisMode = Field(sa_type=String, primary_key=True)
    reserve_krw: int = Field(default=0, sa_type=BigInteger)  # 예비금. 모의만 쓴다
    # 내부 보유 기록 {종목코드: 수량}. 이상 감지에서 KIS 잔고와 비교한다
    holdings: dict[str, int] = Field(default_factory=dict, sa_type=JSONB)


class OperationStatus(StrEnum):
    STARTING = "시작대기"  # 다음 영업일 아침에 첫 목표 비중을 정한다
    RUNNING = "운용중"
    LIQUIDATING = "청산중"
    ENDED = "종료"  # 운용 중인 전략 없음


class HaltReason(StrEnum):
    ANOMALY = "이상감지"
    EMERGENCY = "긴급중지"
    SERVER = "서버스위치"


class Operation(SQLModel, table=True):
    """사용자당 하나인 운용 상태."""

    __tablename__ = "operation"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "revision"],
            ["strategy_version.portfolio_id", "strategy_version.revision"],
        ),
    )

    user_id: int = Field(foreign_key="app_user.id", primary_key=True)
    mode: KisMode = Field(default=KisMode.MOCK, sa_type=String)
    status: OperationStatus = Field(default=OperationStatus.ENDED, sa_type=String)
    portfolio_id: str | None = None
    revision: int | None = None
    backtest_id: int | None = Field(default=None, foreign_key="backtest_job.id")
    macro_enabled: bool = True
    started_on: date | None = None  # 운용을 시작한 계산일
    # 청산이 끝나면 시작할 백테스트(운용 전략 변경). 없으면 청산 뒤 종료한다
    next_backtest_id: int | None = Field(default=None, foreign_key="backtest_job.id")
    next_macro_enabled: bool = True

    halt_reason: HaltReason | None = Field(default=None, sa_type=String)
    halt_detail: str | None = None
    halted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # 계좌 검사로 정지했는지. 재개할 때 KIS 잔고를 받아들일지 확인받는다
    balance_mismatch: bool = False

    slots: list[dict[str, Any]] = Field(default_factory=list, sa_type=JSONB)
    regimes: dict[str, str] = Field(default_factory=dict, sa_type=JSONB)
    regime_since: date | None = None
    # 이 날 16:00에 조건과 관계없이 전체 리밸런싱한다(재개한 날)
    full_due: date | None = None
    last_calculated: date | None = None  # 마지막으로 계산을 확인한 날
    last_deposit: date | None = None  # 마지막 가상 입금(모의 적립일)
    max_sell_ratio: float | None = None  # 한 회차 매도 상한(평가액 대비). 없으면 끔


class BatchKind(StrEnum):
    FULL = "전체"
    BAND = "밴드"
    CONTRIBUTION = "적립금매수"
    LIQUIDATION = "청산"


class BatchStatus(StrEnum):
    WAITING = "대기"
    SELLING = "매도"
    BUYING = "매수"
    DONE = "완료"
    DISCARDED = "버림"  # 새 계산이나 정지로 쓰지 않게 됐다
    HELD = "보류"  # 청산을 골라 미룬 주문. 청산을 취소하면 되살린다


class OrderBatch(SQLModel, table=True):
    """한 번의 계산으로 나온 주문 묶음."""

    __tablename__ = "order_batch"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    mode: KisMode = Field(sa_type=String)
    kind: BatchKind = Field(sa_type=String)
    status: BatchStatus = Field(default=BatchStatus.WAITING, sa_type=String, index=True)
    calculated_on: date  # 계산일
    order_on: date  # 주문일
    orders: dict[str, int] = Field(sa_type=JSONB)  # 매수는 양수, 매도는 음수
    prices: dict[str, float] = Field(sa_type=JSONB)  # 계산에 쓴 종가
    weights: dict[str, float] = Field(sa_type=JSONB)  # 그때의 목표 비중
    total_krw: float  # 계산할 때의 평가액
    contribution: float = 0.0
    # 계산에 쓴 종가가 KRX 값인지. 아니면 다음 날 아침에 KRX와 대조한다
    krx_checked: bool = False
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    note: str | None = None  # 다음 영업일로 넘긴 이유 등


class OrderStatus(StrEnum):
    PLANNED = "보낼예정"
    SENT = "접수"
    CLOSED = "끝남"  # 모두 체결됐거나 취소를 확인했다
    REJECTED = "거부"


class TradeOrder(SQLModel, table=True):
    """KIS에 보낸 주문 하나. 정정하면 주문번호만 늘어난다."""

    __tablename__ = "trade_order"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    batch_id: int = Field(foreign_key="order_batch.id", index=True)
    code: str = Field(max_length=6)
    side: str
    quantity: int
    price: int
    status: OrderStatus = Field(default=OrderStatus.PLANNED, sa_type=String)
    order_nos: list[str] = Field(default_factory=list, sa_type=JSONB)
    branch_no: str = ""
    filled: int = 0
    filled_amount: int = Field(default=0, sa_type=BigInteger)
    error: str | None = None
    created_at: datetime = Field(sa_type=DateTime(timezone=True))


class OperationEvent(SQLModel, table=True):
    """운용 이력(시작·변경·종료·전환·정지·국면 전환)."""

    __tablename__ = "operation_event"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    at: datetime = Field(sa_type=DateTime(timezone=True))
    kind: str
    text: str
    data: dict[str, Any] = Field(default_factory=dict, sa_type=JSONB)


class Notification(SQLModel, table=True):
    """보낼 이메일. 예약 작업 워커가 보내고, 화면에서도 볼 수 있다."""

    __tablename__ = "notification"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
    subject: str
    body: str
    sent_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    attempts: int = 0
