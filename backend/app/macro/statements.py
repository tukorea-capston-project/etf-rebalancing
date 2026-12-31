"""금통위의 정책 방향. 설계는 docs/macro.md 금통위 결정문.

LLM을 쓰지 않는다. 결정문에서 뽑은 금리 결정만으로 정하므로 모델의 사후 지식이 섞이지 않는다.
"""

from dataclasses import dataclass
from datetime import date, datetime

from sqlmodel import Session, col, func, select

from app.market_data.models import PolicyStatement
from app.market_data.statements import RateDecision, rate_decision

_DIRECTION = {RateDecision.RAISE: 1, RateDecision.CUT: -1}


@dataclass(frozen=True)
class Stance:
    meeting_date: date
    direction: int  # 긴축 1, 완화 −1, 아직 금리를 바꾼 적이 없으면 0
    released_at: datetime


def load_stances(session: Session) -> list[Stance]:
    """회의마다의 정책 방향. 금리를 바꾼 회의에서 바뀌고, 동결이면 앞의 방향을 유지한다."""
    now, result = 0, []
    for s in session.exec(
        select(PolicyStatement).order_by(col(PolicyStatement.meeting_date))
    ):
        decision = rate_decision(s.text)
        now = _DIRECTION.get(decision, now) if decision else now
        result.append(Stance(s.meeting_date, now, s.released_at))
    return result


def last_fetched(session: Session) -> datetime | None:
    return session.exec(select(func.max(PolicyStatement.fetched_at))).one()
