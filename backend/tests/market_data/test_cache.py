"""시세 패널 캐시 테스트."""

from datetime import date

import pytest
from sqlmodel import Session

from app.market_data.cache import NoPriceDataError, get_panel
from tests.api import signed_up
from tests.synthetic import BASIC_ETFS, save_prices


def test_새로_수집하기_전까지_같은_패널을_다시_쓴다(db: Session) -> None:
    save_prices(db, BASIC_ETFS[:1], date(2025, 1, 1), date(2025, 1, 10))
    panel = get_panel(db)
    assert get_panel(db) is panel
    assert get_panel(db, days=3).days[0] >= date(2025, 1, 7)

    save_prices(db, BASIC_ETFS[:1], date(2025, 1, 13), date(2025, 1, 13))
    assert get_panel(db).days[-1] == date(2025, 1, 13)


def test_시세가_없으면_이유를_알린다(db: Session) -> None:
    with pytest.raises(NoPriceDataError):
        get_panel(db)
    response = signed_up("a@example.com").post("/api/drafts", json={})
    assert response.status_code == 503
    assert "시세" in response.json()["detail"]
