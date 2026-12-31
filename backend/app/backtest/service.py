"""백테스트. 고정비중 운용과 거시판단 운용을 같은 조건으로 돌린다. 설계는 docs/backtest.md.

리밸런싱 판단과 주문 수량은 app/portfolio/, 국면 판단과 전환은 app/macro/의 함수를 그대로 쓴다.
이 파일은 그 바깥의 가정(다음 영업일 종가 체결, 분배금, 상장폐지, 대용 ETF)만 맡는다.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from app.backtest.ledger import Costs, Ledger, Trade
from app.backtest.metrics import Metrics, compute_metrics
from app.macro.indicators import IndicatorData
from app.macro.judge import Judgement, replay
from app.macro.regimes import MacroPolicy
from app.macro.switch import RegimeSwitch, SwitchContext, apply_regimes
from app.market_data.panel import PricePanel
from app.portfolio.costs import CostModel
from app.portfolio.rebalance import RebalanceKind, plan_rebalance
from app.portfolio.schedule import monthly_dates, rebalance_days
from app.portfolio.selection import SelectionError, Selector, Slot, target_weights
from app.strategy.config import CONFIG_DIR, load_policy, read_yaml
from app.strategy.schema import Band, HoldingSource, Strategy
from app.strategy.universe import Universe, UniverseRules, tax_free_codes


class BacktestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fee_rate: float = Field(ge=0)
    slippage: float = Field(ge=0)


@lru_cache
def load_backtest_config(path: Path = CONFIG_DIR / "backtest.yaml") -> BacktestConfig:
    return BacktestConfig.model_validate(read_yaml(path))


class BacktestError(Exception):
    """백테스트를 실행할 수 없다. 메시지를 사용자에게 보여 준다."""


@dataclass(frozen=True)
class MacroInputs:
    """거시판단 운용에 쓰는 국면 판단 결과. 전략과 관계없이 시장에 하나다."""

    data: IndicatorData
    judgements: Mapping[date, Judgement]  # 기준일 → 판단
    policy: MacroPolicy

    @classmethod
    def build(
        cls, data: IndicatorData, days: Sequence[date], policy: MacroPolicy
    ) -> "MacroInputs":
        return cls(data, {j.as_of: j for j in replay(data, days, policy)}, policy)


class Substitution(BaseModel):
    """지정 ETF를 쓸 수 있을 때까지 대신 담은 ETF."""

    etf: str
    substitute: str
    until: date | None = None  # 교체일. 끝까지 바꾸지 못했으면 None


class Replacement(BaseModel):
    """상장폐지로 바꾼 ETF. 후보가 없으면 after가 None이고 그 비중을 현금으로 둔다."""

    day: date
    before: str
    after: str | None


class DailyPoint(BaseModel):
    day: date
    value: float
    deposit: float


class BacktestResult(BaseModel):
    requested_start: date
    start: date
    end: date
    start_adjusted_reason: str | None
    fee_rate: float
    slippage: float
    risk_free_rate: float | None
    start_weights: dict[str, float]
    target_weights: dict[
        str, float
    ]  # 종료일의 목표 비중. ETF를 교체했으면 시작과 다르다
    end_weights: dict[str, float]  # 종료일의 실제 비중
    metrics: Metrics
    rebalances: dict[RebalanceKind, int]
    costs: Costs
    substitutions: list[Substitution]
    replacements: list[Replacement]
    daily: list[DailyPoint]
    trades: list[Trade]
    # 거시판단 운용에만 있다
    switches: list[RegimeSwitch] = Field(default_factory=list)
    macro_active_from: date | None = None


@dataclass(frozen=True)
class Period:
    """실제로 계산할 기간. 묶음마다 후보가 생길 때까지 시작일을 늦춘 뒤다."""

    selector: Selector
    universe: Universe  # 시작일의 투자 대상
    requested: date
    first_t: int  # 요청한 시작일(휴장일이면 다음 영업일)
    start_t: int
    end_t: int
    late_reason: str


def find_period(
    panel: PricePanel,
    strategy: Strategy,
    rules: UniverseRules,
    *,
    selection_weeks: int,
    start: date | None,
    end: date | None,
) -> Period:
    if not panel.days:
        raise BacktestError("시세 데이터가 없어요.")
    end_t = panel.day_index(end) if end else len(panel.days) - 1
    requested = start or panel.days[0]
    if end_t < 0 or requested >= panel.days[-1]:
        raise BacktestError(
            f"시세가 {_day(panel.days[0])}부터 {_day(panel.days[-1])}까지 있어요. "
            "그 안에서 기간을 골라 주세요."
        )
    first_t = panel.day_index(requested)
    if first_t < 0 or panel.days[first_t] < requested:
        first_t += 1  # 휴장일이면 다음 영업일

    selector = Selector(panel, strategy, rules, selection_weeks, load_policy().ranking)
    start_t, universe, late_reason = _find_start(selector, first_t, end_t)
    return Period(selector, universe, requested, first_t, start_t, end_t, late_reason)


def run_backtest(
    panel: PricePanel,
    strategy: Strategy,
    rules: UniverseRules,
    *,
    config: BacktestConfig,
    selection_weeks: int,
    start: date | None = None,
    end: date | None = None,
    risk_free: Callable[[date, date], float | None] = lambda start, end: None,
    macro: MacroInputs | None = None,
) -> BacktestResult:
    """전략을 돌린다. macro를 주면 거시판단 운용, 주지 않으면 고정비중 운용이다.

    기간을 주지 않으면 데이터가 있는 가장 긴 기간을 쓴다.

    risk_free는 기간의 무위험수익률을 돌려준다. 시작일이 늦춰질 수 있어 값 대신 함수로 받는다.
    """
    period = find_period(
        panel, strategy, rules, selection_weeks=selection_weeks, start=start, end=end
    )
    start_t, end_t = period.start_t, period.end_t
    run = _Run(
        panel=panel,
        strategy=strategy,
        selector=period.selector,
        macro=macro,
        ledger=Ledger(
            float(strategy.amounts.capital_krw),
            CostModel(
                config.fee_rate,
                config.slippage,
                tax_free_codes(panel, end_t, rules),
            ),
        ),
    )
    run.build_start(period.universe)
    risk_free_rate = risk_free(panel.days[start_t], panel.days[end_t])
    daily = run.simulate(start_t, end_t)

    ledger = run.ledger
    last_prices = {c: panel.price(c, end_t) for c in ledger.positions}
    total = ledger.value(last_prices)
    adjusted = start is not None and start_t > period.first_t
    return BacktestResult(
        requested_start=period.requested,
        start=panel.days[start_t],
        end=panel.days[end_t],
        start_adjusted_reason=(
            f"요청하신 {_day(period.requested)} 대신 {_day(panel.days[start_t])}부터 "
            f"계산했어요. {period.late_reason}"
            if adjusted
            else None
        ),
        fee_rate=config.fee_rate,
        slippage=config.slippage,
        risk_free_rate=risk_free_rate,
        start_weights=run.start_weights,
        target_weights=run.weights,
        end_weights={
            c: p.quantity * last_prices[c] / total for c, p in ledger.positions.items()
        },
        metrics=compute_metrics(
            [p.day for p in daily],
            [p.value for p in daily],
            [p.deposit for p in daily],
            bought=ledger.bought,
            sold=ledger.sold,
            risk_free_rate=risk_free_rate,
        ),
        rebalances={k: ledger.rebalances[k] for k in RebalanceKind},
        costs=ledger.spent,
        substitutions=run.substitutions,
        replacements=run.replacements,
        daily=daily,
        trades=ledger.trades,
        switches=run.switches,
        macro_active_from=run.macro_active_from,
    )


def _day(day: date) -> str:
    return f"{day:%Y.%m.%d}"


def _missing(selector: Selector, universe: Universe) -> list[str]:
    """아직 후보가 모자란 묶음의 이름."""
    # 같은 묶음에 지정 ETF가 둘이면 후보도 둘이 필요하다
    needed = Counter(
        h.group
        for h in selector.strategy.holdings
        if h.source is not HoldingSource.RANKED
    )
    names = sorted(
        g.label for g, n in needed.items() if len(universe.candidates.get(g, [])) < n
    )
    ranked = len(selector.strategy.holdings) - needed.total()
    if ranked and len(selector.ranked(universe)) < ranked:
        names.append("순위로 고를 ETF")
    return names


def _find_start(
    selector: Selector, first_t: int, end_t: int
) -> tuple[int, Universe, str]:
    """모든 묶음에 후보가 생기는 첫 영업일과, 더 빨리 시작할 수 없는 이유."""
    days = selector.panel.days
    reason = ""
    # 종료일 뒤까지 찾아 언제부터 가능한지 알려 준다
    for t in range(first_t, len(days) - 1):
        universe = selector.universe(t)
        names = _missing(selector, universe)
        if not names:
            if t < end_t:
                return t, universe, reason
            if t == first_t:
                raise BacktestError("종료일을 시작일보다 뒤로 정해 주세요.")
            raise BacktestError(
                f"이 전략은 {_day(days[t])}부터 계산할 수 있어요. {reason} "
                "종료일을 그보다 뒤로 정해 주세요."
            )
        if selector.panel.week_points(t, selector.selection_weeks) is None:
            reason = (
                f"종목을 고르려면 앞선 {selector.selection_weeks // 52}년의 시세가 "
                f"필요한데, 시세가 {_day(days[0])}부터 있어요."
            )
        else:
            reason = (
                f"그전에는 조건을 통과한 ETF가 없는 묶음이 있어요: {', '.join(names)}."
            )
    raise BacktestError(f"이 기간에는 전략을 만들 수 없어요. {reason}")


@dataclass
class _Run:
    panel: PricePanel
    strategy: Strategy
    selector: Selector
    macro: MacroInputs | None
    ledger: Ledger
    slots: list[Slot] = field(default_factory=list)
    start_weights: dict[str, float] = field(default_factory=dict)
    substitutions: list[Substitution] = field(default_factory=list)
    replacements: list[Replacement] = field(default_factory=list)
    switches: list[RegimeSwitch] = field(default_factory=list)
    macro_active_from: date | None = None
    _pending: dict[str, int] = field(default_factory=dict)
    _pending_kind: RebalanceKind = RebalanceKind.FULL

    @property
    def weights(self) -> dict[str, float]:
        """현재 목표 비중."""
        return target_weights(self.slots)

    def build_start(self, universe: Universe) -> None:
        try:
            self.slots = self.selector.start_slots(universe)
        except SelectionError as e:
            raise BacktestError(str(e)) from e
        self.substitutions = [
            Substitution(etf=s.wanted, substitute=s.code)
            for s in self.slots
            if s.wanted and s.code
        ]
        self.start_weights = self.weights

    # --- 하루하루 ---

    def simulate(self, start_t: int, end_t: int) -> list[DailyPoint]:
        days = self.panel.days[start_t : end_t + 1]
        rule = self.strategy.rules.rebalance
        full_days, band_days = rebalance_days(rule, days)
        amounts = self.strategy.amounts
        contribution_days = (
            monthly_dates(days, amounts.monthly_contribution_day)
            if amounts.monthly_contribution_day
            else set[date]()
        )
        band = rule.band

        daily: list[DailyPoint] = []
        for t in range(start_t, end_t + 1):
            day = self.panel.days[t]
            held_yesterday = {c: p.quantity for c, p in self.ledger.positions.items()}
            self._execute_pending(t)
            self._distribute(t, held_yesterday)

            deposit = 0.0
            # 시작일에는 초기 투자금만 넣는다
            if day in contribution_days and t > start_t:
                deposit = float(amounts.monthly_contribution_krw or 0)
                self.ledger.cash += deposit

            changed = self._replace_etfs(t)
            changed |= self._follow_regimes(t, starting=t == start_t)
            self._plan(
                t,
                full=t == start_t or changed or day in full_days,
                band=band if day in band_days else None,
                contribution=deposit,
            )
            daily.append(
                DailyPoint(
                    day=day, value=self.ledger.value(self._prices(t)), deposit=deposit
                )
            )
        return daily

    def _follow_regimes(self, t: int, *, starting: bool) -> bool:
        """그날을 기준일로 한 국면 판단을 반영한다. 국면이 바뀌었으면 True."""
        judgement = self.macro and self.macro.judgements.get(self.panel.days[t])
        if self.macro is None or judgement is None:
            return False
        if judgement.active and self.macro_active_from is None:
            self.macro_active_from = judgement.as_of
        if not starting and not judgement.changed_axes:
            return False
        context = SwitchContext(
            selector=self.selector,
            universe=self.selector.universe(t),
            view=self.macro.data.view(judgement.as_of, judgement.judged_at),
            policy=self.macro.policy,
            costs=self.ledger.costs,
        )
        self.slots, record = apply_regimes(
            context, self.slots, judgement, self.ledger.positions, starting=starting
        )
        if starting:
            self.start_weights = self.weights
        self.switches.append(record)
        return True

    def _prices(self, t: int) -> dict[str, float]:
        codes = {*self.ledger.positions, *self.weights, *self._pending}
        return {c: self.panel.price(c, t) for c in codes}

    def _execute_pending(self, t: int) -> None:
        """전날 계산한 주문을 오늘 종가로 체결한다. 시세가 없는 ETF의 주문은 넘긴다."""
        ready = {c: q for c, q in self._pending.items() if self.panel.traded(c, t)}
        if not ready:
            return
        self.ledger.execute(
            self.panel.days[t], ready, self._prices(t), self.weights, self._pending_kind
        )
        self._pending = {c: q for c, q in self._pending.items() if c not in ready}

    def _distribute(self, t: int, held_yesterday: Mapping[str, int]) -> None:
        for code, quantity in held_yesterday.items():
            per_share = self.panel.distribution_on(code, t)
            if per_share <= 0:
                continue
            received = self.ledger.receive_distribution(per_share, quantity)
            # 목표 비중에 없는 ETF면 다시 사지 않고 현금으로 둔다
            if code in self.weights and self.panel.traded(code, t):
                self.ledger.reinvest(
                    self.panel.days[t], code, self.panel.price(code, t), received
                )

    def _replace_etfs(self, t: int) -> bool:
        """상장폐지, 대용 ETF, 빈 묶음을 처리한다. 목표 비중이 바뀌었으면 True."""
        ending = [s for s in self.slots if s.code and self.panel.is_last_day(s.code, t)]
        waiting = [s for s in self.slots if s.wanted or s.code is None]
        # 목표에서 이미 빠졌지만 아직 못 판 ETF도 상환된다
        for code in list(self.ledger.positions):
            if self.panel.is_last_day(code, t):
                self._redeem(code, t)
        if not ending and not waiting:
            return False

        day = self.panel.days[t]
        universe = self.selector.universe(t)
        changed = False
        for i, slot in enumerate(self.slots):
            if slot.wanted and slot.wanted in universe:
                self._end_substitution(slot.wanted, day)
                self.slots[i] = replace(slot, code=slot.wanted, wanted=None)
                changed = True
            elif slot in ending or slot.code is None:
                before = slot.code
                used = [s.code for s in self.slots if s.code and s is not slot]
                after = self.selector.pick(universe, slot.group, used)
                if before is None and after is None:
                    continue
                self.replacements.append(
                    Replacement(day=day, before=before or "현금", after=after)
                )
                if slot.wanted:
                    self._end_substitution(slot.wanted, day)
                    if after:
                        self.substitutions.append(
                            Substitution(etf=slot.wanted, substitute=after)
                        )
                self.slots[i] = replace(slot, code=after)
                changed = True
        return changed

    def _end_substitution(self, etf: str, day: date) -> None:
        for item in self.substitutions:
            if item.etf == etf and item.until is None:
                item.until = day

    def _redeem(self, code: str, t: int) -> None:
        nav = float(self.panel.nav[t, self.panel.index[code]])
        price = self.panel.price(code, t) if np.isnan(nav) else nav
        self.ledger.redeem(self.panel.days[t], code, price)
        self._pending.pop(code, None)

    def _plan(
        self, t: int, *, full: bool, band: Band | None, contribution: float
    ) -> None:
        if not full and band is None and contribution <= 0:
            return
        plan = plan_rebalance(
            positions=self.ledger.positions,
            cash=self.ledger.cash,
            prices=self._prices(t),
            weights=self.weights,
            costs=self.ledger.costs,
            full=full,
            band=band,
            contribution=contribution,
        )
        # 새로 계산했으면 넘어간 주문은 버린다. 새 계산이 그날의 보유에서 시작하기 때문이다
        self._pending = dict(plan.orders) if plan else {}
        if plan:
            self._pending_kind = plan.kind
            self.ledger.rebalances[plan.kind] += 1
