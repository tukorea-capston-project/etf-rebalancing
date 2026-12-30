"""리밸런싱 계산. 설계는 docs/rebalancing.md.

백테스트와 모의·실전투자가 이 파일의 같은 함수를 쓴다. DB나 외부 API를 부르지 않고,
보유·가격·목표 비중을 받아 주문 수량만 돌려준다.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from app.portfolio.costs import CostModel
from app.strategy.schema import Band

CASH = "현금"  # 종목코드(6자리 숫자·영문)와 겹치지 않는 현금 자산의 이름
_EPS = 1e-9


class RebalanceKind(StrEnum):
    FULL = "전체"
    BAND = "밴드"
    CONTRIBUTION = "적립금매수"


@dataclass(frozen=True)
class Position:
    quantity: int
    avg_price: float = 0.0  # 매수 단가(이동평균). 매매차익 세금 계산에 쓴다


@dataclass(frozen=True)
class RebalancePlan:
    kind: RebalanceKind
    orders: dict[str, int]  # 종목코드 → 수량. 매수는 양수, 매도는 음수
    goals: dict[str, float] = field(default_factory=dict)  # 자산별 목표 금액(현금 포함)


def cash_weight(weights: Mapping[str, float]) -> float:
    return max(0.0, 1.0 - sum(weights.values()))


def distance(
    quantities: Mapping[str, int],
    cash: float,
    prices: Mapping[str, float],
    weights: Mapping[str, float],
) -> float:
    """목표와의 거리: 모든 자산(현금 포함)의 |현재 비중 − 목표 비중| 합계(%p)."""
    amounts = {c: q * prices[c] for c, q in quantities.items()}
    total = sum(amounts.values()) + cash
    if total <= 0:
        return math.inf
    gap = abs(cash / total - cash_weight(weights))
    for code in amounts.keys() | weights.keys():
        gap += abs(amounts.get(code, 0.0) / total - weights.get(code, 0.0))
    return gap * 100


# --- 목표 금액 ---------------------------------------------------------------


def _spread(
    amount: float, gaps: Mapping[str, float], weights: Mapping[str, float]
) -> dict[str, float]:
    """돈을 부족분(또는 초과분) 비율로 나누고, 다 채우고 남으면 목표 비중 비율로 나눈다."""
    total_gap = sum(gaps.values())
    if amount <= total_gap:
        return {k: amount * g / total_gap for k, g in gaps.items() if total_gap > 0}
    rest = amount - total_gap
    total_weight = sum(weights[k] for k in gaps)
    if total_weight <= 0:
        return dict(gaps)
    return {k: g + rest * weights[k] / total_weight for k, g in gaps.items()}


def breached_assets(
    amounts: Mapping[str, float], weights: Mapping[str, float], band: Band
) -> list[str]:
    """밴드를 벗어난 자산. amounts와 weights에는 현금도 들어 있어야 한다."""
    total = sum(amounts.values())
    return [
        k
        for k, w in weights.items()
        if abs(amounts[k] / total - w) > band.half_width(w) + _EPS
    ]


def band_goals(
    amounts: Mapping[str, float], weights: Mapping[str, float], breached: list[str]
) -> dict[str, float]:
    """벗어난 자산만 목표 금액으로 맞추고, 상쇄하고 남은 차액을 나머지 자산에서 조정한다."""
    total = sum(amounts.values())
    targets = {k: total * w for k, w in weights.items()}
    goals = dict(amounts)
    for k in breached:
        goals[k] = targets[k]
    left = total - sum(goals.values())  # 양수면 남은 돈, 음수면 모자란 돈
    others = [k for k in weights if k not in breached]
    if not others:
        return goals
    if left >= 0:
        gaps = {k: max(targets[k] - amounts[k], 0.0) for k in others}
        sign = 1.0
    else:
        gaps = {k: max(amounts[k] - targets[k], 0.0) for k in others}
        sign = -1.0
    for k, v in _spread(abs(left), gaps, weights).items():
        goals[k] += sign * v
    return goals


def contribution_goals(
    amounts: Mapping[str, float], weights: Mapping[str, float], contribution: float
) -> dict[str, float]:
    """적립금을 부족한 자산부터 나눈다. amounts의 현금에는 적립금이 이미 들어 있다."""
    total = sum(amounts.values())
    before = {**amounts, CASH: amounts[CASH] - contribution}
    gaps = {k: max(total * w - before[k], 0.0) for k, w in weights.items()}
    goals = dict(before)
    for k, v in _spread(contribution, gaps, weights).items():
        goals[k] += v
    return goals


# --- 주문 수량 ---------------------------------------------------------------


def _cash_after(
    orders: Mapping[str, int],
    positions: Mapping[str, Position],
    cash: float,
    prices: Mapping[str, float],
    costs: CostModel,
) -> float:
    for code, qty in orders.items():
        if qty > 0:
            cash -= costs.buy_cost(prices[code], qty)
        elif qty < 0:
            avg = positions[code].avg_price
            cash += costs.sell(code, prices[code], -qty, avg).proceeds
    return cash


def _apply(
    positions: Mapping[str, Position], orders: Mapping[str, int]
) -> dict[str, int]:
    quantities = {c: p.quantity for c, p in positions.items()}
    for code, qty in orders.items():
        quantities[code] = quantities.get(code, 0) + qty
    return quantities


def shrink_buys(
    orders: Mapping[str, int],
    positions: Mapping[str, Position],
    cash: float,
    prices: Mapping[str, float],
    weights: Mapping[str, float],
    costs: CostModel,
) -> dict[str, int]:
    """자금 확인: 돈이 모자라면 거리가 가장 적게 늘어나는 매수부터 1주씩 줄인다.

    계산할 때와, 체결 가격이 계산일 종가와 달라졌을 때 함께 쓴다.
    """
    result = dict(orders)
    left = _cash_after(result, positions, cash, prices, costs)
    quantities = _apply(positions, result)
    while left < -_EPS:
        best: tuple[float, str] | None = None
        for code, qty in result.items():
            if qty <= 0:
                continue
            refund = costs.buy_cost(prices[code], 1)
            trial = {**quantities, code: quantities[code] - 1}
            key = (distance(trial, left + refund, prices, weights), code)
            if best is None or key < best:
                best = key
        if best is None:  # 줄일 매수가 없다
            break
        code = best[1]
        result[code] -= 1
        quantities[code] -= 1
        left += costs.buy_cost(prices[code], 1)
    return {c: q for c, q in result.items() if q != 0}


def order_quantities(
    goals: Mapping[str, float],
    positions: Mapping[str, Position],
    cash: float,
    prices: Mapping[str, float],
    weights: Mapping[str, float],
    costs: CostModel,
    *,
    allow_sell: bool = True,
) -> dict[str, int]:
    """목표 금액을 1주 단위 주문으로 바꾼다."""
    orders: dict[str, int] = {}
    for code in sorted(goals.keys() | positions.keys()):
        if code == CASH:
            continue
        held = positions[code].quantity if code in positions else 0
        # 보유 수량 × 가격이 그대로 목표인 경우, 소수 오차로 1주가 줄지 않게 한다
        target = math.floor(goals.get(code, 0.0) / prices[code] + _EPS)
        diff = target - held
        if diff > 0 or (diff < 0 and allow_sell):
            orders[code] = diff

    left = _cash_after(orders, positions, cash, prices, costs)
    quantities = _apply(positions, orders)
    current = distance(quantities, left, prices, weights)
    while True:
        best: tuple[float, str] | None = None
        for code, weight in weights.items():
            cost = costs.buy_cost(prices[code], 1)
            # 이번에 파는 ETF를 도로 사면 매도가 줄 뿐이라, 파는 ETF도 후보로 둔다
            if weight <= 0 or cost > left:
                continue
            trial = {**quantities, code: quantities.get(code, 0) + 1}
            key = (distance(trial, left - cost, prices, weights), code)
            if best is None or key < best:
                best = key
        if best is None or best[0] >= current - _EPS:
            break
        current, code = best
        orders[code] = orders.get(code, 0) + 1
        quantities[code] = quantities.get(code, 0) + 1
        # 매도를 1주 줄인 경우가 있어 비용을 더하지 않고 처음부터 다시 센다
        left = _cash_after(orders, positions, cash, prices, costs)
        current = distance(quantities, left, prices, weights)

    return shrink_buys(orders, positions, cash, prices, weights, costs)


# --- 진입점 ------------------------------------------------------------------


def plan_rebalance(
    *,
    positions: Mapping[str, Position],
    cash: float,
    prices: Mapping[str, float],
    weights: Mapping[str, float],
    costs: CostModel,
    full: bool = False,
    band: Band | None = None,
    contribution: float = 0.0,
) -> RebalancePlan | None:
    """그날 해당하는 종류 중 가장 넓은 것 하나만 계산한다(전체 > 밴드 > 적립금 매수).

    - full: 전체 리밸런싱을 하는 날인지
    - band: 밴드 확인일이면 밴드 폭. 벗어난 자산이 없으면 적립금 매수로 넘어간다
    - contribution: 적립일이면 적립금. cash에 이미 더해져 있어야 한다
    주문이 하나도 없으면 None을 돌려준다.
    """
    held = {c: p for c, p in positions.items() if p.quantity > 0}
    targets = {c: weights.get(c, 0.0) for c in {**weights, **held}}
    targets[CASH] = cash_weight(weights)
    amounts = {
        c: (held[c].quantity * prices[c] if c in held else 0.0)
        for c in targets
        if c != CASH
    }
    amounts[CASH] = cash
    total = sum(amounts.values())
    if total <= 0:
        return None

    allow_sell = True
    if full:
        kind = RebalanceKind.FULL
        goals = {k: total * w for k, w in targets.items()}
    elif band and (breached := breached_assets(amounts, targets, band)):
        kind = RebalanceKind.BAND
        goals = band_goals(amounts, targets, breached)
    elif contribution > 0:
        kind = RebalanceKind.CONTRIBUTION
        goals = contribution_goals(amounts, targets, contribution)
        allow_sell = False
    else:
        return None

    orders = order_quantities(
        goals, held, cash, prices, weights, costs, allow_sell=allow_sell
    )
    return RebalancePlan(kind, orders, goals) if orders else None
