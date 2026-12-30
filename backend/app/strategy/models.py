"""초안, 전략 버전, LLM 호출 기록. JSON 필드의 뜻은 docs/json-files.md."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

import app.auth.models  # noqa: F401  외래키 대상. 워커 프로세스에서도 테이블을 찾아야 한다


class StrategyDraft(SQLModel, table=True):
    """대화로 만드는 중인 전략(draft.json)."""

    __tablename__ = "strategy_draft"  # pyright: ignore[reportAssignmentType]

    id: str = Field(primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    # 확정한 전략을 고치는 초안이면 원래 전략. 확인하면 그 전략의 새 버전이 된다
    base_portfolio_id: str | None = None
    base_revision: int | None = None
    data: dict[str, Any] = Field(sa_type=JSONB)
    updated_at: datetime = Field(sa_type=DateTime(timezone=True))


class StrategyVersion(SQLModel, table=True):
    """확정한 전략의 한 버전(portfolio.json). 만든 뒤에는 고치지 않는다."""

    __tablename__ = "strategy_version"  # pyright: ignore[reportAssignmentType]

    portfolio_id: str = Field(primary_key=True)
    revision: int = Field(primary_key=True)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    draft_id: str = Field(foreign_key="strategy_draft.id", unique=True)
    data: dict[str, Any] = Field(sa_type=JSONB)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))


class LlmCallRecord(SQLModel, table=True):
    """LLM 호출 기록(_record). 어떤 출력으로 칸을 채웠는지 나중에 확인한다."""

    __tablename__ = "llm_call"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    draft_id: str = Field(foreign_key="strategy_draft.id", index=True)
    turn_id: str
    task: str
    model: str
    prompt_version: str
    attempts: int
    errors: list[str] = Field(sa_type=JSONB)
    output: dict[str, Any] = Field(sa_type=JSONB)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))
