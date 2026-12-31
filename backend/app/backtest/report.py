"""백테스트 결과를 저장하고 화면에 보여 줄 모양으로 줄인다."""

from collections.abc import Sequence
from datetime import date

from pydantic import BaseModel, Field

from app.backtest.ledger import Costs, Trade
from app.backtest.metrics import (
    Drawdown,
    Metrics,
    YearReturn,
    daily_returns,
    worst_drawdown,
    yearly_returns,
)
from app.backtest.robustness import Robustness
from app.backtest.service import (
    BacktestResult,
    DailyPoint,
    Replacement,
    Substitution,
)
from app.macro.indicators import INDICATOR_NAMES
from app.macro.notice import switch_text
from app.macro.switch import RegimeSwitch
from app.market_data.panel import PricePanel
from app.portfolio.rebalance import RebalanceKind
from app.strategy.schema import Strategy
from app.strategy.universe import UniverseRules


class Point(BaseModel):
    day: date
    total_return: float
    value: float


class SwitchView(BaseModel):
    """국면 전환 한 번. 문장은 운용의 알림과 같다(주문 안내는 뺀다)."""

    record: RegimeSwitch
    notice: str


class MacroReport(BaseModel):
    """거시판단 운용 결과. 같은 기간·금액·비용으로 돌려 고정비중 운용과 비교한다."""

    active_from: date | None  # 거시판단이 작동하기 시작한 날
    metrics: Metrics
    rebalances: dict[RebalanceKind, int]
    costs: Costs
    replacements: list[Replacement]
    start_weights: dict[str, float]
    target_weights: dict[str, float]
    end_weights: dict[str, float]
    final_value: float
    yearly: list[YearReturn]
    drawdown: Drawdown | None
    points: list[Point]
    switches: list[SwitchView]  # 첫 항목은 운용 시작
    etf_changes: int  # ETF가 바뀐 전환 횟수
    dropped: int  # 그중 선정 조건에서 떨어져 바꾼 ETF 수
    missing_indicators: dict[str, str]  # 종료일에 받지 못한 지표 ID → 이름


class BacktestReport(BaseModel):
    """맨 위 칸은 고정비중 운용 결과이고, 거시판단 운용 결과는 `macro`에 있다."""

    requested_start: date
    start: date
    end: date
    start_adjusted_reason: str | None
    fee_rate: float
    slippage: float
    risk_free_rate: float | None
    metrics: Metrics
    rebalances: dict[RebalanceKind, int]
    costs: Costs
    substitutions: list[Substitution]
    replacements: list[Replacement]
    start_weights: dict[str, float]
    target_weights: dict[str, float]  # 종료일의 목표 비중
    end_weights: dict[str, float]
    deposited: float  # 초기 투자금 + 적립금
    # 기본값은 이 칸이 생기기 전에 저장한 결과를 읽기 위한 것이다
    final_value: float | None = None
    yearly: list[YearReturn] = Field(default_factory=list)
    drawdown: Drawdown | None = None
    points: list[Point]  # 매주 마지막 영업일
    trades: list[Trade]
    names: dict[str, str]
    groups: dict[str, str]
    macro: MacroReport | None = None  # 국면 지표를 수집하지 않았으면 None
    robustness: Robustness | None = None  # 거시판단 운용이 있을 때만 계산한다


def make_report(
    result: BacktestResult,
    panel: PricePanel,
    rules: UniverseRules,
    strategy: Strategy,
    macro: BacktestResult | None = None,
    missing_indicators: Sequence[str] = (),
    robustness: Robustness | None = None,
) -> BacktestReport:
    codes = {
        *strategy.target_weights(),
        *(s.etf for s in result.substitutions),
        *(s.substitute for s in result.substitutions),
    }
    for r in (result, macro) if macro else (result,):
        codes |= {*r.start_weights, *r.target_weights, *r.end_weights}
        codes |= {t.code for t in r.trades}
    t = panel.day_index(result.end)
    days = [d.day for d in result.daily]
    returns = daily_returns(
        [d.value for d in result.daily], [d.deposit for d in result.daily]
    )
    groups = {
        c: rules.classify(c, *panel.label(c, t)).group
        for c in codes
        if c in panel.index
    }
    return BacktestReport(
        **{
            name: getattr(result, name)
            for name in BacktestResult.model_fields
            if name in BacktestReport.model_fields
        },
        deposited=strategy.amounts.capital_krw + sum(d.deposit for d in result.daily),
        final_value=result.daily[-1].value,
        yearly=yearly_returns(days, returns),
        drawdown=worst_drawdown(days, returns),
        points=_weekly(result.daily),
        names={c: panel.label(c, t)[0] for c in codes if c in panel.index},
        groups={c: g.label for c, g in groups.items() if g},
        macro=_macro_report(macro, panel, missing_indicators) if macro else None,
        robustness=robustness,
    )


def _macro_report(
    result: BacktestResult, panel: PricePanel, missing: Sequence[str]
) -> MacroReport:
    days = [d.day for d in result.daily]
    returns = daily_returns(
        [d.value for d in result.daily], [d.deposit for d in result.daily]
    )

    def view(record: RegimeSwitch) -> SwitchView:
        at = panel.day_index(record.as_of)
        return SwitchView(
            record=record,
            notice=switch_text(record, lambda c: f"{panel.label(c, at)[0]}({c})"),
        )

    picks = [s for w in result.switches for s in w.selections]
    return MacroReport(
        active_from=result.macro_active_from,
        metrics=result.metrics,
        rebalances=result.rebalances,
        costs=result.costs,
        replacements=result.replacements,
        start_weights=result.start_weights,
        target_weights=result.target_weights,
        end_weights=result.end_weights,
        final_value=result.daily[-1].value,
        yearly=yearly_returns(days, returns),
        drawdown=worst_drawdown(days, returns),
        points=_weekly(result.daily),
        switches=[view(w) for w in result.switches],
        etf_changes=sum(
            any(s.before != s.after for s in w.selections) for w in result.switches[1:]
        ),
        dropped=sum(s.dropped for s in picks),
        missing_indicators={i: INDICATOR_NAMES[i] for i in missing},
    )


def _weekly(daily: list[DailyPoint]) -> list[Point]:
    returns = daily_returns([d.value for d in daily], [d.deposit for d in daily])
    growth, points = 1.0, []
    for i, d in enumerate(daily):
        if i:
            growth *= 1 + returns[i - 1]
        is_last = i == len(daily) - 1
        # 다음 영업일이 다음 주면 그 주의 마지막 영업일이다
        if (
            i == 0
            or is_last
            or daily[i + 1].day.isocalendar()[:2] != d.day.isocalendar()[:2]
        ):
            points.append(
                Point(
                    day=d.day, total_return=round(growth - 1, 5), value=round(d.value)
                )
            )
    return points
