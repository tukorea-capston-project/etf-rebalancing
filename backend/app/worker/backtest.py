"""백테스트 워커. 대기열에서 작업을 하나씩 꺼내 실행한다.

`backend/`에서: uv run python -m app.worker.backtest
"""

import logging
import time

from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app.backtest.jobs import requeue_interrupted, run_next
from app.core.config import LOCAL_DB_PORT, TEST_DB_PORT, get_settings
from app.core.db import get_engine

POLL_SECONDS = 1
RETRY_SECONDS = 5

logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = get_settings()
    # 팀원 PC에서 서비스 DB의 대기열을 처리하면 EC2 워커와 겹친다
    if not settings.worker_enabled and settings.postgres_port not in (
        TEST_DB_PORT,
        LOCAL_DB_PORT,
    ):
        raise SystemExit(
            "워커는 EC2(WORKER_ENABLED=true)나 자기 PC의 DB"
            f"(POSTGRES_PORT={TEST_DB_PORT} 또는 {LOCAL_DB_PORT})에서만 실행합니다."
        )
    logger.info("백테스트 워커 시작")
    recovered = False
    while True:
        try:
            with Session(get_engine()) as session:
                if not recovered:
                    requeue_interrupted(session)
                    recovered = True
                worked = run_next(session)
        except OperationalError as e:
            logger.warning("DB에 연결할 수 없어 다시 시도합니다: %s", type(e).__name__)
            recovered = False  # 끊긴 동안 "실행 중"으로 남은 작업이 있을 수 있다
            time.sleep(RETRY_SECONDS)
            continue
        if not worked:
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
