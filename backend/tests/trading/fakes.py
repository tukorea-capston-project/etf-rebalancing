"""가짜 증권사 계좌. KIS를 부르지 않는다."""

from dataclasses import dataclass, field, replace
from datetime import date

from sqlmodel import Session

from app.core.config import KisMode
from app.portfolio.rebalance import Position
from app.trading.broker import (
    Balance,
    BrokerError,
    BrokerOrder,
    Components,
    OrderReceipt,
    OrderUnknownError,
    Quote,
    Side,
)

FEE = 0.00015


@dataclass
class FakeBroker:
    cash: float = 100_000_000
    held: dict[str, Position] = field(default_factory=dict)
    prices: dict[str, int] = field(default_factory=dict)
    closes: dict[date, dict[str, int]] = field(default_factory=dict)
    premium: dict[str, float] = field(default_factory=dict)  # NAV 대비 호가
    halted: set[str] = field(default_factory=set)
    inside: dict[str, Components] = field(default_factory=dict)  # ETF의 구성종목
    fills: bool = True  # 주문하자마자 체결할지
    reject: set[str] = field(default_factory=set)
    lose_answer: bool = False  # 주문은 접수했지만 답을 주지 않는다
    down: bool = False
    book: list[BrokerOrder] = field(default_factory=list)
    placed: list[tuple[Side, str, int, int]] = field(default_factory=list)
    before_place: list[object] = field(default_factory=list)

    def _up(self) -> None:
        if self.down:
            raise BrokerError("KIS에 연결할 수 없습니다.")

    def balance(self) -> Balance:
        self._up()
        return Balance(int(self.cash), dict(self.held))

    def buyable_cash(self) -> int:
        locked = sum(o.remaining * o.price for o in self.book if o.side is Side.BUY) * (
            1 + FEE
        )
        return int(self.cash - locked)

    def close_price(self, code: str, day: date) -> int | None:
        self._up()
        return self.closes.get(day, self.prices).get(code)

    def quote(self, code: str) -> Quote:
        self._up()
        price = self.prices[code]
        nav = price / (1 + self.premium.get(code, 0.0))
        return Quote(price, price, nav, code in self.halted)

    def components(self, code: str) -> Components:
        self._up()
        if code not in self.inside:
            raise BrokerError("KIS 오류: 없는 종목 (TEST)")
        return self.inside[code]

    def place(self, side: Side, code: str, quantity: int, price: int) -> OrderReceipt:
        self._up()
        if code in self.reject:
            raise BrokerError("KIS 오류: 주문할 수 없는 종목 (TEST)")
        self.placed.append((side, code, quantity, price))
        number = f"{len(self.book) + 1:010d}"
        self.book.append(
            BrokerOrder(number, "", "001", code, side, quantity, price, 0, 0, quantity)
        )
        if self.fills:
            self.fill(number)
        if self.lose_answer:
            raise OrderUnknownError("답을 받지 못했다")
        return OrderReceipt(number, "001")

    def fill(self, number: str, quantity: int | None = None) -> None:
        i = next(i for i, o in enumerate(self.book) if o.order_no == number)
        order = self.book[i]
        done = min(quantity or order.remaining, order.remaining)
        self.book[i] = replace(
            order,
            filled=order.filled + done,
            filled_amount=order.filled_amount + done * order.price,
            remaining=order.remaining - done,
        )
        amount = done * order.price
        now = self.held.get(order.code, Position(0))
        if order.side is Side.BUY:
            self.cash -= amount * (1 + FEE)
            total = now.quantity + done
            average = (now.quantity * now.avg_price + amount) / total
            self.held[order.code] = Position(total, average)
        else:
            assert now.quantity >= done, "없는 종목을 팔았다"
            self.cash += amount * (1 - FEE)
            self.held[order.code] = replace(now, quantity=now.quantity - done)
        self.held = {c: p for c, p in self.held.items() if p.quantity}
        assert self.cash >= -1, "미수가 났다"

    def _close(self, number: str) -> BrokerOrder:
        i = next(i for i, o in enumerate(self.book) if o.order_no == number)
        order = self.book[i]
        if order.remaining == 0:
            raise BrokerError("KIS 오류: 정정취소할 수량이 없습니다 (TEST)")
        self.book[i] = replace(order, remaining=0)
        return order

    def amend(self, order: OrderReceipt, quantity: int, price: int) -> OrderReceipt:
        old = self._close(order.order_no)
        assert quantity == old.remaining
        number = f"{len(self.book) + 1:010d}"
        self.book.append(
            replace(
                old,
                order_no=number,
                origin_no=order.order_no,
                quantity=quantity,
                price=price,
                filled=0,
                filled_amount=0,
                remaining=quantity,
            )
        )
        if self.fills:
            self.fill(number)
        return OrderReceipt(number, "001")

    def cancel(self, order: OrderReceipt) -> None:
        old = self._close(order.order_no)
        number = f"{len(self.book) + 1:010d}"
        self.book.append(
            replace(
                old,
                order_no=number,
                origin_no=order.order_no,
                quantity=old.remaining,
                filled=0,
                filled_amount=0,
                remaining=0,
            )
        )

    def orders(self, day: date) -> list[BrokerOrder]:
        self._up()
        return list(self.book)

    def new_day(self) -> None:
        """장이 끝나면 남은 주문은 사라지고 조회에는 그날 주문만 나온다."""
        self.book.clear()


@dataclass
class FakeAccounts:
    """사용자·모드마다 다른 계좌."""

    mock: FakeBroker = field(default_factory=FakeBroker)
    real: FakeBroker = field(default_factory=FakeBroker)

    def __call__(self, session: Session, user_id: int, mode: KisMode) -> FakeBroker:
        return self.mock if mode is KisMode.MOCK else self.real
