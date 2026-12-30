"""Ollama 클라이언트 테스트. 실제 Ollama는 부르지 않는다."""

import json
from collections.abc import Callable

import httpx
import pytest

from app.core.llm import LlmTimeoutError, LlmUnavailableError, Message, OllamaClient


def client(handler: Callable[[httpx.Request], httpx.Response]) -> OllamaClient:
    return OllamaClient(
        "http://llm:11434/",
        "m",
        1,
        httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_스키마와_함께_부르고_본문을_돌려준다() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"message": {"content": '{"a": 1}'}})

    assert (
        client(handler).chat([Message("user", "안녕")], {"type": "object"})
        == '{"a": 1}'
    )
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "http://llm:11434/api/chat"
    assert body["format"] == {"type": "object"} and body["stream"] is False


def test_연결_실패와_타임아웃과_모델_없음을_구분해_알린다() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(LlmUnavailableError, match="연결할 수 없습니다"):
        client(refuse).chat([], {})
    with pytest.raises(LlmTimeoutError, match="늦어"):
        client(slow).chat([], {})
    with pytest.raises(LlmUnavailableError, match="모델이 없습니다"):
        client(lambda _: httpx.Response(404, json={})).chat([], {})
    with pytest.raises(LlmUnavailableError, match="형식"):
        client(lambda _: httpx.Response(200, text="x")).chat([], {})
