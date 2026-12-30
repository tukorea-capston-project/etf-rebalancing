"""국면 전환: 묶음별 ETF와 목표 비중을 새 국면에 맞춘다. 설계는 docs/macro.md 국면 전환.

백테스트와 운용이 같은 `apply_regimes`를 쓴다. 보유와 비용만 받아 새 목표를 돌려주고, 주문은
리밸런싱(app/portfolio/rebalance.py)이 계산한다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

import numpy as np
from pydantic import BaseModel

from app.macro.indicators import INDICATOR_AXES, IndicatorView
from app.macro.judge import JudgeKind, Judgement
from app.macro.matching import Candidate, choose_combination, regime_fit
from app.macro.regimes import Axis, MacroPolicy
from app.macro.tilt import tilt_slots
from app.portfolio.construction import dedupe_same_index
from app.portfolio.costs import CostModel
from app.portfolio.hrp import correlation
from app.portfolio.rebalance import CASH, Position
from app.portfolio.selection import Selector, Slot, target_weights
from app.strategy.schema import Group
from app.strategy.universe import Universe

START = "운용시작"


class Contribution(BaseModel):
    indicator: str
    value: float


class Crossed(BaseModel):
    """상태가 바뀐 축과 그 이유."""

    axis: Axis
    state: str
    score: float | None
    contributions: list[Contribution]  # 바뀐 방향으로 민 지표. 기여가 큰 순서


class Selection(BaseModel):
    group: Group
    before: str
    after: str
    regime_fit: float
    switch_cost: float  # 포지션 금액 대비 비율
    dropped: bool  # 지금 ETF가 선정 조건에서 떨어져 바꾼 것인지


class RegimeSwitch(BaseModel):
    as_of: date
    kind: str  # 정기 / 이벤트 / 운용시작
    regime_from: dict[Axis, str]
    regime_to: dict[Axis, str]
    crossed: list[Crossed]
    selections: list[Selection]
    kept: list[str]  # 사용자가 지정해 바꾸지 않은 ETF
    weights_from: dict[str, float]  # 현금 포함
    weights_to: dict[str, float]

    @property
    def changed(self) -> bool:
        return self.weights_from != self.weights_to


@dataclass(frozen=True)
class SwitchContext:
    selector: Selector
    universe: Universe
    view: IndicatorView
    policy: MacroPolicy
    costs: CostModel


def apply_regimes(
    context: SwitchContext,
    slots: Sequence[Slot],
    judgement: Judgement,
    positions: Mapping[str, Position],
    *,
    starting: bool = False,
) -> tuple[list[Slot], RegimeSwitch]:
    """새 국면의 목표. 운용을 시작할 때(starting)는 현금에서 사므로 교체 비용이 없다."""
    states = judgement.after.effective()
    chosen, selections = _choose_etfs(context, slots, states, positions, starting)
    tilted = tilt_slots(
        chosen, context.selector.strategy, states[Axis.RISK], context.policy.tilt
    )
    record = RegimeSwitch(
        as_of=judgement.as_of,
        kind=START if starting else JudgeKind(judgement.kind).value,
        regime_from=judgement.before.names(),
        regime_to=judgement.after.names(),
        crossed=[] if starting else _crossed(judgement),
        selections=selections,
        kept=[s.code for s in slots if s.fixed_etf and s.code],
        weights_from=with_cash(slots),
        weights_to=with_cash(tilted),
    )
    return tilted, record


def with_cash(slots: Sequence[Slot]) -> dict[str, float]:
    weights = target_weights(slots)
    cash = round(1 - sum(weights.values()), 2)
    return weights | ({CASH: cash} if cash > 0 else {})


def _crossed(judgement: Judgement) -> list[Crossed]:
    found: list[Crossed] = []
    names = judgement.after.names()
    for axis in judgement.changed_axes:
        before = judgement.before.effective()[axis]
        after = judgement.after.effective()[axis]
        direction = 1 if after > before else -1
        pushed = [
            Contribution(indicator=i, value=r.contribution)
            for i, r in judgement.assessment.readings.items()
            if axis in INDICATOR_AXES.get(i, ())
            and r.contribution is not None
            and r.contribution * direction > 0
        ]
        found.append(
            Crossed(
                axis=axis,
                state=names[axis],
                score=judgement.assessment.scores.get(axis),
                contributions=sorted(pushed, key=lambda c: -abs(c.value)),
            )
        )
    return found


def _choose_etfs(
    context: SwitchContext,
    slots: Sequence[Slot],
    states: Mapping[Axis, int],
    positions: Mapping[str, Position],
    starting: bool,
) -> tuple[list[Slot], list[Selection]]:
    selector, universe = context.selector, context.universe
    panel, t, weeks = selector.panel, universe.t, selector.selection_weeks
    open_slots = [i for i, s in enumerate(slots) if s.code and not s.fixed_etf]
    fixed = [s.code for s in slots if s.code and s.fixed_etf]
    holding = _held_by_group(context, positions, fixed)

    current: dict[int, str] = {}  # 묶음마다 지금 들고 있는 ETF
    options: dict[int, list[str]] = {}
    for i in open_slots:
        slot = slots[i]
        now = holding.get(slot.group, slot.code)
        assert now is not None
        others = [
            c
            for c in universe.candidates.get(slot.group, [])
            if c != now and c not in fixed and not panel.is_last_day(c, t)
        ]
        codes = dedupe_same_index(panel, others, t, weeks)
        # 선정 조건에서 떨어진 ETF는 후보에서 뺀다. 다른 후보가 없으면 그대로 둔다
        if now in universe or not codes:
            codes = sorted([*codes, now])
        current[i], options[i] = now, codes

    points = panel.week_points(t, weeks)
    assert points is not None
    # 상관계수를 잴 수 있는(선정 기간 내내 시세가 있는) 지정 ETF만 기준으로 쓴다
    measured = [c for c in fixed if panel.first_index(c) <= points[0]]
    codes = sorted(
        {*measured, *current.values(), *(c for o in options.values() for c in o)}
    )
    if not open_slots:
        return list(slots), []
    corr = correlation(panel.weekly_returns(codes, t, weeks))
    at = {c: k for k, c in enumerate(codes)}
    net_assets = np.nan_to_num(panel.net_assets_on(t))

    fits: dict[int, dict[str, float]] = {}
    costs: dict[int, dict[str, float]] = {}
    groups: list[list[Candidate]] = []
    for i in open_slots:
        fits[i] = regime_fit(
            panel,
            t,
            weeks,
            slots[i].group,
            options[i],
            states,
            context.view,
            context.policy.stale_days,
        )
        cost = 0.0 if starting else _switch_cost(context, current[i], positions)
        costs[i] = {c: 0.0 if c == current[i] else cost for c in options[i]}
        groups.append(
            [
                Candidate(
                    at[c],
                    c,
                    fits[i][c] - context.policy.switch_lambda * costs[i][c],
                    c != current[i],
                    float(net_assets[panel.index[c]]),
                )
                for c in options[i]
            ]
        )
    picked = choose_combination(
        corr, [at[c] for c in measured], [at[c] for c in current.values()], groups
    )

    result = list(slots)
    selections: list[Selection] = []
    for i, choice in zip(open_slots, picked, strict=True):
        before = slots[i].code
        assert before is not None
        result[i] = replace(slots[i], code=choice.code)
        selections.append(
            Selection(
                group=slots[i].group,
                before=before,
                after=choice.code,
                regime_fit=fits[i][choice.code],
                switch_cost=costs[i][choice.code],
                dropped=choice.code != before and before not in universe,
            )
        )
    return result, selections


def _held_by_group(
    context: SwitchContext, positions: Mapping[str, Position], fixed: Sequence[str]
) -> dict[Group, str]:
    """묶음마다 실제로 들고 있는 ETF. 두 ETF가 걸쳐 있으면 금액이 큰 쪽이다."""
    panel, t = context.selector.panel, context.universe.t
    found: dict[Group, tuple[float, str]] = {}
    for code, position in positions.items():
        if position.quantity <= 0 or code in fixed or code not in panel.index:
            continue
        group = context.selector.rules.classify(code, *panel.label(code, t)).group
        if group is None:
            continue
        value = (position.quantity * panel.price(code, t), code)
        if group not in found or value > found[group]:
            found[group] = value
    return {g: code for g, (_, code) in found.items()}


def _switch_cost(
    context: SwitchContext, code: str, positions: Mapping[str, Position]
) -> float:
    """지금 ETF를 팔고 다른 ETF를 살 때 드는 비용(세금 포함)의 비율."""
    costs = context.costs
    cost = costs.buy_cost(1.0, 1) - 1
    held = positions.get(code)
    if held and held.quantity > 0:
        price = context.selector.panel.price(code, context.universe.t)
        sold = costs.sell(code, price, held.quantity, held.avg_price)
        cost += 1 - sold.proceeds / (price * held.quantity)
    return cost
