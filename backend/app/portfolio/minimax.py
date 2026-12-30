"""묶음마다 대표 ETF 하나를 고르는 정확 탐색. 설계는 docs/strategy-schema.md 종목 선택 탐색.

목표: 대표끼리 최대 상관계수 최소
동점: 평균 상관계수가 작은 조합 → 순자산총액 합계가 큰 조합 → 종목코드 순
"""

from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from app.market_data.panel import Matrix

_TIE = 1e-12  # 이보다 작은 차이는 같은 값으로 본다


def select_representatives(
    corr: Matrix,
    fixed: Sequence[int],
    groups: Sequence[Sequence[int]],
    net_assets: Sequence[float],
    codes: Sequence[str],
) -> list[int]:
    """묶음 순서대로 고른 후보의 번호를 돌려준다. 번호는 corr의 행 번호다."""
    n_groups = len(groups)
    if n_groups == 0:
        return []
    cand: list[NDArray[np.intp]] = [np.array(g, dtype=np.intp) for g in groups]
    # 묶음 두 개에서 하나씩 고를 때 나올 수 있는 가장 작은 상관계수(하한 계산용)
    low = np.zeros((n_groups, n_groups))
    for g in range(n_groups):
        for h in range(g + 1, n_groups):
            low[g, h] = low[h, g] = corr[np.ix_(cand[g], cand[h])].min()

    base = list(fixed)
    pairs = corr[np.ix_(base, base)][np.triu_indices(len(base), 1)]
    start_max = float(pairs.max()) if len(pairs) else -1.0

    best_key: tuple[float, float, float, tuple[str, ...]] | None = None
    best: list[int] = []

    def better(key: tuple[float, float, float, tuple[str, ...]]) -> bool:
        if best_key is None:
            return True
        for new, old in zip(key[:3], best_key[:3], strict=True):
            if abs(new - old) > _TIE * max(1.0, abs(old)):
                return new < old
        return key[3] < best_key[3]

    def pruned(low_max: float, low_sum: float) -> bool:
        """이 가지에서 나올 수 있는 가장 좋은 값도 이미 찾은 것보다 나쁜지."""
        if best_key is None:
            return False
        if low_max > best_key[0] + _TIE:
            return True
        return low_max > best_key[0] - _TIE and low_sum > best_key[1] + _TIE * max(
            1.0, abs(best_key[1])
        )

    def search(
        picked: dict[int, int],
        cur_max: float,
        cur_sum: float,
        maxes: dict[int, Matrix],
        sums: dict[int, Matrix],
    ) -> None:
        nonlocal best_key, best
        if not maxes:
            chosen = [picked[g] for g in range(n_groups)]
            key = (
                cur_max,
                cur_sum,  # 조합의 크기가 같으므로 합계 순서와 평균 순서가 같다
                -float(sum(net_assets[i] for i in chosen)),
                tuple(codes[i] for i in chosen),
            )
            if better(key):
                best_key, best = key, chosen
            return

        rest = list(maxes)
        # 남은 묶음 중 고를 것이 가장 적은 묶음부터 정한다
        limit = np.inf if best_key is None else best_key[0] + _TIE
        g = min(rest, key=lambda x: (int((maxes[x] <= limit).sum()), x))
        others = [h for h in rest if h != g]
        order = np.lexsort((sums[g], maxes[g]))
        for k in order:
            i = int(cand[g][k])
            new_max = max(cur_max, float(maxes[g][k]))
            new_sum = cur_sum + float(sums[g][k])
            next_maxes = {h: np.maximum(maxes[h], corr[i, cand[h]]) for h in others}
            next_sums = {h: sums[h] + corr[i, cand[h]] for h in others}
            low_max, low_sum = new_max, new_sum
            for a, h in enumerate(others):
                low_max = max(low_max, float(next_maxes[h].min()))
                low_sum += float(next_sums[h].min())
                for m in others[a + 1 :]:
                    low_max = max(low_max, float(low[h, m]))
                    low_sum += float(low[h, m])
            if pruned(low_max, low_sum):
                continue
            search({**picked, g: i}, new_max, new_sum, next_maxes, next_sums)

    first_max = {
        g: corr[np.ix_(cand[g], base)].max(axis=1)
        if base
        else np.full(len(cand[g]), -1.0)
        for g in range(n_groups)
    }
    first_sum = {
        g: corr[np.ix_(cand[g], base)].sum(axis=1) if base else np.zeros(len(cand[g]))
        for g in range(n_groups)
    }
    search({}, start_max, float(pairs.sum()), first_max, first_sum)
    return best
