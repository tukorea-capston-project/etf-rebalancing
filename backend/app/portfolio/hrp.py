"""HRP(계층적 위험 균형) 비중. López de Prado(2016), "Building Diversified Portfolios that
Outperform Out-of-Sample"의 세 단계(묶기 → 줄 세우기 → 반씩 나누기)를 그대로 따른다.
"""

import numpy as np

from app.market_data.panel import Matrix


def correlation(returns: Matrix) -> Matrix:
    """상관계수 행렬. 값이 전혀 움직이지 않은 ETF는 다른 ETF와의 상관을 0으로 본다."""
    centered = returns - returns.mean(axis=0)
    norm = np.sqrt((centered**2).sum(axis=0))
    safe = np.where(norm > 0, norm, 1.0)
    corr = np.clip((centered.T @ centered) / np.outer(safe, safe), -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)
    return corr


def _leaf_order(corr: Matrix) -> list[int]:
    """비슷하게 움직이는 ETF끼리 이웃하도록 줄 세운다(단일 연결 군집)."""
    distance = np.sqrt((1 - corr) / 2)
    # 두 ETF가 "나머지 모두와의 거리"까지 비슷한지 본다(논문의 거리의 거리)
    diff = distance[:, None, :] - distance[None, :, :]
    gap = np.sqrt((diff**2).sum(axis=2))
    # 군집 번호 → 그 안의 ETF(왼쪽부터). 새 군집은 뒤 번호를 받는다.
    clusters: dict[int, list[int]] = {i: [i] for i in range(len(corr))}
    next_id = len(corr)
    while len(clusters) > 1:
        ids = sorted(clusters)
        _, a, b = min(
            (float(gap[np.ix_(clusters[a], clusters[b])].min()), a, b)
            for i, a in enumerate(ids)
            for b in ids[i + 1 :]
        )
        clusters[next_id] = clusters.pop(a) + clusters.pop(b)
        next_id += 1
    return next(iter(clusters.values()))


def hrp_weights(returns: Matrix) -> Matrix:
    """주간 수익률(주 × 종목)로 비중을 계산한다. 합계는 1이다."""
    n = returns.shape[1]
    if n == 1:
        return np.ones(1)
    corr = correlation(returns)
    std = returns.std(axis=0, ddof=1)
    # 분산이 0이면 역수를 구할 수 없어 아주 작은 값으로 둔다
    std = np.maximum(std, 1e-8)
    cov = corr * np.outer(std, std)

    def cluster_variance(items: list[int]) -> float:
        sub = cov[np.ix_(items, items)]
        inverse = 1 / np.diag(sub)
        w = inverse / inverse.sum()
        return float(w @ sub @ w)

    weights = np.ones(n)
    stack = [_leaf_order(corr)]
    while stack:
        items = stack.pop()
        if len(items) < 2:
            continue
        half = len(items) // 2
        left, right = items[:half], items[half:]
        var_left, var_right = cluster_variance(left), cluster_variance(right)
        share = 1 - var_left / (var_left + var_right)  # 덜 출렁이는 쪽에 더 준다
        weights[left] *= share
        weights[right] *= 1 - share
        stack += [left, right]
    return weights / weights.sum()
