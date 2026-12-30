"""백테스트의 가상 계좌. 체결, 분배금, 상환과 비용 기록을 맡는다. 규칙은 docs/backtest.md."""

from collections import Counter
from collections.abc import Mapping
from datetime import date

from pydantic import BaseModel

from app.portfolio.costs import TAX_RATE, CostModel
from app.portfolio.rebalance import Position, RebalanceKind, shrink_buys


class Costs(BaseModel):
    fee: float = 0.0
    slippage: float = 0.0
    distribution_tax: float = 0.0
    gains_tax: float = 0.0


class Trade(BaseModel):
    day: date
    code: str
    quantity: int  # 매수는 양수, 매도는 음수
    price: float  # 체결가(슬리피지 반영)
    reason: str  # 전체 / 밴드 / 적립금매수 / 분배금 / 상환


class Ledger:
    def __init__(self, cash: float, costs: CostModel) -> None:
        self.cash = cash
        self.costs = costs
        self.positions: dict[str, Position] = {}
        self.spent = Costs()
        self.trades: list[Trade] = []
        self.rebalances: Counter[RebalanceKind] = Counter()
        self.bought = 0.0
        self.sold = 0.0

    def quantity(self, code: str) -> int:
        position = self.positions.get(code)
        return position.quantity if position else 0

    def value(self, prices: Mapping[str, float]) -> float:
        return self.cash + sum(
            p.quantity * prices[c] for c, p in self.positions.items()
        )

    def _buy(
        self, day: date, code: str, price: float, quantity: int, reason: str
    ) -> None:
        fill = self.costs.buy_price(price)
        amount = fill * quantity
        fee = amount * self.costs.fee_rate
        old = self.positions.get(code, Position(0))
        total = old.quantity + quantity
        # 이동평균 매수 단가. 수수료는 넣지 않는다
        average = (old.avg_price * old.quantity + amount) / total
        self.positions[code] = Position(total, average)
        self.cash -= amount + fee
        self.bought += amount
        self.spent.fee += fee
        self.spent.slippage += (fill - price) * quantity
        self.trades.append(
            Trade(day=day, code=code, quantity=quantity, price=fill, reason=reason)
        )

    def _sell(
        self, day: date, code: str, price: float, quantity: int, reason: str
    ) -> None:
        old = self.positions[code]
        result = self.costs.sell(code, price, quantity, old.avg_price)
        self._reduce(code, quantity)
        self.cash += result.proceeds
        self.sold += result.amount
        self.spent.fee += result.fee
        self.spent.slippage += price * quantity - result.amount
        self.spent.gains_tax += result.tax
        self.trades.append(
            Trade(
                day=day,
                code=code,
                quantity=-quantity,
                price=self.costs.sell_price(price),
                reason=reason,
            )
        )

    def _reduce(self, code: str, quantity: int) -> None:
        old = self.positions[code]
        if old.quantity == quantity:
            del self.positions[code]
        else:
            self.positions[code] = Position(old.quantity - quantity, old.avg_price)

    def execute(
        self,
        day: date,
        orders: Mapping[str, int],
        prices: Mapping[str, float],
        weights: Mapping[str, float],
        reason: RebalanceKind,
    ) -> None:
        """매도를 먼저 하고 그 대금으로 산다. 돈이 모자라면 매수를 줄인다."""
        fitted = shrink_buys(
            orders, self.positions, self.cash, prices, weights, self.costs
        )
        for code, quantity in sorted(fitted.items(), key=lambda x: (x[1] > 0, x[0])):
            if quantity < 0:
                self._sell(day, code, prices[code], -quantity, reason)
            else:
                self._buy(day, code, prices[code], quantity, reason)

    def receive_distribution(self, per_share: float, quantity: int) -> float:
        """분배금을 세금을 떼고 현금으로 받는다. 받은 금액을 돌려준다."""
        gross = per_share * quantity
        tax = gross * TAX_RATE
        self.cash += gross - tax
        self.spent.distribution_tax += tax
        return gross - tax

    def reinvest(self, day: date, code: str, price: float, amount: float) -> None:
        """받은 분배금으로 그 ETF를 1주 단위로 다시 산다. 남은 돈은 현금으로 둔다."""
        quantity = int(min(amount, self.cash) / self.costs.buy_cost(price, 1))
        if quantity > 0:
            self._buy(day, code, price, quantity, "분배금")

    def redeem(self, day: date, code: str, nav: float) -> None:
        """상장폐지 상환. 수수료·슬리피지는 없고 매매차익 세금만 계산한다."""
        position = self.positions[code]
        no_cost = CostModel(0, 0, self.costs.tax_free_codes)
        result = no_cost.sell(code, nav, position.quantity, position.avg_price)
        del self.positions[code]
        self.cash += result.proceeds
        self.spent.gains_tax += result.tax
        self.trades.append(
            Trade(
                day=day,
                code=code,
                quantity=-position.quantity,
                price=nav,
                reason="상환",
            )
        )
