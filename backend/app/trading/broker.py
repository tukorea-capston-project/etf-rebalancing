"""증권사 계좌에 하는 일. 주문 로직은 이 인터페이스만 알고, 테스트는 가짜를 쓴다."""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

from app.portfolio.rebalance import Position


class BrokerError(Exception):
    """KIS가 거절했거나 응답이 잘못됐다. 메시지에 자격 증명을 넣지 않는다."""


class OrderUnknownError(BrokerError):
    """주문을 보냈지만 답을 받지 못했다. 나갔는지 주문 조회로 확인해야 한다."""


class Side(StrEnum):
    BUY = "매수"
    SELL = "매도"


@dataclass(frozen=True)
class Balance:
    cash: int  # 결제 예정 금액까지 반영한 현금
    positions: dict[str, Position]


@dataclass(frozen=True)
class Quote:
    bid: int  # 매수1호가. 0이면 호가가 없다
    ask: int  # 매도1호가
    nav: float
    halted: bool


@dataclass(frozen=True)
class Component:
    code: str
    name: str
    weight: float  # ETF 순자산에서 차지하는 비중


@dataclass(frozen=True)
class Components:
    """지금 ETF가 담고 있는 종목. 받을 수 있는 것만 들어 있다(docs/market-data.md 구성종목)."""

    count: int  # 현금까지 센 전체 구성 수
    items: list[Component]


@dataclass(frozen=True)
class OrderReceipt:
    order_no: str
    branch_no: str  # 정정·취소할 때 함께 보낸다


@dataclass(frozen=True)
class BrokerOrder:
    """주문 조회의 한 줄. 정정하면 새 주문번호로 한 줄이 더 생긴다."""

    order_no: str
    origin_no: str  # 정정·취소한 원래 주문번호. 없으면 빈 문자열
    branch_no: str
    code: str
    side: Side
    quantity: int
    price: int
    filled: int
    filled_amount: int
    remaining: int


class Broker(Protocol):
    def balance(self) -> Balance: ...

    def buyable_cash(self) -> int:
        """미수 없이 살 수 있는 금액."""
        ...

    def close_price(self, code: str, day: date) -> int | None:
        """그날 종가(수정하지 않은 값). 그날 시세가 없으면 None."""
        ...

    def quote(self, code: str) -> Quote: ...

    def components(self, code: str) -> Components: ...

    def place(
        self, side: Side, code: str, quantity: int, price: int
    ) -> OrderReceipt: ...

    def amend(self, order: OrderReceipt, quantity: int, price: int) -> OrderReceipt: ...

    def cancel(self, order: OrderReceipt) -> None: ...

    def orders(self, day: date) -> list[BrokerOrder]: ...
