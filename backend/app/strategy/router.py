"""전략 만들기 API: 초안 대화, 확인, 전략 버전."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.router import DbSession, UserId
from app.core.config import get_settings
from app.core.llm import LlmClient, OllamaClient
from app.strategy import service
from app.strategy.confirm import rebalance_text
from app.strategy.draft import Draft
from app.strategy.schema import Amounts, RebalanceRule

router = APIRouter(tags=["strategy"])

Text = Annotated[str, Field(min_length=1, max_length=1000)]


def get_llm() -> LlmClient:
    return OllamaClient.from_settings(get_settings())


Llm = Annotated[LlmClient, Depends(get_llm)]


class CreateRequest(BaseModel):
    text: Text | None = None  # 없으면 LLM 없이 기본 묶음으로 시작한다


class MessageRequest(BaseModel):
    text: Text


class AnswerRequest(BaseModel):
    question_id: str
    value: str = Field(max_length=100)


class ConditionsRequest(BaseModel):
    amounts: Amounts
    rebalance: RebalanceRule


class ConfirmRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)


class DraftView(BaseModel):
    draft: Draft
    rebalance_text: str | None
    base_revision: int | None  # 고치는 중이면 원래 버전
    notices: list[str]


class ReplyView(BaseModel):
    text: str
    sources: list[str]  # 근거로 쓴 사전 항목


class VersionKey(BaseModel):
    portfolio_id: str
    revision: int


def _view(result: service.DraftResult) -> DraftView:
    rule = result.draft.slots.rebalance
    return DraftView(
        draft=result.draft,
        rebalance_text=rebalance_text(rule.value) if rule else None,
        base_revision=result.row.base_revision,
        notices=result.notices,
    )


@router.post("/drafts", status_code=201)
def create_draft(
    body: CreateRequest, session: DbSession, user_id: UserId, llm: Llm
) -> DraftView:
    return _view(service.create_draft(session, user_id, llm, body.text))


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: str, session: DbSession, user_id: UserId) -> DraftView:
    return _view(service.get_draft(session, user_id, draft_id))


@router.post("/drafts/{draft_id}/messages")
def add_message(
    draft_id: str, body: MessageRequest, session: DbSession, user_id: UserId, llm: Llm
) -> DraftView:
    return _view(service.add_message(session, user_id, draft_id, llm, body.text))


@router.post("/questions")
def ask_question(
    body: MessageRequest, session: DbSession, _: UserId, llm: Llm
) -> ReplyView:
    """단순질문의 답. 전략 변환과 나눠 불러, 한 요청이 LLM을 여러 번 기다리지 않게 한다."""
    reply = service.reply_to(session, llm, body.text)
    return ReplyView(text=reply.text, sources=reply.sources)


@router.post("/drafts/{draft_id}/answers")
def answer(
    draft_id: str, body: AnswerRequest, session: DbSession, user_id: UserId
) -> DraftView:
    return _view(
        service.answer(session, user_id, draft_id, body.question_id, body.value)
    )


@router.put("/drafts/{draft_id}/conditions")
def set_conditions(
    draft_id: str, body: ConditionsRequest, session: DbSession, user_id: UserId
) -> DraftView:
    return _view(
        service.set_conditions(session, user_id, draft_id, body.amounts, body.rebalance)
    )


@router.post("/drafts/{draft_id}/confirm", status_code=201)
def confirm(
    draft_id: str, body: ConfirmRequest, session: DbSession, user_id: UserId
) -> VersionKey:
    version = service.confirm_draft(session, user_id, draft_id, body.name)
    return VersionKey(portfolio_id=version.portfolio_id, revision=version.revision)


@router.post("/strategies/{portfolio_id}/{revision}/edit", status_code=201)
def edit(
    portfolio_id: str, revision: int, session: DbSession, user_id: UserId
) -> DraftView:
    return _view(service.edit_version(session, user_id, portfolio_id, revision))
