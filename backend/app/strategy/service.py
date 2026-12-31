"""초안 대화와 전략 버전을 저장한다. 해석은 parse.py, 규칙과 생성은 draft.py가 맡는다."""

import secrets
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any

from sqlmodel import Session, col, func, select

from app.core.llm import LlmClient
from app.macro.service import latest_state, read
from app.market_data.cache import NoPriceDataError, get_panel
from app.market_data.models import EtfDailyPrice
from app.market_data.panel import PricePanel
from app.strategy.answers import Reply, answer_from, look_up
from app.strategy.build import DraftBuilder
from app.strategy.config import load_catalog, load_policy
from app.strategy.confirm import confirm
from app.strategy.draft import Draft, DraftError, DraftStatus, Slot
from app.strategy.edit import (
    OUT_OF_SCOPE_TEXT,
    EtfDirectory,
    answer_question,
    apply_message,
    new_draft,
)
from app.strategy.interpret import interpret
from app.strategy.models import LlmCallRecord, StrategyDraft, StrategyVersion
from app.strategy.parsed import Intent, ParseResult
from app.strategy.reader import Action
from app.strategy.schema import (
    Amounts,
    Origin,
    RebalanceRule,
    SlotSource,
    Strategy,
)
from app.strategy.universe import Universe, load_universe_rules, select_universe

# 선정 기간의 첫 주를 찾으려면 선정 기간보다 조금 더 읽어야 한다
_EXTRA_DAYS = 30


class QuestionOnlyError(DraftError):
    """만들 내용 없이 질문만 있는 문장이다. 화면이 질문으로 다시 보낸다."""


class NotFoundError(Exception):
    """없거나 다른 사용자의 데이터다. 둘을 구분해 알려 주지 않는다."""


@dataclass(frozen=True)
class Market:
    """오늘(수집한 마지막 영업일) 기준의 투자 대상."""

    panel: PricePanel
    universe: Universe
    directory: EtfDirectory

    @property
    def builder(self) -> DraftBuilder:
        return DraftBuilder(self.panel, self.universe, load_catalog(), load_policy())


@dataclass(frozen=True)
class DraftResult:
    row: StrategyDraft
    draft: Draft
    notices: list[str]


def load_market(session: Session) -> Market:
    weeks = load_policy().construction.selection_weeks
    panel = get_panel(session, days=weeks * 7 + _EXTRA_DAYS)
    t = len(panel.days) - 1
    return Market(
        panel,
        select_universe(panel, t, load_universe_rules(), weeks),
        EtfDirectory.from_panel(panel, t, load_catalog()),
    )


def first_backtest_day(session: Session) -> date:
    """종목을 고르는 데 쓸 시세(선정 기간)가 처음 갖춰지는 날. 전략에 따라 더 늦을 수 있다."""
    first = session.exec(select(func.min(EtfDailyPrice.trade_date))).one()
    if first is None:
        raise NoPriceDataError("수집한 시세가 없습니다. 시세를 먼저 수집해 주세요.")
    return first + timedelta(weeks=load_policy().construction.selection_weeks)


# --- 초안 ---------------------------------------------------------------------


def create_draft(
    session: Session, user_id: int, llm: LlmClient, text: str | None
) -> DraftResult:
    """새 초안을 만든다. 문장이 없으면 LLM 없이 기본 묶음으로 시작한다."""
    draft = new_draft(_new_id("dr"), load_catalog(), load_policy())
    parsed = _parse(session, llm, draft, text) if text else None
    if parsed and not _asks_portfolio(parsed):
        kind = QuestionOnlyError if Intent.QUESTION in parsed.intents else DraftError
        raise kind(" ".join(["포트폴리오로 만들 내용이 없습니다.", *_notices(parsed)]))
    market = load_market(session)
    if text and parsed:
        apply_message(draft, text, parsed, market.directory, market.universe)
        draft.notices, draft.asked = _notices(parsed), _asked(parsed, text)
    market.builder.advance(draft)
    row = StrategyDraft(
        id=draft.draft_id, user_id=user_id, data={}, updated_at=datetime.now(UTC)
    )
    session.add(row)
    session.flush()  # LLM 기록이 초안을 가리키므로 먼저 넣는다
    if parsed:
        _record_calls(session, draft, parsed)
    return _save(session, row, draft)


def get_draft(session: Session, user_id: int, draft_id: str) -> DraftResult:
    row = _own_draft(session, user_id, draft_id)
    draft = Draft.model_validate(row.data)
    return DraftResult(row, draft, draft.notices)


