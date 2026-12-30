"""백테스트 작업과 결과. API 서버가 넣고 백테스트 워커가 실행한다(docs/architecture.md)."""

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKeyConstraint, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

import app.auth.models  # noqa: F401  외래키 대상. 워커 프로세스에서도 테이블을 찾아야 한다


class JobStatus(StrEnum):
    WAITING = "대기"
    RUNNING = "실행 중"
    DONE = "완료"
    FAILED = "실패"


class BacktestJob(SQLModel, table=True):
    __tablename__ = "backtest_job"  # pyright: ignore[reportAssignmentType]
    __table_args__ = (
        ForeignKeyConstraint(
            ["portfolio_id", "revision"],
            ["strategy_version.portfolio_id", "strategy_version.revision"],
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    portfolio_id: str = Field(index=True)
    revision: int
    start: date | None = None  # 없으면 데이터가 있는 가장 긴 기간
    end: date | None = None
    status: JobStatus = Field(default=JobStatus.WAITING, sa_type=String, index=True)
    error: str | None = None  # 사용자에게 보여 줄 실패 이유
    result: dict[str, Any] | None = Field(default=None, sa_type=JSONB)
    requested_at: datetime = Field(sa_type=DateTime(timezone=True))
    finished_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # 승인은 여기에만 남긴다(docs/strategy-schema.md)
    approved_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
