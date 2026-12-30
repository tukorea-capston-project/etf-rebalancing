"""자기 PC 실행 명령 테스트. 실제 시세 DB에는 접속하지 않는다."""

import subprocess
import sys

import pytest

from app import local


def test_env의_주소와_무관하게_실제_시세_DB만_쓴다(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_HOST", "100.64.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "15432")
    code = (
        "from app.local import use_local_db; use_local_db(); "
        "from app.core.config import get_settings; s = get_settings(); "
        "print(s.postgres_host, s.postgres_port)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], check=True, capture_output=True, text=True
    )
    assert result.stdout.split() == ["localhost", "15434"]


def test_시세가_없으면_서버를_띄우지_않고_받는_방법을_알린다(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(local, "use_local_db", lambda: None)
    monkeypatch.setattr(local, "migrate", lambda: None)
    monkeypatch.setattr(local, "_last_price_day", lambda: None)
    monkeypatch.setattr(local, "run_servers", lambda: pytest.fail("서버를 띄웠다"))
    monkeypatch.setattr(sys, "argv", ["app.local"])

    assert local.main() == 1
    assert "app.local collect" in capsys.readouterr().out
