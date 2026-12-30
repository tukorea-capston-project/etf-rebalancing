"""국면에 맞는 ETF 고르기(속성 매칭). 설계는 docs/macro.md ETF 속성, 속성 매칭 점수.

속성은 종목명이 아니라 시세로 잰 민감도다. 조합 탐색은 docs/strategy-schema.md 종목 선택 탐색.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

import numpy as np

from app.macro.indicators import Array, IndicatorView
from app.macro.regimes import Axis
from app.market_data.panel import Matrix, PricePanel
from app.strategy.schema import AssetClass, Group, Region

_SIGNIFICANT = 1.96  # 5% 유의수준


def axes_for(group: Group) -> list[Axis]:
    """그 묶음 안의 ETF가 실제로 갈리는 축."""
    axes: list[Axis] = []
    overseas = group.region is not Region.KOREA
    match group.asset_class:
        case AssetClass.BOND:
            axes = [Axis.US_RATE, Axis.HEDGE] if overseas else [Axis.RATE]
        case AssetClass.STOCK:
            axes = [Axis.HEDGE, Axis.RISK] if overseas else [Axis.RISK]
        case AssetClass.COMMODITY:
            axes = [Axis.HEDGE]
        case AssetClass.REIT if overseas:
            axes = [Axis.HEDGE]
        case _:
            pass
    return axes


def _slope(y: Array, x: Array) -> tuple[float, float]:
    """y를 x에 회귀한 계수와 표준오차."""
    dx, dy = x - x.mean(), y - y.mean()
    spread = float(dx @ dx)
    beta = float(dx @ dy) / spread
    rest = dy - beta * dx
    return beta, float(np.sqrt(rest @ rest / (len(x) - 2) / spread))


def rank_by_sensitivity(returns: Matrix, x: Array) -> Array:
    """민감도가 가장 작은 후보 −1, 가장 큰 후보 +1. 차이가 유의하지 않은 이웃은 같은 순위다."""
    n = returns.shape[1]
    known = ~np.isnan(x)
    x, returns = x[known], returns[known]
    if n < 2 or len(x) < 3 or np.ptp(x) == 0:
        return np.zeros(n)
    betas = [_slope(returns[:, j], x)[0] for j in range(n)]
    order = sorted(range(n), key=lambda j: (betas[j], j))
    level = np.zeros(n)
    for low, high in pairwise(order):
        gap, error = _slope(returns[:, high] - returns[:, low], x)
        level[high] = level[low] + (gap > _SIGNIFICANT * error)
    top = level.max()
    return level / top * 2 - 1 if top else np.zeros(n)


def _weekly_change(
    view: IndicatorView, name: str, days: Sequence[int], stale_days: int, *, rate: bool
) -> Array:
    values = view.at(name, np.array(days, dtype=np.int64), stale_days)
    return np.diff(values) if rate else values[1:] / values[:-1] - 1


def regime_fit(
    panel: PricePanel,
    t: int,
    weeks: int,
    group: Group,
    codes: list[str],
    states: Mapping[Axis, int],
    view: IndicatorView,
    stale_days: int,
) -> dict[str, float]:
    """후보마다 지금 국면에 얼마나 맞는지(−2~+2). 중립인 축은 0이다."""
    fit = np.zeros(len(codes))
    axes = [a for a in axes_for(group) if states.get(a, 0) != 0]
    if axes and len(codes) > 1:
        returns = panel.weekly_returns(codes, t, weeks)
        points = panel.week_points(t, weeks)
        assert points is not None
        days = [panel.days[p].toordinal() for p in points]
        for axis in axes:
            state = states[axis]
            match axis:
                case Axis.RATE | Axis.US_RATE:
                    name = "ktb10y" if axis is Axis.RATE else "us10y"
                    x = _weekly_change(view, name, days, stale_days, rate=True)
                    # 금리가 오르면 가격이 내리므로 계수가 큰 쪽이 금리에 덜 민감하다.
                    # 상승(+1)이면 덜 민감한 ETF가, 하락(−1)이면 더 민감한 ETF가 유리하다
                    fit += state * rank_by_sensitivity(returns, x)
                case Axis.HEDGE:
                    x = _weekly_change(view, "usdkrw", days, stale_days, rate=False)
                    fit += state * rank_by_sensitivity(returns, x)
                case Axis.RISK:
                    fit += state * rank_by_sensitivity(returns, returns.mean(axis=1))
    return {c: float(v) for c, v in zip(codes, fit, strict=True)}


@dataclass(frozen=True)
class Candidate:
    index: int  # 상관계수 행렬의 번호
    code: str
    score: float  # RegimeFit − λ·SwitchCost
    changed: bool  # 지금 ETF가 아닌지
    net_assets: float


@dataclass
class _Search:
    corr: Matrix
    limit: float  # 지금 조합의 최대 상관계수
    groups: list[list[Candidate]]
    best_key: tuple[object, ...] | None = None
    best: list[Candidate] = field(default_factory=list)

    def run(self, fixed: list[int]) -> list[Candidate]:
        pairs = self.corr[np.ix_(fixed, fixed)][np.triu_indices(len(fixed), 1)]
        # 묶음을 후보가 적은 순서로 정하고, 유리한 후보부터 본다
        order = sorted(range(len(self.groups)), key=lambda g: (len(self.groups[g]), g))
        ordered = [
            sorted(self.groups[g], key=lambda c: (-c.score, c.changed, c.code))
            for g in order
        ]
        rest_score = [0.0]
        for group in reversed(ordered):
            rest_score.append(rest_score[-1] + group[0].score)
        rest_score.reverse()
        self._visit(
            ordered,
            rest_score,
            0,
            [],
            fixed,
            float(pairs.max()) if len(pairs) else -1.0,
            float(pairs.sum()),
        )
        at = {g: i for i, g in enumerate(order)}
        return [self.best[at[g]] for g in range(len(self.groups))]

    def _visit(
        self,
        groups: list[list[Candidate]],
        rest_score: list[float],
        depth: int,
        picked: list[Candidate],
        used: list[int],
        top: float,
        total: float,
    ) -> None:
        key = (
            round(max(top - self.limit, 0.0), 9),
            -round(sum(c.score for c in picked) + rest_score[depth], 9),
            sum(c.changed for c in picked),
            round(top, 9),
        )
        # 남은 묶음을 아무리 잘 골라도 이미 찾은 조합보다 나쁘면 더 보지 않는다
        if self.best_key is not None and key > self.best_key[:4]:
            return
        if depth == len(groups):
            full = (
                *key,
                round(total, 9),
                -sum(c.net_assets for c in picked),
                tuple(sorted(c.code for c in picked)),
            )
            if self.best_key is None or full < self.best_key:
                self.best_key, self.best = full, list(picked)
            return
        for c in groups[depth]:
            row = self.corr[c.index, used]
            self._visit(
                groups,
                rest_score,
                depth + 1,
                [*picked, c],
                [*used, c.index],
                max(top, float(row.max())) if used else top,
                total + float(row.sum()),
            )


def choose_combination(
    corr: Matrix,
    fixed: list[int],
    current: list[int],
    groups: list[list[Candidate]],
) -> list[Candidate]:
    """묶음마다 하나씩, 점수 합이 가장 큰 조합을 고른다.

    대표끼리 최대 상관계수가 지금 조합(fixed + current)보다 커지지 않는 조합만 쓰고, 그런 조합이
    없으면 넘는 정도가 가장 작은 것 중에서 고른다.
    """
    if not groups:
        return []
    now = [*fixed, *current]
    pairs = corr[np.ix_(now, now)][np.triu_indices(len(now), 1)]
    limit = float(pairs.max()) if len(pairs) else 1.0
    return _Search(corr, limit, groups).run(fixed)
