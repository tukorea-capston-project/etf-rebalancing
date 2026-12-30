"""ETF 일별 시세 수집. 설계는 docs/market-data.md 시세."""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from datetime import date, timedelta

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, select

from app.core.clock import now_utc
from app.core.config import Settings
from app.market_data.budget import KrxCallBudget
from app.market_data.models import (
    CollectionStatus,
    EtfDailyPrice,
    PriceCollectionLog,
)
from app.market_data.sources import (
    CollectionReport,
    DailyPriceSource,
    DailyQuote,
    FetchError,
    SourceUnavailableError,
)

logger = logging.getLogger(__name__)

# KRX ETF 일별매매정보가 2010년 이후만 있다. 분배금도 같은 기간만 저장한다.
COLLECTION_START = date(2010, 1, 1)


def _dates_to_fetch(session: Session, today: date) -> tuple[list[date], set[date]]:
    """받을 날짜와, 그중 ETF 전체를 다시 받아 채울 영업일.

    받을 날짜: 수집 이력에 없거나, 대기·실패로 남았거나, 전체를 저장하지 않은 영업일
    (일부 ETF만 저장했거나 순자산총액이 아직 나오지 않은 날).
    """
    logs = session.exec(
        select(
            col(PriceCollectionLog.trade_date),
            col(PriceCollectionLog.status),
            col(PriceCollectionLog.all_etfs_saved),
        )
    ).all()
    settled: set[date] = set()
    refill: set[date] = set()
    for trade_date, status, all_etfs_saved in logs:
        if status == CollectionStatus.HOLIDAY:
            settled.add(trade_date)
        elif status == CollectionStatus.BUSINESS_DAY:
            (settled if all_etfs_saved else refill).add(trade_date)
    days = (today - COLLECTION_START).days + 1
    all_dates = (COLLECTION_START + timedelta(days=i) for i in range(days))
    return [d for d in all_dates if d not in settled], refill


def _classify(
    quotes: Sequence[DailyQuote], trade_date: date, today: date, pending_days: int
) -> CollectionStatus:
    if any(q.close is not None for q in quotes):
        return CollectionStatus.BUSINESS_DAY
    if quotes:  # 행은 왔지만 종가가 모두 비었다
        return CollectionStatus.HOLIDAY
    # 빈 목록: 아직 제공 전일 수 있다
    if (today - trade_date).days < pending_days:
        return CollectionStatus.PENDING
    return CollectionStatus.HOLIDAY


def _save_quotes(session: Session, quotes: Iterable[DailyQuote]) -> tuple[int, int]:
    """종가 있는 행을 ETF 전체 저장한다. 이미 있는 행은 비어 있던 순자산총액만 채운다.

    (그날 종가 있는 행 수, 새로 넣거나 채운 행 수)를 돌려준다.
    """
    rows = [
        asdict(q)  # DailyQuote 필드는 etf_daily_price 컬럼과 같다
        for q in quotes
        if q.close is not None
    ]
    if not rows:
        return 0, 0
    new = insert(EtfDailyPrice).values(rows)
    changed = session.exec(
        new.on_conflict_do_update(
            index_elements=["trade_date", "code"],
            set_={"net_assets": new.excluded.net_assets},
            where=col(EtfDailyPrice.net_assets).is_(None)
            & new.excluded.net_assets.is_not(None),
        ).returning(col(EtfDailyPrice.code))
    ).all()
    return len(rows), len(changed)


def _all_saved(
    quotes: Sequence[DailyQuote], trade_date: date, today: date, pending_days: int
) -> bool:
    """더 받을 것이 없는지. 순자산총액은 하루 늦게 나와, 나올 때까지 다시 받는다."""
    return (
        any(q.net_assets is not None for q in quotes)
        or (today - trade_date).days >= pending_days
    )


def _write_log(
    session: Session,
    trade_date: date,
    status: CollectionStatus,
    saved_rows: int | None = None,
    error: str | None = None,
    all_saved: bool = False,
) -> None:
    values = {
        "trade_date": trade_date,
        "status": status,
        "saved_rows": saved_rows,
        "error": error,
        "checked_at": now_utc(),
        "all_etfs_saved": all_saved,
    }
    stmt = insert(PriceCollectionLog).values(values)
    session.exec(
        stmt.on_conflict_do_update(
            index_elements=["trade_date"],
            set_={k: v for k, v in values.items() if k != "trade_date"},
        )
    )


def collect_prices(
    session: Session,
    source: DailyPriceSource,
    today: date,
    settings: Settings,
    report: CollectionReport,
) -> None:
    """수집 이력에 없거나 대기·실패로 남은 날짜, ETF 전체를 저장하지 않은 영업일의 시세를 받는다.

    ETF 전체를 다시 받는 영업일(전체 저장 전에 수집한 날짜)은 빠진 행만 채우고, 받지 못해도
    영업일 기록은 그대로 둔다. 과거 영업일 달력이 비지 않게 하려는 것이다.
    """
    budget = KrxCallBudget(session, today, settings, report)
    dates, refill = _dates_to_fetch(session, today)
    logger.info(
        "시세 수집 대상 날짜: %d일 (ETF 전체 재수집 %d일)", len(dates), len(refill)
    )
    for i, trade_date in enumerate(dates, 1):
        if i % 100 == 0:
            logger.info("시세 수집 %d/%d (%s)", i, len(dates), trade_date)
        if reason := budget.exhausted_reason():
            report.stopped_reason = reason
            return
        is_refill = trade_date in refill
        budget.spend()
        try:
            quotes = source.fetch_daily(trade_date)
        except SourceUnavailableError as e:
            if not is_refill:
                _write_log(session, trade_date, CollectionStatus.FAILED, error=str(e))
                session.commit()
                report.statuses[CollectionStatus.FAILED] += 1
            report.stopped_reason = f"KRX 오류 응답으로 멈췄다: {e}"
            return
        except FetchError as e:
            budget.record(connected=False)
            if is_refill:
                report.warnings.append(f"{trade_date} 영업일을 다시 받지 못했다: {e}")
                continue
            _write_log(session, trade_date, CollectionStatus.FAILED, error=str(e))
            session.commit()
            report.statuses[CollectionStatus.FAILED] += 1
            logger.warning("%s 시세를 받지 못했다: %s", trade_date, e)
            continue

        budget.record(connected=True)
        status = _classify(quotes, trade_date, today, settings.krx_pending_days)
        if is_refill and status != CollectionStatus.BUSINESS_DAY:
            report.warnings.append(
                f"{trade_date}는 영업일로 기록돼 있는데 다시 받은 응답에 종가가 없다"
            )
            continue
        saved, all_saved = None, False
        if status == CollectionStatus.BUSINESS_DAY:
            all_saved = _all_saved(quotes, trade_date, today, settings.krx_pending_days)
            saved, inserted = _save_quotes(session, quotes)
            report.saved_rows += inserted
            if is_refill:
                report.refilled_days += 1
        _write_log(session, trade_date, status, saved_rows=saved, all_saved=all_saved)
        session.commit()
        report.statuses[status] += 1
