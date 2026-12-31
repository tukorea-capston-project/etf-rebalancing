"""견고성 표와 과최적화 확률 테스트. 규칙은 docs/backtest.md 견고성 표, 과최적화 확률."""

from datetime import date
from itertools import combinations
from math import sqrt

import numpy as np
import pytest

from app.backtest.robustness import (
    Item,
    RobustnessConfig,
    Variant,
    VariantScores,
    _pbo,
    check_robustness,
    load_robustness_config,
    overfitting_probability,
)
from app.backtest.service import MacroInputs, load_backtest_config, run_backtest
from app.strategy.config import load_policy
from app.strategy.universe import load_universe_rules
from tests.backtest.test_backtest import GENERATED
from tests.macro.fakes import make_data
from tests.synthetic import BASIC_ETFS, make_panel

POLICY = load_policy().macro
PANEL = make_panel(BASIC_ETFS, date(2021, 1, 1), date(2024, 12, 31))
DATA = make_data(end=date(2024, 12, 31), shift={"vkospi": (date(2024, 3, 4), 30.0)})
SMALL = RobustnessConfig(
    splits=4,
    items=[
        Item(
            name="진입",
            chosen="1.0",
            variants=[Variant(label="0.8", macro={"axis": {"enter": 0.8, "exit": 0}})],
        ),
        Item(
            name="선정 기간",
            chosen="2년",
            variants=[Variant(label="2년 반", selection_weeks=130)],
        ),
    ],
)


def check(end: date | None = None):
    return check_robustness(
        PANEL,
        GENERATED,
        load_universe_rules(),
        VariantScores(DATA, PANEL.days),
        POLICY,
        config=load_backtest_config(),
        selection_weeks=104,
        start=None,
        end=end,
        risk_free=lambda *_: 0.03,
        robustness=SMALL,
    )


def test_설정의_변형은_22개이고_모두_정한_값과_다르다() -> None:
    variants = [v for i in load_robustness_config().items for v in i.variants]
    assert len(variants) == 22
    assert load_robustness_config().splits == 16
    weeks = load_policy().construction.selection_weeks
    for v in variants:
        assert v.policy(POLICY) != POLICY or v.selection_weeks not in (None, weeks)


def test_진입_기준만_다르면_점수를_다시_계산하지_않아도_결과가_같다() -> None:
    scores = VariantScores(DATA, PANEL.days)
    scores.inputs(POLICY)
    changed = Variant(label="", macro={"axis": {"enter": 0.8, "exit": 0}}).policy(
        POLICY
    )
    reused = scores.inputs(changed).judgements
    fresh = MacroInputs.build(DATA, PANEL.days, changed).judgements
    assert len(scores._found) == 1
    assert {d: j.after for d, j in reused.items()} == {
        d: j.after for d, j in fresh.items()
    }


def test_모든_변형을_같은_기간으로_돌리고_정한_값은_백테스트와_같다() -> None:
    result = check()
    assert result.start is not None and result.chosen is not None
    # 선정 기간이 가장 긴 변형(130주)이 시작할 수 있는 날부터다
    assert (result.start - PANEL.days[0]).days >= 130 * 7
    alone = run_backtest(
        PANEL,
        GENERATED,
        load_universe_rules(),
        config=load_backtest_config(),
        selection_weeks=104,
        start=result.start,
        risk_free=lambda *_: 0.03,
        macro=MacroInputs.build(DATA, PANEL.days, POLICY),
    )
    assert result.chosen.cagr == alone.metrics.cagr
    assert result.chosen.switches == len(alone.switches) - 1
    assert [(r.name, r.label) for r in result.rows] == [
        ("진입", "0.8"),
        ("선정 기간", "2년 반"),
    ]
    assert result.pbo and result.pbo.skipped_reason  # 공통 기간이 2년보다 짧다


def test_공통_기간이_1년보다_짧으면_이유만_남긴다() -> None:
    for end in (date(2024, 3, 29), date(2022, 6, 30)):
        result = check(end)
        assert result.skipped_reason and result.rows == [] and result.pbo is None


def by_definition(returns: np.ndarray, rate: float, splits: int) -> list[float]:
    """정의를 그대로 옮긴 느린 계산."""
    blocks = np.array_split(returns, splits)

    def sharpe(rows: np.ndarray) -> np.ndarray:
        growth = np.prod(1 + rows, axis=0) ** (252 / len(rows)) - 1
        return (growth - rate) / (rows.std(axis=0, ddof=1) * sqrt(252))

    low, inside, outside = [], [], []
    for half in combinations(range(splits), splits // 2):
        rest = [i for i in range(splits) if i not in half]
        a = sharpe(np.concatenate([blocks[i] for i in half]))
        b = sharpe(np.concatenate([blocks[i] for i in rest]))
        best = int(a.argmax())
        rank = 1 + sum(b < b[best])
        low.append(rank / (returns.shape[1] + 1) <= 0.5)
        inside.append(a[best])
        outside.append(b[best])
    return [
        float(np.mean(low)),
        float(np.mean(inside)),
        float(np.mean(outside)),
        float(np.mean(np.array(outside) < 0)),
    ]


def test_과최적화_확률은_정의대로_계산한_값과_같다() -> None:
    returns = np.random.default_rng(7).normal(0.0003, 0.01, (610, 6))
    found = overfitting_probability(returns, 0.03, 6)
    assert [
        found.value,
        found.best_sharpe,
        found.rest_sharpe,
        found.loss_probability,
    ] == pytest.approx(by_definition(returns, 0.03, 6))


def test_늘_앞서는_값이_있으면_0이고_앞뒤가_뒤집히면_1이다() -> None:
    noise = np.random.default_rng(1).normal(0, 0.001, (400, 1))
    steady = noise + np.array([0.002, 0.0, -0.001])
    assert overfitting_probability(steady, 0.0, 4).value == 0
    first = np.arange(400)[:, None] < 200
    flipped = noise + np.where(first, [0.002, -0.002, 0.0], [-0.002, 0.002, 0.0])
    assert overfitting_probability(flipped, 0.0, 2).value == 1


def test_비교할_수_없으면_과최적화_확률을_내지_않는다() -> None:
    same = np.tile(np.random.default_rng(2).normal(0, 0.01, (600, 1)), 3)
    assert _pbo(same, 2.5, 0.03, 4).skipped_reason
    assert _pbo(same * [1, 2, 3], 2.5, None, 4).skipped_reason
    assert _pbo(same * [1, 2, 3], 1.9, 0.03, 4).skipped_reason
    assert _pbo(same * [1, 2, 3], 2.5, 0.03, 4).value is not None
