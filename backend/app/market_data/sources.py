"""수집 출처의 인터페이스와 출처가 돌려주는 값, 실행 결과.

수집 로직은 출처(KRX, yfinance, ECOS, 공공데이터포털)를 아래 Protocol로만 다룬다. 출처를 바꿔도
수집 로직은 고치지 않는다.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from app.market_data.models import CollectionStatus

if TYPE_CHECKING:
    from app.market_data.bok import Meeting, Statement


@dataclass(frozen=True)
class DailyQuote:
    """하루치 ETF 시세 한 행. 휴장일 행은 close가 None이다."""

    trade_date: date
    code: str
    name: str
    close: int | None
    change: int | None = None
    change_rate: Decimal | None = None
    nav: Decimal | None = None
    open: int | None = None
    high: int | None = None
    low: int | None = None
    volume: int | None = None
    trade_value: int | None = None
    market_cap: int | None = None
    net_assets: int | None = None
    listed_shares: int | None = None
    index_name: str | None = None
    index_close: Decimal | None = None
    index_change: Decimal | None = None
    index_change_rate: Decimal | None = None


@dataclass(frozen=True)
class Distribution:
    ex_date: date  # 분배락일
    amount: Decimal  # 주당 분배금(세전, 원)


@dataclass(frozen=True)
class IndicatorPoint:
    period: date  # 기준일
    value: Decimal


class SourceUnavailableError(Exception):
    """출처가 오류 응답을 줬다(인증·한도·서버 오류). 그 출처의 수집을 멈춘다."""


class FetchError(Exception):
    """재시도 후에도 네트워크 오류로 한 건을 받지 못했다. 그 건만 실패로 두고 계속한다."""


class DailyPriceSource(Protocol):
    def fetch_daily(self, trade_date: date) -> list[DailyQuote]:
        """그날의 전체 ETF 시세. 아직 제공 전이면 빈 목록이다."""
        ...


class DistributionHistorySource(Protocol):
    def fetch_distributions(self, code: str) -> list[Distribution]:
        """그 ETF의 전체 분배금 이력."""
        ...


class IndicatorSource(Protocol):
    name: str

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        """그 지표의 기간 값. 없으면 빈 목록이다."""
        ...


class VkospiSource(Protocol):
    name: str

    def fetch_vkospi(self, trade_date: date) -> Decimal | None:
        """그날의 VKOSPI 종가. 응답에 없으면 None이다."""
        ...


class StatementSource(Protocol):
    def meetings(self, year: int) -> list["Meeting"]:
        """그해에 결정문이 올라온 회의(날짜순)."""
        ...

    def fetch_statement(self, meeting: "Meeting") -> "Statement": ...


@dataclass
class CollectionReport:
    krx_calls: int = 0
    statuses: Counter[CollectionStatus] = field(default_factory=Counter)
    saved_rows: int = 0
    stopped_reason: str | None = None  # 시세 수집을 중간에 멈춘 이유
    refilled_days: int = 0  # ETF 전체를 다시 받아 빠진 행을 채운 영업일 수
    distribution_codes_updated: int = 0
    indicator_rows: int = 0
    statements: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return (
            self.stopped_reason is not None
            or self.statuses[CollectionStatus.FAILED] > 0
            or bool(self.warnings)
        )
