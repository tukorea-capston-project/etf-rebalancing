"""주문 실행. 예약 작업 워커가 주문 시간에 1분마다 `run_orders`를 부른다(docs/trading.md 주문 실행).

상태는 모두 DB에 있어 워커가 언제 다시 떠도 이어서 한다. 주문은 보내기 전에 "보낼예정"으로 커밋하고,
답을 받지 못한 주문은 KIS 주문 조회로 확인한 뒤에만 다시 보낸다.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pydantic import ValidationError
from sqlmodel import Session, col, select

from app.backtest.service import load_backtest_config
from app.core.clock import now_utc
from app.core.config import KisMode, Settings
from app.core.crypto import CryptoError
from app.market_data.calendar import MarketCalendar
from app.portfolio.costs import CostModel
from app.portfolio.rebalance import Position, shrink_buys
from app.strategy.config import TradingPolicy, load_policy
from app.trading.broker import (
    Balance,
    Broker,
    BrokerError,
    BrokerOrder,
    OrderReceipt,
    OrderUnknownError,
    Quote,
    Side,
)
from app.trading.credentials import CredentialError, OpenBroker
from app.trading.lifecycle import finish_liquidation
from app.trading.models import (
    BatchKind,
    BatchStatus,
    HaltReason,
    Operation,
    OperationStatus,
    OrderBatch,
    OrderStatus,
    TradeOrder,
)
from app.trading.planning import Market, load_strategy
from app.trading.records import (
    ACTIVE,
    account_record,
    add_event,
    halt,
    lock_operation,
    notify,
)

logger = logging.getLogger(__name__)

# 답을 받지 못한 주문이 조회에 나타날 시간을 준 뒤에 다시 보낸다
_RESEND_AFTER = timedelta(seconds=50)


class _HaltedError(Exception):
    """주문을 보내는 사이에 정지됐다."""


def run_orders(
    session: Session,
    now: datetime,
    settings: Settings,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> list[str]:
    """진행 중인 주문 묶음을 한 단계씩 나아가게 한다. now는 한국 시간이다."""
    batches = session.exec(
        select(OrderBatch.id, OrderBatch.user_id)
        .where(col(OrderBatch.status).in_(ACTIVE), OrderBatch.order_on <= now.date())
        .order_by(col(OrderBatch.id))
    ).all()
    problems: list[str] = []
    for batch_id, user_id in batches:
        assert batch_id is not None
        try:
            _advance(session, batch_id, user_id, now, settings, calendar, open_broker)
            session.commit()
        except _HaltedError:
            session.rollback()  # 다음 번에 남은 주문을 취소한다
        except (BrokerError, CredentialError, CryptoError) as e:
            session.rollback()
            problems.append(f"사용자 {user_id} 주문: {e}")
            _note_problem(session, batch_id, str(e))
    return problems


def _note_problem(session: Session, batch_id: int, error: str) -> None:
    """같은 오류가 1분마다 이어져도 알림은 한 번만 보낸다."""
    batch = session.get(OrderBatch, batch_id)
    if batch is None or batch.note == error:
        return
    batch.note = error
    session.add(batch)
    notify(
        session,
        batch.user_id,
        "주문을 진행하지 못하고 있습니다",
        f"{error}\n주문 시간 안에 풀리면 이어서 주문하고, 아니면 다음 영업일에 다시 냅니다.",
    )
    session.commit()


def _advance(
    session: Session,
    batch_id: int,
    user_id: int,
    now: datetime,
    settings: Settings,
    calendar: MarketCalendar,
    open_broker: OpenBroker,
) -> None:
    operation = lock_operation(session, user_id)
    batch = session.get(OrderBatch, batch_id, populate_existing=True)
    if batch is None or batch.status not in ACTIVE:
        return
    policy, time = load_policy().trading, now.time()

    if batch.status == BatchStatus.WAITING:
        if operation.halt_reason is not None:
            batch.status = BatchStatus.DISCARDED
            session.add(batch)
            return
        if batch.order_on < now.date() or time >= policy.buy_cancel:
            # 주문 시각을 놓쳤다
            open_now = calendar.is_open(now.date()) and time < policy.sell_from
            batch.order_on = now.date() if open_now else calendar.next_open(now.date())
            session.add(batch)
            return
        if time < policy.sell_from:
            return

    if operation.mode == KisMode.REAL and not settings.real_trading_enabled:
        halt(
            session,
            operation,
            HaltReason.SERVER,
            "서버의 실전 스위치가 꺼져 있어 실전 주문을 보내지 않습니다.",
        )

    broker = open_broker(session, user_id, KisMode(batch.mode))
    run = _Run(session, operation, batch, broker, policy, now)
    if batch.status == BatchStatus.WAITING:
        if operation.halt_reason is not None:
            return
        balance = broker.balance()
        problem = _find_anomaly(session, operation, batch, balance)
        if problem:
            text, mismatch = problem
            halt(session, operation, HaltReason.ANOMALY, text, mismatch=mismatch)
            return
        batch.status = BatchStatus.SELLING
        batch.note = None
        session.add(batch)
    else:
        run.sync()
        if batch.order_on < now.date():
            run.close_yesterday()
            _finish(run, calendar)
            return
        if operation.halt_reason is not None:
            if run.cancel_open():
                batch.status = BatchStatus.DISCARDED
                session.add(batch)
            return

    if batch.status == BatchStatus.SELLING:
        if time < policy.sell_cancel:
            run.sell()
            finished = run.side_done(Side.SELL)
        else:
            finished = run.cancel_open()
        if not finished:
            return
        batch.status = BatchStatus.BUYING
        session.add(batch)
    if time < policy.buy_cancel:
        run.buy()
        finished = run.side_done(Side.BUY)
    else:
        finished = run.cancel_open()
    if finished:
        _finish(run, calendar)


# --- 이상 감지 ------------------------------------------------------------------


def _find_anomaly(
    session: Session, operation: Operation, batch: OrderBatch, balance: Balance
) -> tuple[str, bool] | None:
    """(이유, 계좌 불일치인지). 하나라도 걸리면 그 회차 주문을 하나도 보내지 않는다."""
    if batch.kind != BatchKind.LIQUIDATION:
        try:
            load_strategy(session, operation)
        except ValidationError:
            return "전략이 형식 검사를 통과하지 못했습니다.", False
        if not batch.weights or not 0 < round(sum(batch.weights.values()), 6) <= 1:
            return "목표 비중 합계가 100%가 아닙니다.", False
    codes = {*batch.orders, *batch.weights, *balance.positions}
    # 계산한 뒤 계좌에 생긴 종목은 아래 계좌 검사에서 알린다
    missing = [
        c for c in codes - balance.positions.keys() if batch.prices.get(c, 0) <= 0
    ]
    if missing:
        return f"종가를 알 수 없는 ETF가 있습니다: {', '.join(sorted(missing))}", False
    record = account_record(session, operation.user_id, KisMode(operation.mode))
    actual = {c: p.quantity for c, p in balance.positions.items()}
    if actual != record.holdings:
        return (
            "계좌의 보유 종목이 시스템의 기록과 다릅니다: "
            + describe_difference(record.holdings, actual),
            True,
        )
    limit = operation.max_sell_ratio
    if limit is not None and batch.kind != BatchKind.LIQUIDATION:
        sold = sum(-q * batch.prices[c] for c, q in batch.orders.items() if q < 0)
        if sold > batch.total_krw * limit:
            return (
                f"이번 매도 금액({sold:,.0f}원)이 평가액의 {limit:.0%}를 넘습니다.",
                False,
            )
    return None


def describe_difference(recorded: Mapping[str, int], actual: Mapping[str, int]) -> str:
    return ", ".join(
        f"{c} 기록 {recorded.get(c, 0)}주·계좌 {actual.get(c, 0)}주"
        for c in sorted({*recorded, *actual})
        if recorded.get(c, 0) != actual.get(c, 0)
    )


# --- 주문 -----------------------------------------------------------------------


@dataclass
class _Run:
    session: Session
    operation: Operation
    batch: OrderBatch
    broker: Broker
    policy: TradingPolicy
    now: datetime

    def orders(self) -> list[TradeOrder]:
        return list(
            self.session.exec(
                select(TradeOrder)
                .where(TradeOrder.batch_id == self.batch.id)
                .order_by(col(TradeOrder.id))
            )
        )

    def open_orders(self) -> list[TradeOrder]:
        return [
            o
            for o in self.orders()
            if o.status in (OrderStatus.PLANNED, OrderStatus.SENT)
        ]

    def left(self, code: str) -> int:
        """아직 주문하지 않은 수량. 거부된 ETF는 오늘 다시 내지 않는다."""
        mine = [o for o in self.orders() if o.code == code]
        if any(o.status == OrderStatus.REJECTED for o in mine):
            return 0
        waiting = sum(
            o.quantity - o.filled
            for o in mine
            if o.status in (OrderStatus.PLANNED, OrderStatus.SENT)
        )
        return abs(self.batch.orders[code]) - sum(o.filled for o in mine) - waiting

    def codes(self, side: Side) -> list[str]:
        sign = 1 if side is Side.BUY else -1
        return sorted(c for c, q in self.batch.orders.items() if q * sign > 0)

    def side_done(self, side: Side) -> bool:
        """그쪽에서 더 할 일이 없는지. 거래정지 ETF는 기다리지 않고 다음 영업일로 넘긴다."""
        if self.open_orders():
            return False
        return all(
            self.left(c) <= 0 or (side is Side.SELL and self.broker.quote(c).halted)
            for c in self.codes(side)
        )

    # --- 체결 확인 ---

    def sync(self) -> None:
        """KIS 주문 조회로 체결 수량과 내부 보유 기록을 맞춘다."""
        mine = self.open_orders()
        if not mine:
            return
        rows = self.broker.orders(self.batch.order_on)
        known = self._known_numbers()
        for order in mine:
            if order.status == OrderStatus.PLANNED and not self._adopt(
                order, rows, known
            ):
                continue
            self._update(order, rows)
        self.session.flush()

    def _known_numbers(self) -> set[str]:
        """그날 이 사용자가 낸 주문번호 전체."""
        lists = self.session.exec(
            select(TradeOrder.order_nos)
            .join(OrderBatch, col(OrderBatch.id) == col(TradeOrder.batch_id))
            .where(
                OrderBatch.user_id == self.batch.user_id,
                OrderBatch.mode == self.batch.mode,
                OrderBatch.order_on == self.batch.order_on,
            )
        )
        return {number for numbers in lists for number in numbers}

    def _adopt(
        self, order: TradeOrder, rows: Sequence[BrokerOrder], known: set[str]
    ) -> bool:
        """답을 받지 못한 주문이 실제로 나갔는지 찾는다."""
        for row in rows:
            if (
                row.order_no not in known
                and not row.origin_no
                and (row.code, row.side.value, row.quantity, row.price)
                == (order.code, order.side, order.quantity, order.price)
            ):
                order.order_nos = [row.order_no]
                order.branch_no = row.branch_no
                order.status = OrderStatus.SENT
                known.add(row.order_no)
                return True
        return False

    def _update(self, order: TradeOrder, rows: Sequence[BrokerOrder]) -> None:
        # 정정하면 원주문번호를 가리키는 새 주문이 생긴다
        numbers = list(order.order_nos)
        for row in sorted(rows, key=lambda r: r.order_no):
            if row.origin_no in numbers and row.order_no not in numbers:
                numbers.append(row.order_no)
        chain = [r for r in rows if r.order_no in numbers]
        filled = sum(r.filled for r in chain)
        if filled > order.filled:
            self._record_fill(order, filled - order.filled)
        order.filled = max(filled, order.filled)
        order.filled_amount = sum(r.filled_amount for r in chain)
        order.order_nos = numbers
        seen = {r.order_no for r in chain}
        if order.filled >= order.quantity or (
            set(numbers) <= seen and all(r.remaining == 0 for r in chain)
        ):
            order.status = OrderStatus.CLOSED
        self.session.add(order)

    def _record_fill(self, order: TradeOrder, quantity: int) -> None:
        record = account_record(
            self.session, self.batch.user_id, KisMode(self.batch.mode)
        )
        change = quantity if order.side == Side.BUY else -quantity
        held = record.holdings.get(order.code, 0) + change
        holdings = {**record.holdings, order.code: held}
        record.holdings = {c: q for c, q in holdings.items() if q != 0}
        self.session.add(record)

    # --- 보내기 ---

    def sell(self) -> None:
        for order in self.open_orders():
            self._refresh(order, self.broker.quote(order.code).bid)
        for code in self.codes(Side.SELL):
            quantity = self.left(code)
            if quantity <= 0:
                continue
            quote = self.broker.quote(code)
            if not quote.halted and quote.bid > 0:
                self._place(Side.SELL, code, quantity, quote.bid)

    def buy(self) -> None:
        for order in self.open_orders():
            quote = self.broker.quote(order.code)
            if quote.ask > order.price and not self._affordable(order, quote.ask):
                # 오른 가격으로는 돈이 모자란다. 취소하고 다음 확인 때 수량을 줄여 다시 낸다
                self._cancel(order)
            elif self._allowed(quote):
                self._refresh(order, quote.ask)
        wanted = {c: q for c in self.codes(Side.BUY) if (q := self.left(c)) > 0}
        if not wanted:
            return
        quotes = {c: self.broker.quote(c) for c in wanted}
        priced = {c: q for c, q in wanted.items() if quotes[c].ask > 0}
        fitted = self._fit_cash(priced, quotes)
        for code, quantity in priced.items():
            # 돈이 모자라 줄인 수량은 다음 날로 넘기지 않는다
            cut = quantity - fitted.get(code, 0)
            if cut:
                self.batch.orders = {
                    **self.batch.orders,
                    code: self.batch.orders[code] - cut,
                }
                self.session.add(self.batch)
        for code, quantity in fitted.items():
            if self._allowed(quotes[code]):
                self._place(Side.BUY, code, quantity, quotes[code].ask)

    def _allowed(self, quote: Quote) -> bool:
        """거래정지이거나 NAV보다 많이 비싸면 매수를 보류하고 1분 뒤 다시 본다."""
        if quote.halted or quote.ask <= 0 or quote.nav <= 0:
            return False
        return quote.ask <= quote.nav * (1 + self.policy.max_premium)

    def _cash(self) -> int:
        """미수 없이 전략이 쓸 수 있는 금액. 나가 있는 매수 주문의 금액은 KIS가 이미 뺐다."""
        cash = self.broker.buyable_cash()
        if self.batch.mode == KisMode.MOCK:
            record = account_record(self.session, self.batch.user_id, KisMode.MOCK)
            cash -= record.reserve_krw
        return max(cash, 0)

    def _affordable(self, order: TradeOrder, price: int) -> bool:
        extra = (price - order.price) * (order.quantity - order.filled)
        return extra * (1 + load_backtest_config().fee_rate) <= self._cash()

    def _fit_cash(
        self, wanted: Mapping[str, int], quotes: Mapping[str, Quote]
    ) -> dict[str, int]:
        balance = self.broker.balance()
        prices = {
            **self.batch.prices,
            **{c: float(q.ask) for c, q in quotes.items() if q.ask > 0},
        }
        positions = {c: p for c, p in balance.positions.items() if c in prices}
        for code in wanted:
            positions.setdefault(code, Position(0))
        # 주문 가격이 정해져 있어 슬리피지는 더하지 않는다
        costs = CostModel(load_backtest_config().fee_rate, 0.0)
        return shrink_buys(
            wanted, positions, self._cash(), prices, self.batch.weights, costs
        )

    def _refresh(self, order: TradeOrder, price: int) -> None:
        """남은 수량을 지금의 상대 1호가로 정정한다."""
        if order.status == OrderStatus.PLANNED:
            if now_utc() - order.created_at >= _RESEND_AFTER:
                self._send(order, price or order.price)
            return
        if price <= 0 or price == order.price:
            return
        self._check_running()
        receipt = self.broker.amend(
            OrderReceipt(order.order_nos[-1], order.branch_no),
            order.quantity - order.filled,
            price,
        )
        order.order_nos = [*order.order_nos, receipt.order_no]
        order.price = price
        self.session.add(order)
        self.session.commit()

    def _place(self, side: Side, code: str, quantity: int, price: int) -> None:
        assert self.batch.id is not None
        order = TradeOrder(
            batch_id=self.batch.id,
            code=code,
            side=side.value,
            quantity=quantity,
            price=price,
            order_nos=[],
            created_at=now_utc(),
        )
        self._send(order, price)

    def _send(self, order: TradeOrder, price: int) -> None:
        order.price = price
        order.created_at = now_utc()
        self.session.add(order)
        self.session.commit()  # 보내기 전에 남긴다
        self._check_running()
        try:
            receipt = self.broker.place(
                Side(order.side), order.code, order.quantity, price
            )
        except OrderUnknownError:
            return  # "보낼예정"으로 남겨 두고 다음 번에 주문 조회로 확인한다
        except BrokerError as e:
            order.status = OrderStatus.REJECTED
            order.error = str(e)
        else:
            order.status = OrderStatus.SENT
            order.order_nos = [receipt.order_no]
            order.branch_no = receipt.branch_no
        self.session.add(order)
        self.session.commit()

    def _check_running(self) -> None:
        """보내기 직전에 다시 잠그고 정지됐는지 본다."""
        self.operation = lock_operation(self.session, self.batch.user_id)
        if self.operation.halt_reason is not None:
            raise _HaltedError

    # --- 취소 ---

    def cancel_open(self) -> bool:
        """남은 주문을 취소한다. 열린 주문이 없으면 True."""
        for order in self.open_orders():
            if order.status == OrderStatus.SENT:
                self._cancel(order)
            elif now_utc() - order.created_at >= _RESEND_AFTER:
                # 조회에 나타나지 않았으므로 나가지 않은 주문이다
                order.status = OrderStatus.CLOSED
                self.session.add(order)
        self.session.flush()
        return not self.open_orders()

    def _cancel(self, order: TradeOrder) -> None:
        try:
            self.broker.cancel(OrderReceipt(order.order_nos[-1], order.branch_no))
        except OrderUnknownError:
            pass  # 다음 번 조회에서 취소됐는지 확인한다
        except BrokerError as e:
            # 그 사이 모두 체결됐거나 이미 취소된 주문은 KIS가 거절한다. 다음 조회에서 드러난다
            logger.warning("주문 취소 실패: %s", e)

    def close_yesterday(self) -> None:
        """지난 날의 주문은 장이 끝나 더 체결되지 않는다."""
        for order in self.open_orders():
            order.status = OrderStatus.CLOSED
            self.session.add(order)
        self.session.flush()


# --- 마무리 ----------------------------------------------------------------------


def _finish(run: _Run, calendar: MarketCalendar) -> None:
    """남은 수량을 다음 영업일로 넘기고 결과를 알린다."""
    session, batch, operation = run.session, run.batch, run.operation
    orders = run.orders()
    leftover: dict[str, int] = {}
    for code, quantity in batch.orders.items():
        filled = sum(o.filled for o in orders if o.code == code)
        if rest := abs(quantity) - filled:
            leftover[code] = rest if quantity > 0 else -rest
    batch.status = BatchStatus.DONE
    session.add(batch)
    following = calendar.next_open(run.now.date())
    if leftover:
        session.add(
            OrderBatch(
                user_id=batch.user_id,
                mode=batch.mode,
                kind=batch.kind,
                calculated_on=batch.calculated_on,
                order_on=following,
                orders=leftover,
                prices=batch.prices,
                weights=batch.weights,
                total_krw=batch.total_krw,
                contribution=batch.contribution,
                krx_checked=True,
                created_at=now_utc(),
                note="전 영업일에 체결되지 않은 수량",
            )
        )
    _notify_result(session, batch, orders, leftover, following)
    if operation.status == OperationStatus.LIQUIDATING and not leftover:
        record = account_record(session, operation.user_id, KisMode(operation.mode))
        if not record.holdings:
            finish_liquidation(session, operation, calendar, run.now)


def _notify_result(
    session: Session,
    batch: OrderBatch,
    orders: Sequence[TradeOrder],
    leftover: Mapping[str, int],
    following: date,
) -> None:
    market = Market.load(session)
    lines: list[str] = []
    for order in orders:
        if order.filled:
            average = order.filled_amount / order.filled
            lines.append(
                f"- {order.side} {market.name(order.code)} {order.filled}주"
                f"(평균 {average:,.0f}원)"
            )
        if order.error:
            lines.append(f"- 거부 {market.name(order.code)}: {order.error}")
    text = "체결된 주문\n" + ("\n".join(lines) or "- 없음")
    if leftover:
        text += f"\n다음 영업일({following:%m.%d})에 다시 낼 수량\n" + "\n".join(
            f"- {'매수' if q > 0 else '매도'} {market.name(c)} {abs(q)}주"
            for c, q in leftover.items()
        )
    add_event(session, batch.user_id, "주문결과", text, batch_id=batch.id)
    notify(session, batch.user_id, f"주문 결과({batch.kind})", text)


def cancel_user_orders(
    session: Session, user_id: int, now: datetime, open_broker: OpenBroker
) -> bool:
    """정지한 사용자의 나가 있는 주문을 바로 취소한다. 다 취소했으면 True.

    실패해도 워커가 1분마다 다시 취소한다.
    """
    operation = lock_operation(session, user_id)
    batches = session.exec(
        select(OrderBatch).where(
            OrderBatch.user_id == user_id,
            col(OrderBatch.status).in_([BatchStatus.SELLING, BatchStatus.BUYING]),
        )
    ).all()
    done = True
    for batch in batches:
        broker = open_broker(session, user_id, KisMode(batch.mode))
        run = _Run(session, operation, batch, broker, load_policy().trading, now)
        run.sync()
        if not run.cancel_open():
            run.sync()  # 취소가 바로 반영됐는지 한 번 더 본다
        if run.open_orders():
            done = False
        else:
            batch.status = BatchStatus.DISCARDED
            session.add(batch)
    session.commit()
    return done
