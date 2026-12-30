"""운용의 국면 판단. 예약 작업 워커가 아침 수집 뒤에 부른다. 설계는 docs/macro.md 국면 판단."""

from datetime import date, datetime

from sqlmodel import Session, col, select

from app.macro.indicators import Assessment, latest_fetch, load_indicators
from app.macro.judge import JudgeKind, Judgement, judge, replay
from app.macro.models import MarketState
from app.macro.regimes import Regimes
from app.market_data.calendar import MarketCalendar
from app.market_data.indicators import past_business_days
from app.strategy.config import load_policy


def latest_state(session: Session, until: date | None = None) -> MarketState | None:
    query = select(MarketState).order_by(col(MarketState.as_of).desc()).limit(1)
    if until:
        query = query.where(MarketState.as_of <= until)
    return session.exec(query).one_or_none()


def read(state: MarketState) -> Judgement:
    return Judgement.model_validate(state.data)


def judge_day(
    session: Session, as_of: date, now: datetime, calendar: MarketCalendar
) -> Judgement | None:
    """기준일의 국면을 판단해 저장한다. 이미 판단했으면 저장한 것을 돌려준다.

    금리 지표를 한 번도 받지 않았으면 판단할 수 없어 None이다.
    """
    last = latest_state(session)
    if last and last.as_of >= as_of:
        found = session.get(MarketState, as_of)
        return read(found) if found else None
    if latest_fetch(session) is None:
        return None
    data, policy = load_indicators(session), load_policy().macro
    if last is None:
        # 처음이면 과거를 차례로 판단해 지금 국면까지 온다
        days = [d for d in past_business_days(session) if d < as_of]
        path = replay(data, [*days, as_of], policy)[:-1]
        for found in path:
            if found.changed_axes or found is path[-1]:
                _save(session, found, replayed=True)
        before = path[-1].after if path else Regimes()
    else:
        before = read(last).after
    judgement = judge(
        data, before, as_of, now, policy, regular=calendar.is_week_end(as_of)
    )
    _save(session, judgement)
    session.commit()
    return judgement


def skip_day(session: Session, as_of: date, now: datetime, reason: str) -> None:
    """데이터가 들어오지 않은 날은 지금 국면을 유지하고 건너뛴 사실을 남긴다."""
    last = latest_state(session)
    if last is None or last.as_of >= as_of:
        return
    regimes = read(last).after
    kept = Judgement(
        as_of=as_of,
        judged_at=now,
        kind=JudgeKind.EVENT,
        assessment=Assessment(),
        before=regimes,
        after=regimes,
    )
    _save(session, kept, skipped=reason)
    session.commit()


def _save(
    session: Session,
    judgement: Judgement,
    *,
    replayed: bool = False,
    skipped: str | None = None,
) -> None:
    session.add(
        MarketState(
            as_of=judgement.as_of,
            judged_at=judgement.judged_at,
            data=judgement.model_dump(mode="json"),
            replayed=replayed,
            skipped=skipped,
        )
    )
