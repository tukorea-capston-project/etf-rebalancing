"""기준일마다 국면을 판단한다. 설계는 docs/macro.md 국면 판단.

국면은 사용자와 관계없이 시장에 하나다. 과거 판단(백테스트)과 운용의 판단이 같은 `judge`를 쓴다.
"""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from enum import StrEnum

from pydantic import BaseModel

from app.core.clock import KST
from app.macro.indicators import Assessment, IndicatorData, assess
from app.macro.regimes import (
    Axis,
    MacroPolicy,
    Regimes,
    judge_event,
    judge_regular,
)

# 과거를 다시 판단할 때 쓰는 판단 시각. 운용은 아침 수집이 끝난 때(08:00 이후)에 판단한다
JUDGE_TIME = time(9, 0)


class JudgeKind(StrEnum):
    REGULAR = "정기"
    EVENT = "이벤트"


class Judgement(BaseModel):
    """기준일 하나의 판단 결과. 그날 이후의 데이터는 들어 있지 않다."""

    as_of: date
    judged_at: datetime
    kind: JudgeKind
    assessment: Assessment
    before: Regimes
    after: Regimes

    @property
    def changed_axes(self) -> list[Axis]:
        """ETF를 고를 때 보는 국면이 바뀐 축. 상관 조건이 켜지거나 풀린 것도 들어간다."""
        old, new = self.before.effective(), self.after.effective()
        return [a for a in Axis if old[a] != new[a]]

    @property
    def active(self) -> bool:
        """점수를 하나라도 낼 수 있었는지."""
        return bool(self.assessment.scores)


def judge(
    data: IndicatorData,
    before: Regimes,
    as_of: date,
    judged_at: datetime,
    policy: MacroPolicy,
    *,
    regular: bool,
) -> Judgement:
    assessment = assess(data.view(as_of, judged_at), policy)
    after = (
        judge_regular(before, assessment.scores, assessment.correlations, policy)
        if regular
        else judge_event(before, assessment.scores, policy)
    )
    return Judgement(
        as_of=as_of,
        judged_at=judged_at,
        kind=JudgeKind.REGULAR if regular else JudgeKind.EVENT,
        assessment=assessment,
        before=before,
        after=after,
    )


def replay(
    data: IndicatorData, business_days: Sequence[date], policy: MacroPolicy
) -> list[Judgement]:
    """모든 축이 중립인 상태에서 시작해 영업일마다 차례로 판단한다."""
    result: list[Judgement] = []
    regimes = Regimes()
    for i, day in enumerate(business_days):
        following = (
            business_days[i + 1] if i + 1 < len(business_days) else _next_weekday(day)
        )
        found = judge(
            data,
            regimes,
            day,
            datetime.combine(following, JUDGE_TIME, KST),
            policy,
            regular=following.isocalendar()[:2] != day.isocalendar()[:2],
        )
        regimes = found.after
        result.append(found)
    return result


def _next_weekday(day: date) -> date:
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day