def add_message(
    session: Session, user_id: int, draft_id: str, llm: LlmClient, text: str
) -> DraftResult:
    before = _open_draft(_own_draft(session, user_id, draft_id))
    parsed = _parse(session, llm, before, text)
    market = load_market(session)
    # LLM을 기다리는 동안 초안이 바뀌었을 수 있어 다시 읽는다
    row = _own_draft(session, user_id, draft_id, lock=True)
    draft = _open_draft(row)
    draft.asked = _asked(parsed, text)
    if not _asks_portfolio(parsed) and draft.open_question is None:
        # 전략은 그대로 두고 질문만 남긴다
        _save(session, row, draft)
        return DraftResult(row, draft, _notices(parsed))
    apply_message(draft, text, parsed, market.directory, market.universe)
    draft.notices = _notices(parsed)
    _record_calls(session, draft, parsed)
    _advance_again(draft, market)
    return _save(session, row, draft)


def answer(
    session: Session, user_id: int, draft_id: str, question_id: str, value: str
) -> DraftResult:
    market = load_market(session)
    row = _own_draft(session, user_id, draft_id, lock=True)
    draft = _open_draft(row)
    question = draft.open_question
    if question is None or question.question_id != question_id:
        raise DraftError("이미 답한 질문입니다. 화면을 새로 고쳐 주세요.")
    answer_question(draft, value, load_policy())
    market.builder.advance(draft)
    return _save(session, row, draft)


def set_conditions(
    session: Session,
    user_id: int,
    draft_id: str,
    amounts: Amounts,
    rebalance: RebalanceRule,
) -> DraftResult:
    """리밸런싱 조건과 금액을 화면에서 직접 정한다."""
    market = load_market(session)
    row = _own_draft(session, user_id, draft_id, lock=True)
    draft = _open_draft(row)
    slots = draft.slots
    new = partial(Slot, source=SlotSource.ANSWER)
    monthly, day = amounts.monthly_contribution_krw, amounts.monthly_contribution_day
    # 바꾸지 않은 칸은 말씀하신 문장(근거)을 그대로 둔다
    if not slots.capital_krw or slots.capital_krw.value != amounts.capital_krw:
        slots.capital_krw = new(value=amounts.capital_krw)
    if not slots.rebalance or slots.rebalance.value != rebalance:
        slots.rebalance = new(value=rebalance)
    old = slots.monthly_contribution_krw
    if (old.value if old else None) != monthly:
        slots.monthly_contribution_krw = new(value=monthly) if monthly else None
    old = slots.monthly_contribution_day
    if (old.value if old else None) != day:
        slots.monthly_contribution_day = new(value=day) if day else None
    _advance_again(draft, market)
    return _save(session, row, draft)


def _parse(session: Session, llm: LlmClient, draft: Draft, text: str) -> ParseResult:
    known = _known(draft)
    question = draft.open_question
    ranking = draft.slots.ranking
    # 응답이 수십 초 걸리므로 그동안 DB 연결을 잡고 있지 않는다
    session.commit()
    return interpret(
        llm,
        text,
        catalog=load_catalog(),
        policy=load_policy(),
        known_slots=known if draft.turns else None,
        last_question=question.question_key if question else None,
        ranking=ranking.value if ranking else None,
    )


def _known(draft: Draft) -> dict[str, Any]:
    """LLM에 알려 줄 지금까지의 칸. 작은 모델이 근거(quote)까지 베껴 적지 않게 값만 준다."""
    slots = draft.slots
    values = {
        "목적": slots.goal,
        "기간(개월)": slots.horizon_months,
        "투자금(원)": slots.capital_krw,
        "월 적립금(원)": slots.monthly_contribution_krw,
    }
    known: dict[str, Any] = {k: v.value for k, v in values.items() if v}
    if slots.rebalance:
        known["리밸런싱"] = slots.rebalance.value.condition
    known["ETF"] = [e.name for e in slots.etfs if e.action is Action.INCLUDE]
    return known


def _asks_portfolio(parsed: ParseResult) -> bool:
    return bool({Intent.CREATE, Intent.EDIT} & set(parsed.intents))


def _asked(parsed: ParseResult, text: str) -> str | None:
    return text if Intent.QUESTION in parsed.intents else None


def reply_to(session: Session, llm: LlmClient, question: str) -> Reply:
    """단순질문의 답. 초안은 바꾸지 않는다."""
    market = load_market(session)
    state = latest_state(session)
    entries = look_up(
        question,
        market.panel,
        market.universe,
        market.directory,
        read(state).after.names() if state else None,
    )
    session.commit()  # LLM을 기다리는 동안 DB 연결을 잡고 있지 않는다
    return answer_from(llm, question, entries)


def _notices(parsed: ParseResult) -> list[str]:
    notices = list(parsed.notices)
    if Intent.IMPROPER in parsed.intents:
        notices.append("도와드릴 수 없는 내용이 있어요.")
    if not _asks_portfolio(parsed):
        notices += [
            f"“{i.quote}” — {OUT_OF_SCOPE_TEXT[i.reason]}" for i in parsed.out_of_scope
        ]
    return notices


def _advance_again(draft: Draft, market: Market) -> None:
    """칸이 바뀌었으므로 답하지 않은 질문은 버리고, 필요하면 다시 묻는다."""
    if draft.open_question:
        draft.questions.pop()
    market.builder.advance(draft)


