"""사용자와 로그인 세션. 설계는 docs/auth.md."""

from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    # "user"는 PostgreSQL 예약어라 피한다
    __tablename__ = "app_user"  # pyright: ignore[reportAssignmentType]

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(unique=True, max_length=254)  # 소문자로 저장한다
    password_hash: str  # 원문은 어디에도 남기지 않는다
    failed_logins: int = 0
    locked_until: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    created_at: datetime = Field(sa_type=DateTime(timezone=True))


class LoginSession(SQLModel, table=True):
    """세션 ID는 쿠키에만 두고 DB에는 해시를 둔다. DB가 유출돼도 세션을 훔칠 수 없다."""

    __tablename__ = "login_session"  # pyright: ignore[reportAssignmentType]

    token_hash: str = Field(primary_key=True, max_length=64)
    user_id: int = Field(foreign_key="app_user.id", index=True)
    expires_at: datetime = Field(sa_type=DateTime(timezone=True))
