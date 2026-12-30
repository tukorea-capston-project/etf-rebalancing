"""예약 작업의 실행 기록. 다시 떴을 때 오늘 무엇을 끝냈는지 안다."""

from datetime import date, datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class JobRun(SQLModel, table=True):
    __tablename__ = "job_run"  # pyright: ignore[reportAssignmentType]

    job: str = Field(primary_key=True)
    day: date = Field(primary_key=True)  # KST 날짜
    attempts: int = 0
    last_run_at: datetime = Field(sa_type=DateTime(timezone=True))
    finished_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    message: str | None = None  # 마지막 실행의 경고나 오류
