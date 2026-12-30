"""국면 축과 상태, 그리고 상태가 바뀌는 규칙. 설계는 docs/macro.md 국면 축, 기준값."""

from collections.abc import Mapping
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Axis(StrEnum):
    RATE = "금리"
    US_RATE = "미국금리"
    HEDGE = "환헤지"
    RISK = "위험선호"


# 축마다 점수가 +쪽일 때와 −쪽일 때의 이름
_NAMES = {
    Axis.RATE: ("상승", "하락"),
    Axis.US_RATE: ("상승", "하락"),
    Axis.HEDGE: ("노출", "헤지"),
    Axis.RISK: ("선호", "회피"),
}


def state_name(axis: Axis, state: int) -> str:
    if state == 0:
        return "중립"
    return _NAMES[axis][0 if state > 0 else 1]


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Threshold(_Rule):
    enter: float = Field(gt=0)
    exit: float = Field(ge=0)


class MacroPolicy(_Rule):
    """거시판단 기준값(config/policy.yaml의 macro). 백테스트 결과를 보고 고치지 않는다."""

    zscore_window_weeks: int = Field(gt=1)
    change_windows_weeks: tuple[int, ...]
    z_clip: float = Field(gt=0)
    stale_days: int = Field(gt=0)  # 마지막 값이 이보다 오래됐으면 받지 못한 것으로 본다
    axis: Threshold  # 축 점수
    hedge_cost: Threshold  # 연 %p
    correlation: Threshold  # 주식·채권 상관계수
    correlation_days: int = Field(gt=2)
    event_enter: float = Field(gt=0)
    switch_lambda: float = Field(ge=0)
    tilt: float = Field(ge=0, lt=1)


class Regimes(BaseModel):
    """축마다의 상태(+1, 0, −1)와 주식·채권 상관 조건."""

    states: dict[Axis, int] = Field(default_factory=lambda: dict.fromkeys(Axis, 0))
    # 켜져 있으면 ETF를 고를 때 그 축의 "하락"을 "중립"으로 본다
    correlated: dict[Axis, bool] = Field(
        default_factory=lambda: {Axis.RATE: False, Axis.US_RATE: False}
    )

    def effective(self) -> dict[Axis, int]:
        """ETF를 고를 때 보는 국면. 이것이 바뀌면 국면 전환이다."""
        return {
            a: 0 if s < 0 and self.correlated.get(a, False) else s
            for a, s in self.states.items()
        }

    def names(self) -> dict[Axis, str]:
        return {a: state_name(a, s) for a, s in self.effective().items()}

    @classmethod
    def from_names(cls, names: Mapping[str, str]) -> "Regimes":
        """저장해 둔 이름으로 되돌린다. 이름이 없는 축은 중립이다."""
        return cls(
            states={
                a: next(
                    s for s in (0, 1, -1) if state_name(a, s) == names.get(a, "중립")
                )
                for a in Axis
            }
        )


def _step(state: int, score: float, rule: Threshold) -> int:
    if score >= rule.enter:
        return 1
    if score <= -rule.enter:
        return -1
    if (state > 0 and score <= rule.exit) or (state < 0 and score >= -rule.exit):
        return 0
    return state


def judge_regular(
    before: Regimes,
    scores: Mapping[Axis, float],
    correlations: Mapping[Axis, float],
    policy: MacroPolicy,
) -> Regimes:
    """정기 판단. 점수가 없는 축과 상관계수가 없는 조건은 그대로 둔다."""
    states = dict(before.states)
    for axis, score in scores.items():
        rule = policy.hedge_cost if axis is Axis.HEDGE else policy.axis
        states[axis] = _step(states[axis], score, rule)
    correlated = dict(before.correlated)
    for axis, value in correlations.items():
        if value > policy.correlation.enter:
            correlated[axis] = True
        elif value <= policy.correlation.exit:
            correlated[axis] = False
    return Regimes(states=states, correlated=correlated)


def judge_event(
    before: Regimes, scores: Mapping[Axis, float], policy: MacroPolicy
) -> Regimes:
    """이벤트 판단. 크게 벗어난 축만 그 방향으로 바꾸고, 중립으로 돌리지 않는다."""
    states = dict(before.states)
    for axis, score in scores.items():
        if axis is not Axis.HEDGE and abs(score) >= policy.event_enter:
            states[axis] = 1 if score > 0 else -1
    return Regimes(states=states, correlated=dict(before.correlated))
