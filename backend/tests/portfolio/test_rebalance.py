"""리밸런싱 계산 테스트. 예시 숫자는 docs/rebalancing.md에서 가져왔다."""

import random

import pytest

from app.portfolio.costs import CostModel
from app.portfolio.rebalance import (
    CASH,
    Position,
    RebalanceKind,
    band_goals,
    breached_assets,
    contribution_goals,
    distance,
    order_quantities,
    plan_rebalance,
    shrink_buys,
)
from app.strategy.schema import Band

FREE = CostModel(fee_rate=0, slippage=0)
COSTS = CostModel(fee_rate=0.00015, slippage=0.001)
BAND = Band(abs=0.05, rel=0.25)


def test_문서_예시_밴드를_벗어난_A만_맞추고_남은_돈으로_부족분을_채운다() -> None:
    weights = {"A": 0.4, "B": 0.3, "C": 0.2, CASH: 0.1}
    amounts = {"A": 47.0, "B": 26.0, "C": 18.0, CASH: 9.0}

    breached = breached_assets(amounts, weights, BAND)

    assert breached == ["A"]
    assert band_goals(amounts, weights, breached) == pytest.approx(
        {"A": 40, "B": 30, "C": 20, CASH: 10}
    )


def test_위아래로_벗어난_자산끼리_먼저_상쇄한다() -> None:
    weights = {"A": 0.4, "B": 0.4, CASH: 0.2}
    amounts = {"A": 50.0, "B": 32.0, CASH: 18.0}

    goals = band_goals(amounts, weights, breached_assets(amounts, weights, BAND))

    # A에서 나온 10 중 8은 B로, 남은 2만 현금으로 간다
    assert goals == pytest.approx({"A": 40, "B": 40, CASH: 20})


def test_부족분을_살_돈은_초과_자산에서_초과분_비율대로_판다() -> None:
    weights = {"A": 0.3, "B": 0.35, "C": 0.35, CASH: 0.0}
    amounts = {"A": 24.0, "B": 39.0, "C": 37.0, CASH: 0.0}

    goals = band_goals(amounts, weights, breached_assets(amounts, weights, BAND))

    assert goals == pytest.approx({"A": 30, "B": 35, "C": 35, CASH: 0})


def test_적립금은_부족분_비율대로_나누고_매도하지_않는다() -> None:
    weights = {"A": 0.5, "B": 0.5, CASH: 0.0}
    amounts = {"A": 60.0, "B": 30.0, CASH: 10.0}  # 현금 10이 적립금

    assert contribution_goals(amounts, weights, 10) == pytest.approx(
        {"A": 60, "B": 40, CASH: 0}
    )


def test_적립금이_부족분보다_크면_남은_돈은_목표_비중으로_나눈다() -> None:
    weights = {"A": 0.5, "B": 0.5, CASH: 0.0}
    amounts = {"A": 50.0, "B": 48.0, CASH: 100.0}

    assert contribution_goals(amounts, weights, 100) == pytest.approx(
        {"A": 99, "B": 99, CASH: 0}
    )


def test_문서_예시_남은_현금으로_거리가_가장_많이_줄어드는_A를_한_주_산다() -> None:
    prices = {"A": 300_000.0, "B": 70_000.0}
    weights = {"A": 0.5, "B": 0.4}
    goals = {"A": 5_000_000.0, "B": 4_000_000.0, CASH: 1_000_000.0}

    # 내림 결과(16주, 57주)의 거리는 문서의 4.2다
    assert distance({"A": 16, "B": 57}, 1_210_000, prices, weights) == pytest.approx(
        4.2
    )
    assert distance({"A": 17, "B": 57}, 910_000, prices, weights) == pytest.approx(2.0)
    assert distance({"A": 16, "B": 58}, 1_140_000, prices, weights) == pytest.approx(
        4.0
    )
    assert distance({"A": 17, "B": 58}, 840_000, prices, weights) == pytest.approx(3.2)

    orders = order_quantities(goals, {}, 10_000_000, prices, weights, FREE)

    assert orders == {"A": 17, "B": 57}


def test_비용_때문에_돈이_모자라면_매수를_줄인다() -> None:
    plan = plan_rebalance(
        positions={},
        cash=1_000_000,
        prices={"A": 10_000, "B": 10_000},
        weights={"A": 0.5, "B": 0.5},
        costs=COSTS,
        full=True,
    )

    assert plan is not None
    # 100주를 사면 1,001,150원이 들어 1주를 줄인다
    assert sum(plan.orders.values()) == 99


def test_목표에_없는_ETF는_모두_팔고_매도금으로_산다() -> None:
    plan = plan_rebalance(
        positions={"A": Position(100, 10_000)},
        cash=0,
        prices={"A": 10_000, "B": 5_000},
        weights={"B": 1.0},
        costs=FREE,
        full=True,
    )

    assert plan is not None
    assert plan.orders == {"A": -100, "B": 200}


