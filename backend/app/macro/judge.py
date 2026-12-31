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
    return _decide(assessment, before, as_of, judged_at, policy, regular=regular)


def _decide(
    assessment: Assessment,
    before: Regimes,
    as_of: date,
    judged_at: datetime,
    policy: MacroPolicy,
    *,
    regular: bool,
) -> Judgement:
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


def _following(days: Sequence[date]) -> list[date]:
    """영업일마다의 다음 영업일. 마지막 날은 다음 평일로 본다."""
    return [*days[1:], _next_weekday(days[-1])] if days else []


def assess_days(
    data: IndicatorData, business_days: Sequence[date], policy: MacroPolicy
) -> list[Assessment]:
    """영업일마다의 축 점수. 점수는 진입·복귀 기준이나 앞날의 국면과 관계없다."""
    return [
        assess(data.view(day, datetime.combine(following, JUDGE_TIME, KST)), policy)
        for day, following in zip(business_days, _following(business_days), strict=True)
    ]


def replay(
    data: IndicatorData,
    business_days: Sequence[date],
    policy: MacroPolicy,
    assessments: Sequence[Assessment] | None = None,
) -> list[Judgement]:
    """모든 축이 중립인 상태에서 시작해 영업일마다 차례로 판단한다.

    이미 계산한 축 점수(`assess_days`)가 있으면 넘겨 다시 계산하지 않는다.
    """
    scores = assessments or assess_days(data, business_days, policy)
    result: list[Judgement] = []
    regimes = Regimes()
    for day, following, assessment in zip(
        business_days, _following(business_days), scores, strict=True
    ):
        found = _decide(
            assessment,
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
