"""국면 상태가 바뀌는 규칙과 축 점수. 규칙은 docs/macro.md."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from itertools import pairwise

import numpy as np
import pytest

from app.core.clock import KST
from app.macro.indicators import IndicatorData, RawSeries, assess
from app.macro.judge import JudgeKind, judge, replay
from app.macro.regimes import Axis, Regimes, judge_event, judge_regular
from app.strategy.config import load_policy
from tests.macro.fakes import LAST, make_data
from tests.synthetic import business_days

POLICY = load_policy().macro
FRIDAY = date(2024, 12, 27)
MORNING = datetime(2024, 12, 30, 9, tzinfo=KST)


def regular(score: float, before: Regimes | None = None) -> int:
    return judge_regular(before or Regimes(), {Axis.RATE: score}, {}, POLICY).states[
        Axis.RATE
    ]


def at(state: int) -> Regimes:
    return Regimes(states=dict.fromkeys(Axis, 0) | {Axis.RATE: state})


@pytest.mark.parametrize(
    ("before", "score", "after"),
    [
        (0, 0.99, 0),
        (0, 1.0, 1),
        (0, -1.0, -1),
        (1, 0.1, 1),  # 복귀 기준(0)에 닿기 전에는 유지한다
        (1, 0.0, 0),
        (1, -0.9, 0),
        (1, -1.0, -1),  # 반대쪽 진입 기준을 넘으면 중립을 거치지 않는다
        (-1, -0.1, -1),
        (-1, 0.0, 0),
    ],
)
def test_진입과_복귀_기준이_다르다(before: int, score: float, after: int) -> None:
    assert regular(score, at(before)) == after


def test_이벤트는_크게_벗어났을_때만_바꾸고_중립으로_돌리지_않는다() -> None:
    def event(state: int, score: float, axis: Axis = Axis.RATE) -> int:
        before = Regimes(states=dict.fromkeys(Axis, 0) | {axis: state})
        return judge_event(before, {axis: score}, POLICY).states[axis]

    assert event(0, 1.9) == 0 and event(0, 2.0) == 1 and event(1, -2.5) == -1
    assert event(1, 0.0) == 1
    assert event(0, 5.0, Axis.HEDGE) == 0  # 환헤지 축은 이벤트로 판단하지 않는다


def test_상관_조건은_하락만_중립으로_보게_하고_축_상태는_그대로다() -> None:
    before = at(-1)
    on = judge_regular(before, {}, {Axis.RATE: 0.13}, POLICY)
    assert on.states[Axis.RATE] == -1 and on.effective()[Axis.RATE] == 0
    kept = judge_regular(on, {}, {Axis.RATE: 0.05}, POLICY)
    assert kept.correlated[Axis.RATE]
    off = judge_regular(kept, {}, {Axis.RATE: 0.0}, POLICY)
    assert off.effective()[Axis.RATE] == -1
    rising = Regimes(states=at(1).states, correlated={Axis.RATE: True})
    assert rising.effective()[Axis.RATE] == 1


def test_점수가_없는_축은_지금_국면을_유지한다() -> None:
    assert judge_regular(at(1), {}, {}, POLICY).states[Axis.RATE] == 1


def test_금리가_크게_오르면_금리_축_점수가_오른다() -> None:
    since = FRIDAY - timedelta(days=20)
    calm = assess(make_data().view(FRIDAY, MORNING), POLICY)
    up = assess(
        make_data(shift={"ktb10y": (since, 1.0), "us10y": (since, 1.0)}).view(
            FRIDAY, MORNING
        ),
        POLICY,
    )
    assert up.scores[Axis.RATE] > max(calm.scores[Axis.RATE], 1.0)
    assert up.readings["ktb_yield_change"].z == pytest.approx(3, abs=1.0)


def test_판단_시각_뒤에_발표된_값과_기준일_뒤의_값은_읽지_않는다() -> None:
    data = make_data()
    before = assess(data.view(FRIDAY, MORNING), POLICY)
    changed = dict(data.series)
    for name, raw in data.series.items():
        values = raw.values.copy()
        late = (raw.periods > FRIDAY.toordinal()) | (
            raw.released >= MORNING.timestamp()
        )
        values[late] *= 100
        changed[name] = replace(raw, values=values)
    assert assess(IndicatorData(changed).view(FRIDAY, MORNING), POLICY) == before

    # 기준일의 값이라도 판단 뒤에 발표됐으면 그 앞날의 값을 쓴다
    raw = data.series["vkospi"]
    late = raw.released.copy()
    late[raw.periods == FRIDAY.toordinal()] = MORNING.timestamp()
    changed = {**data.series, "vkospi": replace(raw, released=late)}
    found = assess(IndicatorData(changed).view(FRIDAY, MORNING), POLICY)
    assert found.readings["vkospi"].period == FRIDAY - timedelta(days=1)


def test_받지_못한_지표는_빼고_판단하고_기록한다() -> None:
    found = assess(make_data(without=("vkospi",)).view(FRIDAY, MORNING), POLICY)
    assert "vkospi" in found.missing and "vkospi" not in found.readings
    assert Axis.RISK in found.scores

    # 오래 끊긴 지표도 받지 못한 것으로 본다
    data = make_data()
    raw = data.series["vkospi"]
    keep = raw.periods <= FRIDAY.toordinal() - POLICY.stale_days - 1
    cut = RawSeries(raw.periods[keep], raw.values[keep], raw.released[keep])
    stale = IndicatorData({**data.series, "vkospi": cut})
    assert "vkospi" in assess(stale.view(FRIDAY, MORNING), POLICY).missing


def test_기준_기간을_채우지_못한_지표는_쓰지_않는다() -> None:
    data = make_data()
    raw = data.series["vkospi"]
    keep = raw.periods > FRIDAY.toordinal() - 7 * 200
    short = RawSeries(raw.periods[keep], raw.values[keep], raw.released[keep])
    found = assess(
        IndicatorData({**data.series, "vkospi": short}).view(FRIDAY, MORNING), POLICY
    )
    assert "vkospi" in found.missing


def test_환헤지_비용은_두_금리가_모두_있는_날로_계산한다() -> None:
    data = make_data()
    raw = data.series["cd91"]
    keep = raw.periods < FRIDAY.toordinal()  # CD금리는 하루 늦게 공개된다
    lagged = RawSeries(raw.periods[keep], raw.values[keep], raw.released[keep])
    view = IndicatorData({**data.series, "cd91": lagged}).view(FRIDAY, MORNING)
    found = assess(view, POLICY)
    us = data.series["us3m"]
    day = FRIDAY - timedelta(days=1)
    expected = us.values[us.periods == day.toordinal()][0] - lagged.values[-1]
    assert found.scores[Axis.HEDGE] == pytest.approx(expected)
    assert found.readings["hedge_cost"].period == day


def test_주_마지막_영업일만_정기_판단이고_차례대로_이어진다() -> None:
    data = make_data()
    days = business_days(date(2024, 11, 1), LAST)
    path = replay(data, days, POLICY)
    for found in path[:-1]:
        is_friday = found.as_of.weekday() == 4
        assert found.kind == (JudgeKind.REGULAR if is_friday else JudgeKind.EVENT)
    assert all(a.after == b.before for a, b in pairwise(path))
    # 하루만 따로 판단해도 결과가 같다
    one = path[10]
    again = judge(
        data,
        one.before,
        one.as_of,
        one.judged_at,
        POLICY,
        regular=one.kind is JudgeKind.REGULAR,
    )
    assert again == one


def test_금융난류는_그_주를_뺀_평균과_공분산으로_잰다() -> None:
    from app.macro.indicators import _turbulence

    rng = np.random.default_rng(0)
    window = 60
    levels = [100 + rng.normal(0, 1, window * 2 + 1).cumsum() for _ in range(5)]
    found = _turbulence(levels, window)
    changes = [levels[0][1:] / levels[0][:-1] - 1, -np.diff(levels[1])]
    changes += [s[1:] / s[:-1] - 1 for s in levels[2:4]] + [-np.diff(levels[4])]
    returns = np.column_stack(changes)
    past, now = returns[-window - 1 : -1], returns[-1]
    gap = now - past.mean(axis=0)
    expected = gap @ np.linalg.inv(np.cov(past, rowvar=False)) @ gap
    assert found[-1] == pytest.approx(expected)
