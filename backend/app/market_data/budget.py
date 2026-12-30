"""KRX 호출 한도. 시세와 VKOSPI가 같은 인증키 한도를 함께 쓴다(docs/market-data.md 호출 제한)."""

from datetime import date

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from app.core.config import Settings
from app.market_data.models import KrxCallCount
from app.market_data.sources import CollectionReport

# 연달아 이만큼 연결하지 못하면 멈춘다. 날짜마다 재시도하면 한도를 쓰고 같은 워커의 주문을 막는다
MAX_FAILURES_IN_ROW = 3


class KrxCallBudget:
    """실행당 상한과 하루 상한을 함께 지킨다. 하루 호출 수는 DB에 남겨 여러 번 실행해도 이어서 센다."""

    def __init__(
        self,
        session: Session,
        today: date,
        settings: Settings,
        report: CollectionReport,
    ) -> None:
        self._session = session
        self._today = today
        self._report = report
        used = session.exec(
            select(KrxCallCount.calls).where(KrxCallCount.day == today)
        ).one_or_none()
        self.limit = settings.krx_max_calls_per_run
        self._left_today = settings.krx_max_calls_per_day - (used or 0)
        self._failures = 0

    def exhausted_reason(self) -> str | None:
        if self._report.krx_calls >= self.limit:
            return f"실행당 KRX 호출 상한({self.limit}회)에 도달했다"
        if self._left_today <= 0:
            return "오늘 쓸 수 있는 KRX 호출을 다 썼다"
        if self._failures >= MAX_FAILURES_IN_ROW:
            return f"KRX에 연달아 {self._failures}번 연결하지 못했다"
        return None

    def record(self, *, connected: bool) -> None:
        self._failures = 0 if connected else self._failures + 1

    def spend(self) -> None:
        """호출하기 직전에 부른다. 호출이 실패해도 센다."""
        self._report.krx_calls += 1
        self._left_today -= 1
        self._session.exec(
            insert(KrxCallCount)
            .values(day=self._today, calls=1)
            .on_conflict_do_update(
                index_elements=["day"], set_={"calls": col(KrxCallCount.calls) + 1}
            )
        )
        self._session.commit()
