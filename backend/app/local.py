"""자기 PC에서 실제 시세로 실행한다. 데이터는 compose.yaml의 db-local에 남는다.

`backend/`에서 (먼저 루트에서 docker compose up -d db-local)
- 시세 받기: uv run python -m app.local collect (처음에는 한 시간 넘게 걸리고, 다음부터는 새 날짜만)
- 실행: uv run python -m app.local (API 서버 + 백테스트 워커)

서비스 DB(EC2)는 건드리지 않는다. 가상 시세로 시연하려면 tests/demo.py를 쓴다.
"""

import os
import subprocess
import sys
import time

from app.core.config import LOCAL_DB_PORT, ROOT_DIR

BACKEND = ROOT_DIR / "backend"


def use_local_db() -> None:
    """앱이 설정을 읽기 전에 부른다. 환경변수는 .env보다 우선한다."""
    os.environ["POSTGRES_HOST"] = "localhost"
    os.environ["POSTGRES_PORT"] = str(LOCAL_DB_PORT)


def migrate() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, check=True
    )


def run_servers() -> None:
    """API 서버와 백테스트 워커를 띄운다. 하나라도 끝나면 모두 끝낸다."""
    commands = [
        ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        ["-m", "app.worker.backtest"],
    ]
    processes = [subprocess.Popen([sys.executable, *c], cwd=BACKEND) for c in commands]
    try:
        while all(p.poll() is None for p in processes):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in processes:
            p.terminate()
        for p in processes:
            p.wait()


def _last_price_day() -> str | None:
    from sqlmodel import Session, func, select

    from app.core.db import get_engine
    from app.market_data.models import EtfDailyPrice

    with Session(get_engine()) as session:
        last = session.exec(select(func.max(EtfDailyPrice.trade_date))).one()
    return f"{last:%Y.%m.%d}" if last else None


def main() -> int:
    use_local_db()
    args = sys.argv[1:]
    if args not in ([], ["collect"]):
        print("사용법: python -m app.local [collect]")
        return 2
    migrate()
    if args:
        return subprocess.run(
            [sys.executable, "-m", "app.market_data"], cwd=BACKEND, check=False
        ).returncode
    last = _last_price_day()
    if last is None:
        print(
            "받아 둔 시세가 없습니다. 먼저 `python -m app.local collect`를 실행하세요."
        )
        return 1
    print(f"실제 시세로 실행합니다. 마지막 시세: {last}", flush=True)
    run_servers()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
