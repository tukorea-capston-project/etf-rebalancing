"""API 테스트 공통 도구. LLM은 정해 둔 응답을 돌려주는 가짜를 쓴다."""

import json
from typing import Any

from fastapi.testclient import TestClient

from app.core.llm import LlmClient, LlmUnavailableError, Message
from app.main import app
from app.strategy.router import get_llm

EMPTY_SLOTS: dict[str, Any] = {
    "profile": {
        "goal": None,
        "horizon_months": None,
        "capital_krw": None,
        "monthly_contribution_krw": None,
        "monthly_contribution_day": None,
    },
    "asset_classes": [],
    "cash": None,
    "groups": [],
    "etfs": [],
    "rebalance": None,
}


class FakeLlm:
    """답을 순서대로 돌려준다. 답이 떨어지면 LLM이 꺼진 것으로 본다."""

    model = "fake"

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        if not self.answers:
            raise LlmUnavailableError("LLM 서버에 연결할 수 없습니다.")
        return json.dumps(self.answers.pop(0), ensure_ascii=False)


def use_llm(*answers: dict[str, Any]) -> None:
    llm: LlmClient = FakeLlm(*answers)
    app.dependency_overrides[get_llm] = lambda: llm


def intent(*kinds: str) -> dict[str, Any]:
    return {"intent": list(kinds), "out_of_scope": []}


def new_client() -> TestClient:
    # 세션 쿠키가 Secure라 https 주소를 써야 쿠키가 다시 실린다
    return TestClient(app, base_url="https://testserver")


def signed_up(email: str) -> TestClient:
    client = new_client()
    body = {"email": email, "password": "password-1234"}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    return client
