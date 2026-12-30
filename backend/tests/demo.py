"""가상 시세로 백엔드 전체(API 서버 + 백테스트 워커)를 자기 PC에서 띄운다.

`backend/`에서: uv run python -m tests.demo (먼저 루트에서 docker compose up -d db-test)
테스트 DB 서버 안에 etf_demo라는 DB를 따로 만들어 쓴다. 서비스 DB는 건드리지 않고, pytest를
돌려도 데모 데이터가 지워지지 않는다. 컨테이너를 내리면 데이터는 사라진다.
"""

import os
from datetime import date, timedelta

DEMO_DB = "etf_demo"
# 앱이 설정을 읽기 전에 덮어쓴다. 환경변수는 .env보다 우선한다
os.environ["POSTGRES_HOST"] = "localhost"
os.environ["POSTGRES_PORT"] = "15433"

import psycopg
from psycopg import sql
from sqlmodel import Session, col, delete, func, select

from app.core.clock import now_kst
from app.core.config import get_settings
from app.core.db import get_engine
from app.local import migrate, run_servers
from app.macro.models import MarketState
from app.macro.service import judge_day, latest_state
from app.market_data.calendar import MarketCalendar
from app.market_data.models import EtfDailyPrice, IndicatorValue, PriceCollectionLog
from tests.demo_data import DEMO_ETFS, DEMO_SHIFT
from tests.macro.fakes import save_indicators
from tests.synthetic import business_days, save_prices

# 선정 기간 2년이 지난 2012년부터 백테스트할 수 있다
START = date(2010, 1, 4)


def create_database() -> None:
    settings = get_settings()
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        dbname=settings.postgres_db,
        autocommit=True,
    ) as connection:
        found = connection.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", [DEMO_DB]
        ).fetchone()
        if not found:
            connection.execute(
                sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DEMO_DB))
            )
    os.environ["POSTGRES_DB"] = DEMO_DB
    get_settings.cache_clear()


def fill_prices() -> None:
    """어제까지의 가상 시세가 다 있으면 그대로 두고, 아니면 다시 채운다."""
    yesterday = business_days(START, date.today() - timedelta(days=1))[-1]
    with Session(get_engine()) as session:
        first, last, codes = session.exec(
            select(
                func.min(EtfDailyPrice.trade_date),
                func.max(EtfDailyPrice.trade_date),
                func.count(func.distinct(EtfDailyPrice.code)),
            )
        ).one()
        if (first, last, codes) == (START, yesterday, len(DEMO_ETFS)):
            return
        real = session.exec(
            select(EtfDailyPrice.name)
            .where(~col(EtfDailyPrice.name).startswith("예시 "))
            .limit(1)
        ).first()
        if real:
            raise SystemExit(
                f"{DEMO_DB}에 가상 시세가 아닌 {real}이(가) 있어 멈춥니다."
            )
        print("가상 시세를 만들고 있습니다. 1분 안에 끝납니다.", flush=True)
        session.execute(delete(EtfDailyPrice))
        session.execute(delete(PriceCollectionLog))
        count = save_prices(session, DEMO_ETFS, START, yesterday, seed=11)
        print(f"가상 시세 {count:,}행을 넣었습니다.", flush=True)


def fill_indicators() -> None:
    """가상 국면 지표를 넣고 어제의 국면까지 판단해 둔다. 예약 작업 워커가 하는 일을 대신한다."""
    yesterday = business_days(START, date.today() - timedelta(days=1))[-1]
    with Session(get_engine()) as session:
        state = latest_state(session)
        if state and state.as_of == yesterday:
            return
        print("가상 국면 지표를 만들고 있습니다.", flush=True)
        session.execute(delete(IndicatorValue))
        session.execute(delete(MarketState))
        save_indicators(session, date(2002, 1, 1), yesterday, shift=DEMO_SHIFT)
        judge_day(session, yesterday, now_kst(), MarketCalendar.load())


def main() -> None:
    create_database()
    migrate()
    fill_prices()
    fill_indicators()
    run_servers()


if __name__ == "__main__":
    main()