def _record_calls(session: Session, draft: Draft, parsed: ParseResult) -> None:
    for call in parsed.calls:
        session.add(
            LlmCallRecord(
                draft_id=draft.draft_id,
                turn_id=draft.turns[-1].turn_id,
                task=call.task,
                model=call.model,
                prompt_version=call.prompt_version,
                attempts=call.attempts,
                errors=call.errors,
                output=call.output,
                created_at=datetime.now(UTC),
            )
        )


def _own_draft(
    session: Session, user_id: int, draft_id: str, *, lock: bool = False
) -> StrategyDraft:
    query = select(StrategyDraft).where(
        StrategyDraft.id == draft_id, StrategyDraft.user_id == user_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = session.exec(query).one_or_none()
    if row is None:
        raise NotFoundError
    return row


def _open_draft(row: StrategyDraft) -> Draft:
    draft = Draft.model_validate(row.data)
    if draft.status is DraftStatus.CONFIRMED:
        raise DraftError("이미 확정한 전략입니다. 고치면 새 버전으로 만들어 주세요.")
    return draft


def _save(session: Session, row: StrategyDraft, draft: Draft) -> DraftResult:
    row.data = draft.model_dump(mode="json")
    row.updated_at = datetime.now(UTC)
    session.add(row)
    session.commit()
    session.refresh(row)
    return DraftResult(row, draft, draft.notices)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(9)}"


# --- 전략 버전 ------------------------------------------------------------------


def confirm_draft(
    session: Session, user_id: int, draft_id: str, name: str | None
) -> StrategyVersion:
    """초안을 확정한다. 고치던 전략이 있으면 새 버전, 없으면 새 전략의 첫 버전이다."""
    row = _own_draft(session, user_id, draft_id, lock=True)
    draft = _open_draft(row)
    base = row.base_portfolio_id
    now = datetime.now(UTC)
    strategy = confirm(
        draft,
        portfolio_id=base or _new_id("pf"),
        name=name or _default_name(session, user_id, row),
        now=now,
    )
    if base:
        # 같은 전략을 고치는 초안이 여럿이어도 버전 번호가 겹치지 않게 첫 버전을 잠근다
        session.exec(
            select(StrategyVersion)
            .where(StrategyVersion.portfolio_id == base, StrategyVersion.revision == 1)
            .with_for_update()
        ).one()
        last = session.exec(
            select(func.max(StrategyVersion.revision)).where(
                StrategyVersion.portfolio_id == base
            )
        ).one()
        strategy = strategy.model_copy(
            update={
                "revision": (last or 0) + 1,
                "prev_revision": row.base_revision,
                "origin": Origin(type="직접수정", draft_id=draft_id),
            }
        )
    version = StrategyVersion(
        portfolio_id=strategy.portfolio_id,
        revision=strategy.revision,
        user_id=user_id,
        draft_id=draft_id,
        data=strategy.model_dump(mode="json"),
        created_at=now,
    )
    session.add(version)
    _save(session, row, draft)
    session.refresh(version)
    return version


def _default_name(session: Session, user_id: int, row: StrategyDraft) -> str:
    if row.base_portfolio_id and row.base_revision:
        base = get_version(session, user_id, row.base_portfolio_id, row.base_revision)
        return Strategy.model_validate(base.data).name
    count = session.exec(
        select(func.count(func.distinct(StrategyVersion.portfolio_id))).where(
            StrategyVersion.user_id == user_id
        )
    ).one()
    return f"전략 {count + 1}"


def list_versions(session: Session, user_id: int) -> list[StrategyVersion]:
    """새로 만든 것부터."""
    return list(
        session.exec(
            select(StrategyVersion)
            .where(StrategyVersion.user_id == user_id)
            .order_by(col(StrategyVersion.created_at).desc())
        )
    )


def get_version(
    session: Session, user_id: int, portfolio_id: str, revision: int
) -> StrategyVersion:
    row = session.exec(
        select(StrategyVersion).where(
            StrategyVersion.portfolio_id == portfolio_id,
            StrategyVersion.revision == revision,
            StrategyVersion.user_id == user_id,
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError
    return row


def edit_version(
    session: Session, user_id: int, portfolio_id: str, revision: int
) -> DraftResult:
    """확정한 전략을 고칠 새 초안. 지금까지 채운 칸을 물려받고 오늘 데이터로 다시 만든다."""
    version = get_version(session, user_id, portfolio_id, revision)
    source = _own_draft(session, user_id, version.draft_id)
    draft = Draft.model_validate(source.data)
    draft.draft_id = _new_id("dr")
    draft.status, draft.notices = DraftStatus.ASKING, []
    load_market(session).builder.advance(draft)
    row = StrategyDraft(
        id=draft.draft_id,
        user_id=user_id,
        base_portfolio_id=portfolio_id,
        base_revision=revision,
        data={},
        updated_at=datetime.now(UTC),
    )
    return _save(session, row, draft)
