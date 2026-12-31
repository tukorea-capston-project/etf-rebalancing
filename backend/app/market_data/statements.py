"""금통위 결정문 수집. 설계는 docs/market-data.md 금통위 통화정책방향 결정문."""

import re
from datetime import date, time
from enum import StrEnum

from sqlmodel import Session, col, func, select

from app.core.clock import now_utc
from app.market_data.bok import FIRST_YEAR, UnreadableError
from app.market_data.indicators import ReleaseRule
from app.market_data.models import PolicyStatement
from app.market_data.sources import (
    CollectionReport,
    FetchError,
    SourceUnavailableError,
    StatementSource,
)

RELEASE = ReleaseRule(time(18, 0))  # 회의 당일 공개된다


class RateDecision(StrEnum):
    RAISE = "인상"
    CUT = "인하"
    HOLD = "동결"


_DECISION = re.compile(
    r"(?:기준금리|콜금리)[^□]{0,120}?(유지|인상|상향|인하|하향)(?!\s*기조)"
)
_DECISIONS = {
    "유지": RateDecision.HOLD,
    "인상": RateDecision.RAISE,
    "상향": RateDecision.RAISE,
    "인하": RateDecision.CUT,
    "하향": RateDecision.CUT,
}


def rate_decision(text: str) -> RateDecision | None:
    """정책금리를 말한 첫 문장의 결정. 뽑지 못하면 None."""
    found = _DECISION.search(re.sub(r"\s+", " ", text))
    return _DECISIONS[found.group(1)] if found else None


def collect_statements(
    session: Session, source: StatementSource, today: date, report: CollectionReport
) -> None:
    """받지 않은 회의의 결정문을 오래된 것부터 받는다.

    연결이 안 되거나 오류 응답을 받으면 거기서 멈춘다. 다음 실행 때 마지막으로 받은 해부터 이어서 받는다.
    """
    stored = set(session.exec(select(col(PolicyStatement.meeting_date))))
    first_fetched = session.exec(select(func.min(PolicyStatement.fetched_at))).one()
    year = max(stored).year if stored else FIRST_YEAR
    try:
        for y in range(year, today.year + 1):
            for meeting in source.meetings(y):
                if meeting.day in stored or meeting.day > today:
                    continue
                try:
                    found = source.fetch_statement(meeting)
                except UnreadableError as e:
                    report.warnings.append(str(e))
                    continue
                now = now_utc()
                released = RELEASE.released(meeting.day, [])
                first_fetched = first_fetched or now
                session.add(
                    PolicyStatement(
                        meeting_date=found.day,
                        title=found.title,
                        text=found.text,
                        file_type=found.file_type,
                        # 처음 받기 시작한 때보다 먼저 공개됐으면 과거 결정문이다
                        released_at=released
                        if released <= first_fetched
                        else max(released, now),
                        fetched_at=now,
                    )
                )
                session.commit()
                report.statements += 1
                if rate_decision(found.text) is None:
                    report.warnings.append(
                        f"{found.day} 결정문에서 금리 결정을 뽑지 못해 앞의 정책 방향을 유지한다"
                    )
    except (FetchError, SourceUnavailableError) as e:
        report.warnings.append(f"금통위 결정문을 받지 못했다: {e}")
