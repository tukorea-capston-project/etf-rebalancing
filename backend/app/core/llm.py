"""Ollama 클라이언트. 연결 실패와 타임아웃을 원인이 드러나는 오류로 바꾼다(docs/infra.md LLM)."""

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.config import Settings


class LlmError(Exception):
    """LLM을 쓸 수 없다. 메시지를 사용자에게 보여 줄 수 있다."""


class LlmUnavailableError(LlmError):
    pass


class LlmTimeoutError(LlmError):
    pass


@dataclass(frozen=True)
class Message:
    role: str  # system / user / assistant
    content: str


class LlmClient(Protocol):
    @property
    def model(self) -> str: ...

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        """JSON 스키마로 형식을 강제해 부르고, 응답 본문(JSON 문자열)을 돌려준다."""
        ...


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        timeout_seconds: float,
        client: httpx.Client | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/api/chat"
        self._model = model
        self._client = client or httpx.Client(timeout=timeout_seconds)

    @classmethod
    def from_settings(cls, settings: Settings) -> "OllamaClient":
        return cls(
            settings.ollama_base_url,
            settings.ollama_model,
            settings.ollama_timeout_seconds,
        )

    @property
    def model(self) -> str:
        return self._model

    def chat(self, messages: list[Message], schema: dict[str, Any]) -> str:
        try:
            response = self._client.post(
                self._url,
                json={
                    "model": self._model,
                    "messages": [
                        {"role": m.role, "content": m.content} for m in messages
                    ],
                    "format": schema,
                    "stream": False,
                    "think": False,
                    "options": {"temperature": 0},
                },
            )
        except httpx.TimeoutException as e:
            raise LlmTimeoutError("LLM 서버의 응답이 늦어 중단했습니다.") from e
        except httpx.TransportError as e:
            raise LlmUnavailableError("LLM 서버에 연결할 수 없습니다.") from e

        if response.status_code == 404:
            raise LlmUnavailableError(f"LLM 서버에 모델이 없습니다: {self._model}")
        if response.status_code != 200:
            raise LlmUnavailableError(
                f"LLM 서버가 오류를 돌려줬습니다(HTTP {response.status_code})."
            )
        try:
            content = response.json()["message"]["content"]
        except (ValueError, KeyError, TypeError) as e:
            raise LlmUnavailableError("LLM 서버의 응답 형식이 예상과 다릅니다.") from e
        return str(content)
