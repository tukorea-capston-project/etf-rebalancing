"""국면 판단 기록(market.json). 영업일마다 한 행이고, 이미 한 판단은 다시 하지 않는다."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class MarketState(SQLModel, table=True):
    __tablename__ = "market_state"  # pyright: ignore[reportAssignmentType]

    as_of: date = Field(primary_key=True)  # 기준일
    judged_at: datetime = Field(sa_type=DateTime(timezone=True))
    data: dict[str, Any] = Field(sa_type=JSONB)  # app/macro/judge.py의 Judgement
    replayed: bool = False  # 운용을 시작하기 전의 날짜를 과거 데이터로 판단한 것
    skipped: str | None = None  # 판단을 건너뛰고 앞의 국면을 유지한 이유
