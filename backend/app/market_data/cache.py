"""시세 패널 캐시. 수집이 새로 끝나기 전까지 같은 패널을 다시 쓴다."""

import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlmodel import Session, col, func, select

from app.market_data.models import EtfDailyPrice, PriceCollectionLog
from app.market_data.panel import PricePanel, load_panel

# 분배금만 새로 수집한 것은 수집 이력에 남지 않으므로 이만큼 지나면 다시 읽는다
MAX_AGE = timedelta(hours=1)


class NoPriceDataError(Exception):
    """시세가 없다. 메시지를 사용자에게 보여 준다."""


@dataclass(frozen=True)
class _Entry:
    version: tuple[date, datetime | None]
    loaded_at: datetime
    panel: PricePanel


_entries: dict[int | None, _Entry] = {}
_lock = threading.Lock()


def get_panel(session: Session, *, days: int | None = None) -> PricePanel:
    """최근 `days`일의 시세. 주지 않으면 전체 기간."""
    last = session.exec(select(func.max(EtfDailyPrice.trade_date))).one()
    if last is None:
        raise NoPriceDataError("수집한 시세가 없습니다. 시세를 먼저 수집해 주세요.")
    checked = session.exec(select(func.max(col(PriceCollectionLog.checked_at)))).one()
    version = (last, checked)
    with _lock:
        entry = _entries.get(days)
        now = datetime.now()
        if entry is None or entry.version != version or now - entry.loaded_at > MAX_AGE:
            start = last - timedelta(days=days) if days else date(2010, 1, 1)
            entry = _Entry(version, now, load_panel(session, start, last))
            _entries[days] = entry
        return entry.panel


def clear_cache() -> None:
    with _lock:
        _entries.clear()
