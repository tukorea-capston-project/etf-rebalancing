"""운용의 리밸런싱 계산. 판단과 수량은 app/portfolio/와 app/macro/의 함수를 그대로 쓴다.

- 매 영업일 16:00: 그날 해당하는 종류를 KIS 종가로 계산한다(`calculate_day`).
- 다음 영업일 아침(국면 판단 뒤): 첫 목표 비중, 국면 전환, KRX 종가 대조(`after_morning`).
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.backtest.service import load_backtest_config
from app.core.clock import now_utc
from app.core.config import KisMode
from app.core.crypto import CryptoError
from app.macro.indicators import load_indicators
from app.macro.judge import Judgement
from app.macro.notice import switch_notice
from app.macro.regimes import Axis, Regimes
from app.macro.switch import SwitchContext, apply_regimes, with_cash
from app.market_data.cache import get_panel
from app.market_data.calendar import MarketCalendar
from app.market_data.panel import PricePanel
from app.portfolio.construction import ConstructionError
from app.portfolio.costs import CostModel
from app.portfolio.rebalance import CASH, cash_weight, plan_rebalance
from app.portfolio.schedule import monthly_dates, rebalance_days
from app.portfolio.selection import SelectionError, Selector, Slot, target_weights
from app.strategy.config import load_policy
from app.strategy.schema import Group, HoldingSource, Strategy
from app.strategy.service import get_version
from app.strategy.universe import load_universe_rules, tax_free_codes
from app.trading.broker import Balance, Broker, BrokerError
from app.trading.credentials import CredentialError, OpenBroker
from app.trading.models import (
    BatchKind,
    HaltReason,
    Operation,
    OperationStatus,
    OrderBatch,
)
from app.trading.records import (
    account_record,
    active_batch,
    add_event,
    discard_batches,
    halt,
    lock_operation,
    notify,
)

logger = logging.getLogger(__name__)

# 선정 기간의 첫 주를 찾으려면 선정 기간보다 조금 더 읽어야 한다
_EXTRA_DAYS = 30


@dataclass(frozen=True)
class Market:
    """계산에 쓰는 KRX 시세와 비용."""

    panel: PricePanel
    costs: CostModel

    @classmethod
    def load(cls, session: Session) -> "Market":
        weeks = load_policy().construction.selection_weeks
        panel = get_panel(session, days=weeks * 7 + _EXTRA_DAYS)
        config = load_backtest_config()
        free = tax_free_codes(panel, len(panel.days) - 1, load_universe_rules())
        return cls(panel, CostModel(config.fee_rate, config.slippage, free))

    def name(self, code: str) -> str:
        if code not in self.panel.index:
            return code
        return f"{self.panel.label(code, len(self.panel.days) - 1)[0]}({code})"

    def last_price(self, code: str) -> float | None:
        """가장 최근 종가. 거래정지로 그날 시세가 없는 ETF를 평가할 때도 쓴다."""
        if code not in self.panel.index:
            return None
        return self.panel.price(code, len(self.panel.days) - 1)


def load_strategy(session: Session, operation: Operation) -> Strategy:
    assert operation.portfolio_id is not None and operation.revision is not None
    row = get_version(
        session, operation.user_id, operation.portfolio_id, operation.revision
    )
    return Strategy.model_validate(row.data)


def dump_slots(slots: Sequence[Slot]) -> list[dict[str, Any]]:
    return [
        {
            "group": s.group.model_dump(mode="json"),
            "source": s.source.value,
            "start_pct": s.start_pct,
            "pct": s.pct,
            "code": s.code,
            "wanted": s.wanted,
        }
        for s in slots
    ]


def read_slots(operation: Operation) -> list[Slot]:
    return [
        Slot(
            Group.model_validate(s["group"]),
            HoldingSource(s["source"]),
            s["start_pct"],
            s["pct"],
            s["code"],
            s["wanted"],
        )
        for s in operation.slots
    ]


def strategy_cash(session: Session, operation: Operation, balance: Balance) -> float:
    """전략이 쓸 수 있는 현금. 모의는 예비금을 뺀다."""
    if operation.mode == KisMode.REAL:
        return float(balance.cash)
    record = account_record(session, operation.user_id, KisMode(operation.mode))
    return float(max(balance.cash - record.reserve_krw, 0))


# --- 주문 묶음 만들기 -----------------------------------------------------------


def make_batch(
    session: Session,
    operation: Operation,
    strategy: Strategy,
    market: Market,
    balance: Balance,
    prices: Mapping[str, float],
    *,
    calculated_on: date,
    order_on: date,
    full: bool,
    band_day: bool = False,
    contribution: float = 0.0,
    krx_checked: bool,
) -> OrderBatch | None:
    """계산하고, 전에 남은 주문을 새 계산으로 바꾼다. 주문할 것이 없으면 None."""
    weights = target_weights(read_slots(operation))
    cash = strategy_cash(session, operation, balance)
    if operation.mode == KisMode.REAL and contribution > 0:
        # 입금은 이미 계좌 현금에 있다. 현금 목표를 넘는 만큼만 적립금으로 본다
        total = cash + _value(balance, prices)
        contribution = min(contribution, max(cash - cash_weight(weights) * total, 0.0))
    plan = plan_rebalance(
        positions=balance.positions,
        cash=cash,
        prices=prices,
        weights=weights,
        costs=market.costs,
        full=full,
        band=strategy.rules.rebalance.band if band_day else None,
        contribution=contribution,
    )
    discard_batches(session, operation.user_id)
    if plan is None:
        return None
    batch = OrderBatch(
        user_id=operation.user_id,
        mode=operation.mode,
        kind=BatchKind(plan.kind.value),
        calculated_on=calculated_on,
        order_on=order_on,
        orders=plan.orders,
        prices=dict(prices),
        weights=weights,
        total_krw=cash + _value(balance, prices),
        contribution=contribution,
        krx_checked=krx_checked,
        created_at=now_utc(),
    )
    session.add(batch)
    session.flush()
    return batch


def _value(balance: Balance, prices: Mapping[str, float]) -> float:
    return sum(p.quantity * prices[c] for c, p in balance.positions.items())


def _codes(operation: Operation, balance: Balance) -> list[str]:
    return sorted({*target_weights(read_slots(operation)), *balance.positions})


def krx_prices(market: Market, codes: Sequence[str], day: date) -> dict[str, float]:
    t = market.panel.day_index(day)
    return {c: market.panel.price(c, t) for c in codes if c in market.panel.index}


def _kis_prices(
    broker: Broker, market: Market, codes: Sequence[str], day: date
) -> dict[str, float]:
    """그날 종가. 특정 ETF만 시세가 없으면(거래정지) 직전 종가로 평가한다."""
    found = {c: broker.close_price(c, day) for c in codes}
    if codes and all(v is None for v in found.values()):
        raise BrokerError(f"{day} 종가를 KIS에서 아직 받지 못했습니다.")
    prices: dict[str, float] = {}
    for code, price in found.items():
        value = float(price) if price is not None else market.last_price(code)
        if value is not None:
            prices[code] = value
    return prices


def _halt_without_price(
    session: Session,
    operation: Operation,
    codes: Sequence[str],
    prices: Mapping[str, float],
) -> bool:
    missing = [c for c in codes if c not in prices]
    if missing:
        halt(
            session,
            operation,
            HaltReason.ANOMALY,
            f"종가를 알 수 없는 ETF가 있습니다: {', '.join(missing)}",
        )
    return bool(missing)


# --- 16:00 계산 ----------------------------------------------------------------


def calculate_day(
    session: Session, today: date, calendar: MarketCalendar, open_broker: OpenBroker
) -> list[str]:
    """운용 중인 모든 사용자의 그날 계산. 실패한 사용자는 이유를 돌려주고 다음에 다시 한다."""
    user_ids = session.exec(
        select(Operation.user_id).where(Operation.status == OperationStatus.RUNNING)
    ).all()
    problems: list[str] = []
    for user_id in user_ids:
        try:
            _calculate_user(session, user_id, today, calendar, open_broker)
            session.commit()
        except (BrokerError, CredentialError, CryptoError) as e:
            session.rollback()
            problems.append(f"사용자 {user_id} 계산: {e}")
    return problems


def _calculate_user(
    session: Session,
    user_id: int,
    today: date,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    resumed = operation.full_due is not None and operation.full_due <= today
    done = operation.last_calculated is not None and operation.last_calculated >= today
    if (
        operation.status != OperationStatus.RUNNING
        or operation.halt_reason is not None
        or (done and not resumed)
    ):
        return
    strategy = load_strategy(session, operation)
    assert operation.started_on is not None
    # 놓친 계산일이 있으면 그날들의 종류까지 합쳐 오늘 종가로 한 번만 계산한다
    since = max(operation.last_calculated or operation.started_on, operation.started_on)
    days = calendar.open_days(operation.started_on, today + timedelta(days=14))
    full_days, band_days = rebalance_days(strategy.rules.rebalance, days)
    due = {d for d in days if since < d <= today}
    amounts = strategy.amounts
    deposit_days = (
        monthly_dates(days, amounts.monthly_contribution_day) & due
        if amounts.monthly_contribution_day
        else set[date]()
    )
    full, band_day = resumed or bool(full_days & due), bool(band_days & due)
    operation.last_calculated = today
    operation.full_due = None
    session.add(operation)
    if not full and not band_day and not deposit_days:
        return

    broker = open_broker(session, user_id, KisMode(operation.mode))
    contribution = 0.0
    if deposit_days:
        contribution = _deposit(session, operation, strategy, max(deposit_days))
    balance = broker.balance()
    market = Market.load(session)
    codes = _codes(operation, balance)
    prices = _kis_prices(broker, market, codes, today)
    if _halt_without_price(session, operation, codes, prices):
        return
    batch = make_batch(
        session,
        operation,
        strategy,
        market,
        balance,
        prices,
        calculated_on=today,
        order_on=calendar.next_open(today),
        full=full,
        band_day=band_day,
        contribution=contribution,
        krx_checked=False,
    )
    if operation.mode == KisMode.REAL and deposit_days:
        _notify_deposit(session, operation, strategy, batch, balance)


def _deposit(
    session: Session, operation: Operation, strategy: Strategy, day: date
) -> float:
    """적립금. 모의는 예비금에서 전략의 현금으로 옮기는 가상 입금을 한 번만 기록한다."""
    amount = strategy.amounts.monthly_contribution_krw or 0
    if operation.mode == KisMode.REAL:
        return float(amount)
    record = account_record(session, operation.user_id, KisMode(operation.mode))
    if operation.last_deposit == day:
        return float(amount)
    moved = min(amount, record.reserve_krw)
    record.reserve_krw -= moved
    operation.last_deposit = day
    session.add(record)
    session.add(operation)
    add_event(
        session,
        operation.user_id,
        "가상입금",
        f"모의 적립금 {moved:,}원을 전략의 현금으로 옮겼습니다.",
        amount=moved,
        day=day.isoformat(),
    )
    session.flush()
    return float(moved)


def _notify_deposit(
    session: Session,
    operation: Operation,
    strategy: Strategy,
    batch: OrderBatch | None,
    balance: Balance,
) -> None:
    spent = (
        sum(q * batch.prices[c] for c, q in batch.orders.items() if q > 0)
        if batch
        else 0.0
    )
    notify(
        session,
        operation.user_id,
        "적립일 매수 계획",
        f"전략의 적립금: {strategy.amounts.monthly_contribution_krw or 0:,}원\n"
        f"매수에 쓸 현금(예상): {spent:,.0f}원\n"
        f"지금 계좌 현금: {balance.cash:,}원\n"
        "입금했는지는 시스템이 판단하지 않습니다. 계획과 다르면 계좌를 확인해 주세요.",
    )


# --- 아침: 첫 목표, 국면 전환, 종가 대조 -------------------------------------------


def after_morning(
    session: Session,
    as_of: date,
    today: date,
    judgement: Judgement | None,
    open_broker: OpenBroker,
) -> list[str]:
    """전 영업일(as_of)의 KRX 시세가 들어오고 국면 판단이 끝난 뒤, 오늘 낼 주문을 정한다."""
    user_ids = session.exec(
        select(Operation.user_id).where(
            col(Operation.status).in_(
                [OperationStatus.STARTING, OperationStatus.RUNNING]
            )
        )
    ).all()
    if not user_ids:
        return []
    market = Market.load(session)
    problems: list[str] = []
    for user_id in user_ids:
        try:
            _morning_user(
                session, user_id, market, as_of, today, judgement, open_broker
            )
            session.commit()
        except (BrokerError, CredentialError, CryptoError) as e:
            session.rollback()
            problems.append(f"사용자 {user_id} 아침 계산: {e}")
    return problems


def postpone_starts(session: Session, today: date) -> None:
    """데이터가 들어오지 않은 날은 시작을 계산하지 않고 계산일을 오늘로 넘긴다."""
    for operation in session.exec(
        select(Operation)
        .where(
            Operation.status == OperationStatus.STARTING,
            col(Operation.started_on) < today,
        )
        .with_for_update()
    ):
        operation.started_on = today
        session.add(operation)
    session.commit()


def _morning_user(
    session: Session,
    user_id: int,
    market: Market,
    as_of: date,
    today: date,
    judgement: Judgement | None,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    if operation.status == OperationStatus.STARTING:
        starting = operation.started_on is not None and operation.started_on <= as_of
        if starting and operation.halt_reason is None:
            _first_target(
                session, operation, market, as_of, today, judgement, open_broker
            )
        return
    if operation.status != OperationStatus.RUNNING:
        return
    changed = _follow_regimes(
        session, operation, market, as_of, judgement, open_broker
    ) or _use_wanted_etfs(session, operation, market, as_of)
    batch = active_batch(session, user_id)
    if operation.halt_reason is not None:
        return  # 목표만 바꾸고 주문은 재개할 때 계산한다
    stale = batch and batch.calculated_on == as_of and not batch.krx_checked
    if not changed and not stale:
        return
    broker = open_broker(session, user_id, KisMode(operation.mode))
    balance = broker.balance()
    codes = _codes(operation, balance)
    prices = krx_prices(market, codes, as_of)
    if _halt_without_price(session, operation, codes, prices):
        return
    if not changed:
        assert batch is not None
        if all(batch.prices.get(c) == p for c, p in prices.items()):
            batch.krx_checked = True
            session.add(batch)
            return
    kind = BatchKind.FULL if changed or batch is None else BatchKind(batch.kind)
    make_batch(
        session,
        operation,
        load_strategy(session, operation),
        market,
        balance,
        prices,
        calculated_on=as_of,
        order_on=today,
        full=kind == BatchKind.FULL,
        band_day=kind == BatchKind.BAND,
        contribution=batch.contribution if batch else 0.0,
        krx_checked=True,
    )


def _selector(market: Market, strategy: Strategy) -> Selector:
    policy = load_policy()
    return Selector(
        market.panel,
        strategy,
        load_universe_rules(),
        policy.construction.selection_weeks,
        policy.ranking,
    )


def _first_target(
    session: Session,
    operation: Operation,
    market: Market,
    as_of: date,
    today: date,
    judgement: Judgement | None,
    open_broker: OpenBroker,
) -> None:
    """운용 시작일 데이터로 시작 비중을 다시 만들고, 그때의 국면을 반영한다."""
    strategy = load_strategy(session, operation)
    selector = _selector(market, strategy)
    universe = selector.universe(market.panel.day_index(as_of))
    broker = open_broker(session, operation.user_id, KisMode(operation.mode))
    balance = broker.balance()
    if balance.positions:
        halt(
            session,
            operation,
            HaltReason.ANOMALY,
            "운용을 시작하는 계좌에 종목이 있습니다. 현금만 있어야 시작할 수 있습니다: "
            + ", ".join(market.name(c) for c in sorted(balance.positions)),
        )
        return
    try:
        slots = selector.start_slots(universe)
    except (SelectionError, ConstructionError) as e:
        halt(
            session, operation, HaltReason.ANOMALY, f"시작 비중을 만들 수 없습니다: {e}"
        )
        return
    if judgement and operation.macro_enabled:
        slots, record = apply_regimes(
            _context(session, selector, universe, judgement, market),
            slots,
            judgement,
            {},
            starting=True,
        )
        operation.regimes = {a.value: n for a, n in record.regime_to.items()}
        operation.regime_since = as_of
        add_event(
            session,
            operation.user_id,
            "국면전환",
            "운용을 시작하며 지금 국면으로 첫 목표 비중을 정했습니다.",
            switch=record.model_dump(mode="json"),
        )
    operation.slots = dump_slots(slots)
    operation.status = OperationStatus.RUNNING
    operation.started_on = as_of
    operation.last_calculated = as_of
    session.add(operation)
    prices = krx_prices(market, _codes(operation, balance), as_of)
    make_batch(
        session,
        operation,
        strategy,
        market,
        balance,
        prices,
        calculated_on=as_of,
        order_on=today,
        full=True,
        krx_checked=True,
    )
    _notify_first_target(session, operation, strategy, market, slots)


def _notify_first_target(
    session: Session,
    operation: Operation,
    strategy: Strategy,
    market: Market,
    slots: Sequence[Slot],
) -> None:
    before = strategy.target_weights()
    after = {c: w for c, w in with_cash(slots).items() if c != CASH}
    changed = [
        f"- {market.name(c)}: {before.get(c, 0):.0%} → {after.get(c, 0):.0%}"
        for c in dict.fromkeys([*before, *after])
        if before.get(c, 0) != after.get(c, 0)
    ]
    text = (
        "첫 목표 비중이 확인하신 전략 비중과 다릅니다. 시작한 날의 데이터와 국면으로 "
        "다시 정했기 때문입니다.\n" + "\n".join(changed)
        if changed
        else "첫 목표 비중은 확인하신 전략 비중과 같습니다."
    )
    notify(
        session,
        operation.user_id,
        "운용을 시작합니다",
        f"{text}\n오늘 14:30부터 주문합니다.",
    )


def _context(
    session: Session,
    selector: Selector,
    universe: Any,
    judgement: Judgement,
    market: Market,
) -> SwitchContext:
    return SwitchContext(
        selector=selector,
        universe=universe,
        view=load_indicators(session).view(judgement.as_of, judgement.judged_at),
        policy=load_policy().macro,
        costs=market.costs,
    )


def _follow_regimes(
    session: Session,
    operation: Operation,
    market: Market,
    as_of: date,
    judgement: Judgement | None,
    open_broker: OpenBroker,
) -> bool:
    """국면이 바뀌었으면 새 목표 비중을 정한다. 정지 중에도 목표는 바꾼다."""
    if judgement is None or not operation.macro_enabled:
        return False
    # 앞의 판단을 놓친 운용도 따라잡도록, 어제 국면이 아니라 이 운용이 따르던 국면과 비교한다
    judgement = judgement.model_copy(
        update={"before": Regimes.from_names(operation.regimes)}
    )
    if not judgement.changed_axes:
        return False
    strategy = load_strategy(session, operation)
    selector = _selector(market, strategy)
    universe = selector.universe(market.panel.day_index(as_of))
    broker = open_broker(session, operation.user_id, KisMode(operation.mode))
    slots, record = apply_regimes(
        _context(session, selector, universe, judgement, market),
        read_slots(operation),
        judgement,
        broker.balance().positions,
    )
    operation.slots = dump_slots(slots)
    operation.regimes = {a.value: n for a, n in record.regime_to.items()}
    operation.regime_since = as_of
    session.add(operation)
    notice = switch_notice(
        record, market.name, halted=operation.halt_reason is not None
    )
    fallen = [c for c in record.kept if c not in universe]
    if fallen:
        notice += "\n직접 지정하신 ETF가 선정 조건에서 벗어났습니다: " + ", ".join(
            market.name(c) for c in fallen
        )
    axes = ", ".join(f"{a.value} {record.regime_to[a]}" for a in judgement.changed_axes)
    add_event(
        session,
        operation.user_id,
        "국면전환",
        notice,
        switch=record.model_dump(mode="json"),
    )
    notify(session, operation.user_id, f"국면이 바뀌었습니다({axes})", notice)
    return True


def _use_wanted_etfs(
    session: Session, operation: Operation, market: Market, as_of: date
) -> bool:
    """대용 ETF를 담아 둔 지정 ETF가 선정 조건을 채우면 바꾼다. 빈 묶음도 다시 고른다."""
    slots = read_slots(operation)
    if not any(s.wanted or s.code is None for s in slots):
        return False
    selector = _selector(market, load_strategy(session, operation))
    universe = selector.universe(market.panel.day_index(as_of))
    changed = False
    for i, slot in enumerate(slots):
        if slot.wanted and slot.wanted in universe:
            slots[i] = replace(slot, code=slot.wanted, wanted=None)
            changed = True
        elif slot.code is None:
            used = [s.code for s in slots if s.code]
            code = selector.pick(universe, slot.group, used)
            if code:
                slots[i] = replace(slot, code=code)
                changed = True
    if changed:
        operation.slots = dump_slots(slots)
        session.add(operation)
    return changed


def is_risk_averse(operation: Operation) -> bool:
    return operation.regimes.get(Axis.RISK.value) == "회피"


def order_day(calendar: MarketCalendar, now: datetime) -> date:
    """지금 고른 청산 매도를 낼 날. 오늘 주문 시각 전이면 오늘이다."""
    start = load_policy().trading.sell_from
    if calendar.is_open(now.date()) and now.time() < start:
        return now.date()
    return calendar.next_open(now.date())
