"""비중 후처리: 최소·최대 비중과 1%p 반올림. 설계는 docs/strategy-schema.md 포트폴리오 생성 6단계."""

import math
from collections.abc import Mapping


class MaxInfeasibleError(Exception):
    """종목당 최대 비중을 넘는 몫을 받을 ETF가 없다."""


class MinInfeasibleError(Exception):
    """묶음마다 최소 비중을 주면 나눌 몫을 넘는다."""


def largest_remainder(raw: Mapping[str, float], total: int) -> dict[str, int]:
    """합계가 total인 정수로 반올림한다. 소수점 아래가 큰 것부터 1씩 더한다."""
    floors = {k: math.floor(v + 1e-9) for k, v in raw.items()}
    left = total - sum(floors.values())
    order = sorted(raw, key=lambda k: (-round(raw[k] - floors[k], 9), -raw[k], k))
    for k in order[:left]:
        floors[k] += 1
    return floors


def fit_weights(
    raw: Mapping[str, float], budget: int, *, min_pct: int, max_pct: int
) -> dict[str, int]:
    """raw의 비율을 지키며 budget(%p)을 나눈다.

    최소보다 작으면 최소로 올리고 최대보다 크면 최대로 줄인 뒤, 나머지는 원래 비율을 유지한다.
    즉 모든 ETF의 비중이 `배율 × 원래 비중`을 최소·최대로 자른 값이 되는 배율을 찾는다.
    """
    if not raw:
        if budget:
            raise MaxInfeasibleError
        return {}
    if len(raw) * min_pct > budget:
        raise MinInfeasibleError
    if len(raw) * max_pct < budget:
        raise MaxInfeasibleError

    def clipped(scale: float) -> dict[str, float]:
        return {k: min(max(scale * v, min_pct), max_pct) for k, v in raw.items()}

    low, high = 0.0, max_pct / min(raw.values())
    for _ in range(200):
        middle = (low + high) / 2
        if sum(clipped(middle).values()) < budget:
            low = middle
        else:
            high = middle
    return largest_remainder(clipped(high), budget)
