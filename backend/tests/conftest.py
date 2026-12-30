"""테스트 공통 설정.

테스트는 개발용 DB(AWS 공용 DB, 로컬 개발 DB)에서 돌리지 않는다. 앱이 설정을
읽기 전에 DB 주소를 로컬 테스트 DB(localhost:15433)로 덮어쓴다.
.env의 POSTGRES_HOST가 AWS를 가리켜도 테스트는 로컬에서 돈다.
환경변수는 .env보다 우선한다.
"""

import os
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from sqlmodel import Session

TEST_DB_HOST = "localhost"
TEST_DB_PORT = "15433"

os.environ["POSTGRES_HOST"] = TEST_DB_HOST
os.environ["POSTGRES_PORT"] = TEST_DB_PORT


# 앱 모듈은 위에서 DB 주소를 바꾼 뒤에 읽어야 하므로 함수 안에서 import한다


@pytest.fixture(scope="session")
def tables() -> None:
    """테이블을 지우고 다시 만든다. create_all은 있는 테이블을 고치지 않기 때문이다."""
    from sqlmodel import SQLModel

    import app.main  # noqa: F401  모든 테이블 등록
    from app.core.db import get_engine

    SQLModel.metadata.drop_all(get_engine())
    SQLModel.metadata.create_all(get_engine())


def empty_tables(session: "Session", *, keep: tuple[str, ...] = ()) -> None:
    from sqlalchemy import text
    from sqlmodel import SQLModel

    names = ", ".join(t for t in SQLModel.metadata.tables if t not in keep)
    session.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    session.commit()


@pytest.fixture
def db(tables: None) -> Iterator["Session"]:
    """빈 테이블에서 시작하는 DB 세션."""
    from sqlmodel import Session

    from app.core.db import get_engine
    from app.market_data.cache import clear_cache

    clear_cache()
    with Session(get_engine()) as session:
        empty_tables(session)
        yield session