def test_이익이_난_기타_ETF를_팔면_세금만큼_덜_산다() -> None:
    def bought(costs: CostModel) -> int:
        plan = plan_rebalance(
            positions={"A": Position(100, 5_000)},
            cash=0,
            prices={"A": 10_000, "B": 1_000},
            weights={"B": 1.0},
            costs=costs,
            full=True,
        )
        assert plan is not None
        return plan.orders["B"]

    # 이익 50만 원 × 15.4% = 7만 7천 원
    assert bought(FREE) == 923
    assert bought(CostModel(0, 0, tax_free_codes={"A"})) == 1000


def test_같은_날_겹치면_가장_넓은_종류_하나만_계산한다() -> None:
    def kind(amount_a: int, *, full: bool = False) -> RebalanceKind | None:
        plan = plan_rebalance(
            positions={"A": Position(amount_a), "B": Position(500 - amount_a)},
            cash=100_000,
            prices={"A": 1_000, "B": 1_000},
            weights={"A": 0.5, "B": 0.4},
            costs=FREE,
            full=full,
            band=Band(abs=0.05, rel=1),
            contribution=100_000,
        )
        return plan.kind if plan else None

    assert kind(400, full=True) is RebalanceKind.FULL
    assert kind(400) is RebalanceKind.BAND
    # 밴드 안이면 적립금 매수로 넘어간다
    plan = plan_rebalance(
        positions={"A": Position(270), "B": Position(230)},
        cash=100_000,
        prices={"A": 1_000, "B": 1_000},
        weights={"A": 0.5, "B": 0.5},
        costs=FREE,
        band=Band(abs=0.2, rel=1),
        contribution=100_000,
    )
    # 현금 목표가 0%라 남은 현금(적립금)이 밴드를 벗어난 것으로 잡힌다(문서 규칙)
    assert plan is not None and plan.kind is RebalanceKind.BAND


def test_적립금_매수는_팔지_않는다() -> None:
    plan = plan_rebalance(
        positions={"A": Position(80), "B": Position(10)},
        cash=10_000,
        prices={"A": 1_000, "B": 1_000},
        weights={"A": 0.5, "B": 0.5},
        costs=FREE,
        contribution=10_000,
    )

    assert plan is not None and plan.kind is RebalanceKind.CONTRIBUTION
    assert plan.orders == {"B": 10}


def test_이미_목표대로면_주문이_없다() -> None:
    assert (
        plan_rebalance(
            positions={"A": Position(50), "B": Position(50)},
            cash=0,
            prices={"A": 1_000, "B": 1_000},
            weights={"A": 0.5, "B": 0.5},
            costs=COSTS,
            full=True,
        )
        is None
    )


def test_체결_가격이_오르면_매수를_줄여_돈_안에서_산다() -> None:
    orders = shrink_buys(
        {"A": 50, "B": 50},
        {},
        100_000,
        {"A": 1_100, "B": 1_000},
        {"A": 0.5, "B": 0.5},
        COSTS,
    )

    spent = COSTS.buy_cost(1_100, orders["A"]) + COSTS.buy_cost(1_000, orders["B"])
    assert spent <= 100_000 < spent + COSTS.buy_cost(1_100, 1)


def test_무작위_상황에서_돈을_넘겨_쓰거나_없는_주식을_팔지_않는다() -> None:
    rng = random.Random(7)
    for _ in range(300):
        codes = [f"E{i}" for i in range(rng.randint(1, 8))]
        prices = {c: float(rng.randint(500, 300_000)) for c in codes}
        raw = [rng.random() for _ in range(len(codes) + 1)]
        weights = {c: r / sum(raw) for c, r in zip(codes, raw, strict=False)}
        positions = {
            c: Position(rng.randint(0, 200), prices[c] * rng.uniform(0.5, 1.5))
            for c in codes
        }
        cash = float(rng.randint(0, 5_000_000))
        before = {c: p.quantity for c, p in positions.items()}
        plan = plan_rebalance(
            positions=positions,
            cash=cash,
            prices=prices,
            weights=weights,
            costs=COSTS,
            full=True,
        )
        if plan is None:
            continue
        left = cash
        after = dict(before)
        for code, qty in plan.orders.items():
            after[code] += qty
            if qty > 0:
                left -= COSTS.buy_cost(prices[code], qty)
            else:
                left += COSTS.sell(
                    code, prices[code], -qty, positions[code].avg_price
                ).proceeds
        assert left >= -1e-6
        assert all(q >= 0 for q in after.values())
        # 1주 단위라 완전히 같아지지는 않지만, 하기 전보다 목표에 가까워져야 한다
        assert (
            distance(after, left, prices, weights)
            <= distance(before, cash, prices, weights) + 1
        )
