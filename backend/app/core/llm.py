"""Ollama 클라이언트. 연결 실패와 타임아웃을 원인이 드러나는 오류로 바꾼다(docs/infra.md LLM)."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import Settings


class LlmError(Exception):
    """LLM을 쓸 수 없다. 메시지를 사용자에게 보여 줄 수 있다."""


class LlmUnavailableError(LlmError):
    pass


class LlmTimeoutError(LlmError):
    pass


class LlmFormatError(LlmError):
    """다시 요청해도 정한 형식으로 답하지 않았다."""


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


@dataclass(frozen=True)
class Answer[M: BaseModel]:
    output: M
    attempts: int
    errors: list[str] = field(default_factory=list)


def ask[M: BaseModel](
    client: LlmClient,
    output: type[M],
    messages: list[Message],
    retries: int,
    check: Callable[[M], str | None] = lambda _: None,
) -> Answer[M]:
    """정한 형식으로 답을 받는다. 형식이나 check가 틀리면 오류를 알려 주고 다시 요청한다."""
    schema = output.model_json_schema()
    errors: list[str] = []
    talk = list(messages)
    for attempt in range(1, retries + 2):
        content = client.chat(talk, schema)
        try:
            parsed = output.model_validate_json(content)
        except ValidationError as e:
            error = "; ".join(
                f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                for err in e.errors()[:5]
            )
        else:
            error = check(parsed)
            if error is None:
                return Answer(parsed, attempt, errors)
        errors.append(error)
        talk = [
            *messages,
            Message("assistant", content),
            Message("user", f"형식이 틀렸습니다. 고쳐서 JSON만 다시 쓰세요. {error}"),
        ]
    raise LlmFormatError(errors[-1])
