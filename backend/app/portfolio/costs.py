"""매매 비용과 세금. 설계는 docs/backtest.md 비용·세금.

매매차익 세금은 근사다. 과표기준가 출처가 생기면 `gains_tax`만 바꾼다.
"""

from collections.abc import Collection
from dataclasses import dataclass, field

# 분배금 원천징수와 기타 ETF 매매차익의 세율(배당소득세 14% + 지방소득세 1.4%)
TAX_RATE = 0.154


def gains_tax(gain: float, *, taxable: bool) -> float:
    """매도 한 건의 매매차익 세금. 이익일 때만 내고 다른 손실과 상계하지 않는다."""
    return gain * TAX_RATE if taxable and gain > 0 else 0.0


@dataclass(frozen=True)
class SellResult:
    amount: float  # 체결가(슬리피지 반영) × 수량
    fee: float
    tax: float

    @property
    def proceeds(self) -> float:
        return self.amount - self.fee - self.tax


@dataclass(frozen=True)
class CostModel:
    fee_rate: float
    slippage: float
    # 매매차익이 비과세인 국내주식형 ETF. 여기 없는 ETF는 과세(기타)로 본다.
    tax_free_codes: Collection[str] = field(default_factory=frozenset)

    def buy_price(self, price: float) -> float:
        return price * (1 + self.slippage)

    def sell_price(self, price: float) -> float:
        return price * (1 - self.slippage)

    def buy_cost(self, price: float, quantity: int) -> float:
        """매수에 드는 돈(수수료·슬리피지 포함)."""
        return self.buy_price(price) * quantity * (1 + self.fee_rate)

    def sell(
        self, code: str, price: float, quantity: int, avg_price: float
    ) -> SellResult:
        fill = self.sell_price(price)
        amount = fill * quantity
        tax = gains_tax(
            (fill - avg_price) * quantity, taxable=code not in self.tax_free_codes
        )
        return SellResult(amount=amount, fee=amount * self.fee_rate, tax=tax)
