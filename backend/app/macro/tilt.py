"""위험자산 비중 기울이기. 설계는 docs/macro.md 위험자산 비중 기울이기.

항상 시작 비중에서 계산한다. 이전 목표 비중에 거듭 적용하지 않아, 위험선호 축이 중립으로 돌아오면
정확히 원래 비중으로 돌아간다.
"""

from collections.abc import Sequence
from dataclasses import replace

from app.portfolio.selection import Slot
from app.portfolio.weights import fit_weights
from app.strategy.schema import (
    RISK_ASSET_CLASSES,
    AssetClass,
    HoldingSource,
    SlotSource,
    Strategy,
    to_percent,
)

SAFE_ASSET_CLASSES = frozenset({AssetClass.BOND, AssetClass.CASH_LIKE})


def tilt_slots(
    slots: Sequence[Slot], strategy: Strategy, risk_state: int, size: float
) -> list[Slot]:
    """회피(−1)면 위험자산에서 안전자산으로, 선호(+1)면 반대로 옮긴 비중."""
    base = [replace(s, pct=s.start_pct) for s in slots]
    if risk_state == 0:
        return base
    limits = strategy.rules.limits
    low = to_percent(limits.min_weight_per_etf)
    high = to_percent(limits.max_weight_per_etf)

    user_classes = {a.asset_class for a in strategy.asset_classes}
    movable = [
        i
        for i, s in enumerate(base)
        if s.source not in (HoldingSource.USER_WEIGHT, HoldingSource.GROUP_WEIGHT)
        and s.group.asset_class not in user_classes
    ]
    risky = [i for i in movable if base[i].group.asset_class in RISK_ASSET_CLASSES]
    safe = [i for i in movable if base[i].group.asset_class in SAFE_ASSET_CLASSES]
    cash_is_free = strategy.cash.source not in (SlotSource.USER, SlotSource.ANSWER)
    cash = 100 - sum(s.start_pct for s in base) if cash_is_free else 0

    def total(side: list[int]) -> int:
        return sum(base[i].start_pct for i in side)

    if risk_state < 0:
        giving, receiving, from_cash = risky, safe, 0
        amount = round(total(risky) * size)
        if not receiving and not cash_is_free:
            return base
    else:
        giving, receiving = safe, risky
        amount = round((total(safe) + cash) * size)
        from_cash = min(cash, amount)
        if safe and total(safe) + cash:
            from_cash = round(amount * cash / (total(safe) + cash))
        if not receiving:
            return base

    # 줄이는 ETF는 최소 비중까지, 늘리는 ETF는 최대 비중까지만 움직인다
    from_etfs = min(amount - from_cash, total(giving) - low * len(giving))
    room = high * len(receiving) - total(receiving)
    if not cash_is_free and from_etfs > room:
        from_etfs = room  # 넘치는 몫을 현금으로 보낼 수 없다
    if from_etfs + from_cash <= 0:
        return base
    to_etfs = min(from_etfs + from_cash, room)

    for side, budget in (
        (giving, total(giving) - from_etfs),
        (receiving, total(receiving) + to_etfs),
    ):
        if not side:
            continue
        fitted = fit_weights(
            {str(i): float(base[i].start_pct) for i in side},
            budget,
            min_pct=low,
            max_pct=high,
        )
        for i in side:
            base[i] = replace(base[i], pct=fitted[str(i)])
    return base
