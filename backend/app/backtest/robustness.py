"""견고성 표와 과최적화 확률(PBO). 설계는 docs/backtest.md 국면 판단 기준값과 과최적화.

기준값을 하나씩 바꾼 거시판단 운용을 같은 기간으로 돌려 비교한다. 결과를 보고 기준값을 고르는
데 쓰지 않으므로 통과·실패 기준은 없다.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Any, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.backtest.metrics import DAYS_PER_YEAR, TRADING_DAYS, daily_returns
from app.backtest.service import (
    BacktestConfig,
    BacktestError,
    BacktestResult,
    MacroInputs,
    find_period,
    run_backtest,
)
from app.macro.indicators import Assessment, IndicatorData
from app.macro.judge import assess_days, replay
from app.macro.regimes import MacroPolicy
from app.market_data.panel import Matrix, PricePanel
from app.strategy.config import CONFIG_DIR, read_yaml
from app.strategy.schema import Strategy
from app.strategy.universe import UniverseRules

MIN_YEARS = 1  # 비교하는 지표가 연율이라 1년은 있어야 한다
MIN_PBO_YEARS = 2  # 절반씩 나눈 학습·시험 구간이 각각 1년은 있어야 한다


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Variant(_Config):
    label: str
    macro: dict[str, Any] = {}
    selection_weeks: int | None = None

    def policy(self, chosen: MacroPolicy) -> MacroPolicy:
        return MacroPolicy.model_validate(chosen.model_dump() | self.macro)

    @model_validator(mode="after")
    def _changes_one(self) -> Self:
        if len(self.macro) + (self.selection_weeks is not None) != 1:
            raise ValueError(f"{self.label}: 기준값을 하나만 바꿔야 한다")
        return self


class Item(_Config):
    name: str
    chosen: str
    variants: list[Variant]


class RobustnessConfig(_Config):
    splits: int = Field(ge=2, multiple_of=2)
    items: list[Item]


@lru_cache
def load_robustness_config(
    path: Path = CONFIG_DIR / "robustness.yaml",
) -> RobustnessConfig:
    return RobustnessConfig.model_validate(read_yaml(path))


class VariantMetrics(BaseModel):
    cagr: float
    mdd: float
    sharpe: float | None
    turnover: float
    switches: int  # 국면 전환 횟수


class VariantRow(BaseModel):
    name: str
    label: str
    metrics: VariantMetrics


class Pbo(BaseModel):
    """값이 없으면 계산하지 않은 것이고, 그 이유가 있다."""

    skipped_reason: str | None = None
    value: float | None = None  # 한쪽 구간의 1등이 나머지 구간에서 중간 이하인 비율
    best_sharpe: float | None = None  # 1등을 고른 구간에서의 샤프 지수(평균)
    rest_sharpe: float | None = None  # 그 1등의 나머지 구간 샤프 지수(평균)
    loss_probability: float | None = None  # 나머지 구간의 샤프 지수가 0보다 작은 비율

    @property
    def degradation(self) -> float | None:
        if self.best_sharpe is None or self.rest_sharpe is None:
            return None
        return self.best_sharpe - self.rest_sharpe


class Robustness(BaseModel):
    skipped_reason: str | None = None
    start: date | None = None  # 모든 변형을 계산할 수 있는 공통 기간
    end: date | None = None
    chosen: VariantMetrics | None = None  # 정한 값 그대로
    chosen_labels: dict[str, str] = {}  # 항목 → 정한 값
    rows: list[VariantRow] = []
    pbo: Pbo | None = None


# --- 국면 판단 ----------------------------------------------------------------


@dataclass
class VariantScores:
    """기준값마다의 축 점수. 전략과 관계없이 같아, 한 번 계산해 모든 백테스트가 함께 쓴다."""

    data: IndicatorData
    days: Sequence[date]
    _found: dict[str, list[Assessment]] = field(default_factory=dict)

    def inputs(self, policy: MacroPolicy) -> MacroInputs:
        # 진입·복귀 기준은 점수를 바꾸지 않으므로 같은 점수를 쓴다
        key = policy.model_dump_json(
            include={
                "zscore_window_weeks",
                "change_windows_weeks",
                "z_clip",
                "stale_days",
                "correlation_days",
            }
        )
        if key not in self._found:
            # 지표마다의 값은 화면에만 쓰므로 버려 메모리를 아낀다
            self._found[key] = [
                Assessment(scores=a.scores, correlations=a.correlations)
                for a in assess_days(self.data, self.days, policy)
            ]
        found = replay(self.data, self.days, policy, self._found[key])
        return MacroInputs(self.data, {j.as_of: j for j in found}, policy)


# --- 견고성 표 ----------------------------------------------------------------


def check_robustness(
    panel: PricePanel,
    strategy: Strategy,
    rules: UniverseRules,
    scores: VariantScores,
    policy: MacroPolicy,
    *,
    config: BacktestConfig,
    selection_weeks: int,
    start: date | None,
    end: date | None,
    risk_free: Callable[[date, date], float | None],
    robustness: RobustnessConfig | None = None,
) -> Robustness:
    settings = robustness or load_robustness_config()
    variants = [(item, v) for item in settings.items for v in item.variants]
    weeks = {
        selection_weeks,
        *(v.selection_weeks or selection_weeks for _, v in variants),
    }
    common = _common_period(panel, strategy, rules, weeks, start, end)
    if common is None or _years(*common) < MIN_YEARS:
        return Robustness(
            skipped_reason=(
                "기준값을 바꾼 경우까지 모두 계산할 수 있는 기간이 1년보다 짧아요."
            )
        )
    first, last = common
    rate = risk_free(first, last)

    def run(macro: MacroPolicy, weeks: int) -> BacktestResult:
        return run_backtest(
            panel,
            strategy,
            rules,
            config=config,
            selection_weeks=weeks,
            start=first,
            end=last,
            risk_free=lambda *_: rate,
            macro=scores.inputs(macro),
        )

    chosen = run(policy, selection_weeks)
    metrics, returns = [_metrics(chosen)], [_returns(chosen)]
    for _, variant in variants:
        result = run(variant.policy(policy), variant.selection_weeks or selection_weeks)
        metrics.append(_metrics(result))
        returns.append(_returns(result))
    return Robustness(
        start=first,
        end=last,
        chosen=metrics[0],
        chosen_labels={i.name: i.chosen for i in settings.items},
        rows=[
            VariantRow(name=item.name, label=v.label, metrics=m)
            for (item, v), m in zip(variants, metrics[1:], strict=True)
        ],
        pbo=_pbo(np.column_stack(returns), _years(first, last), rate, settings.splits),
    )


def _common_period(
    panel: PricePanel,
    strategy: Strategy,
    rules: UniverseRules,
    weeks: set[int],
    start: date | None,
    end: date | None,
) -> tuple[date, date] | None:
    """선정 기간을 바꾼 변형까지 모두 시작할 수 있는 첫날부터 종료일까지."""
    while True:
        try:
            found = [
                find_period(
                    panel, strategy, rules, selection_weeks=w, start=start, end=end
                )
                for w in sorted(weeks)
            ]
        except BacktestError:
            return None
        first = panel.days[max(p.start_t for p in found)]
        # 뒤로 옮긴 날에 다른 변형의 후보가 빠질 수 있어, 더 옮기지 않아도 될 때까지 본다
        if first == start:
            return first, panel.days[found[0].end_t]
        start = first


def _years(first: date, last: date) -> float:
    return (last - first).days / DAYS_PER_YEAR


def _metrics(result: BacktestResult) -> VariantMetrics:
    m = result.metrics
    assert m.cagr is not None and m.turnover is not None
    return VariantMetrics(
        cagr=m.cagr,
        mdd=m.mdd,
        sharpe=m.sharpe,
        turnover=m.turnover,
        switches=len(result.switches) - 1,  # 첫 기록은 운용 시작이다
    )


def _returns(result: BacktestResult) -> list[float]:
    return daily_returns(
        [d.value for d in result.daily], [d.deposit for d in result.daily]
    )


# --- 과최적화 확률 --------------------------------------------------------------


def _pbo(returns: Matrix, years: float, rate: float | None, splits: int) -> Pbo:
    if years < MIN_PBO_YEARS:
        return Pbo(skipped_reason="함께 계산할 수 있는 기간이 2년보다 짧아요.")
    if rate is None:
        return Pbo(skipped_reason="CD금리가 없어 샤프 지수를 낼 수 없어요.")
    if np.allclose(returns, returns[:, :1], rtol=0, atol=1e-12):
        return Pbo(skipped_reason="어느 값을 써도 결과가 똑같아 비교할 것이 없어요.")
    return overfitting_probability(returns, rate, splits)


def overfitting_probability(returns: Matrix, rate: float, splits: int) -> Pbo:
    """CSCV(Bailey 외 2017). returns는 일별 수익률(일 × 조합)이다.

    기간을 splits개로 나눠 절반을 고르는 모든 경우에, 고른 절반의 1등이 나머지 절반에서 몇 등인지 본다.
    """
    blocks = np.array_split(returns, splits)
    # 구간마다의 합만 있으면 어떤 절반의 샤프 지수든 바로 계산할 수 있다
    days = np.array([len(b) for b in blocks], dtype=np.float64)
    logs = np.array([np.log1p(b).sum(axis=0) for b in blocks])
    sums = np.array([b.sum(axis=0) for b in blocks])
    squares = np.array([(b**2).sum(axis=0) for b in blocks])

    halves = list(combinations(range(splits), splits // 2))
    chosen = np.zeros((len(halves), splits))
    chosen[np.arange(len(halves))[:, None], np.array(halves)] = 1

    def sharpe(mask: Matrix) -> Matrix:
        n = (mask @ days)[:, None]
        cagr = np.exp(mask @ logs * TRADING_DAYS / n) - 1
        variance = (mask @ squares - (mask @ sums) ** 2 / n) / (n - 1)
        deviation = np.sqrt(np.maximum(variance, 0) * TRADING_DAYS)
        return np.divide(
            cagr - rate, deviation, out=np.zeros_like(cagr), where=deviation > 1e-12
        )

    inside, outside = sharpe(chosen), sharpe(1 - chosen)
    best = inside.argmax(axis=1)
    rows = np.arange(len(halves))
    found = outside[rows, best]
    # 결과가 같은 조합은 가운데 등수를 준다
    same = np.isclose(outside, found[:, None], rtol=0, atol=1e-9)
    below = ((outside < found[:, None]) & ~same).sum(axis=1)
    rank = below + (same.sum(axis=1) + 1) / 2
    return Pbo(
        value=float((rank / (returns.shape[1] + 1) <= 0.5).mean()),
        best_sharpe=float(inside[rows, best].mean()),
        rest_sharpe=float(found.mean()),
        loss_probability=float((found < 0).mean()),
    )
