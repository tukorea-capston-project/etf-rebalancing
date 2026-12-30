import subprocess
import sys

import pytest

import app.worker.backtest as worker
from app.core.config import LOCAL_DB_PORT, TEST_DB_PORT, get_settings


def test_워커_프로세스만으로_모든_외래키를_찾는다() -> None:
    """pytest에는 앱 전체의 모델이 올라와 있어, 워커가 빠뜨린 import가 드러나지 않는다."""
    code = (
        "import app.worker.backtest; from sqlmodel import SQLModel; "
        "[fk.column for t in SQLModel.metadata.tables.values() for fk in t.foreign_keys]"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("port", [TEST_DB_PORT, LOCAL_DB_PORT])
def test_자기_PC의_DB에서는_대기열을_처리한다(
    monkeypatch: pytest.MonkeyPatch, port: int
) -> None:
    class Started(Exception):
        pass

    def stop(_: object) -> None:
        raise Started

    settings = get_settings().model_copy(
        update={"postgres_port": port, "worker_enabled": False}
    )
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(worker, "requeue_interrupted", stop)
    with pytest.raises(Started):
        worker.main()


def test_팀원_PC에서_서비스_DB의_대기열은_처리하지_않는다(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings().model_copy(
        update={"postgres_port": 15432, "worker_enabled": False}
    )
    monkeypatch.setattr(worker, "get_settings", lambda: settings)
    monkeypatch.setattr(
        worker, "requeue_interrupted", lambda _: pytest.fail("대기열을 건드렸다")
    )
    with pytest.raises(SystemExit):
        worker.main()
