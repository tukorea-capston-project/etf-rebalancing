"""시세 행렬 테스트. DB에서 읽는 부분은 테스트 DB를 쓴다."""

from datetime import date
from decimal import Decimal

import numpy as np
import pytest
from sqlmodel import Session

from app.market_data.models import DistributionSource, EtfDailyPrice, EtfDistribution
from app.market_data.panel import load_panel
from tests.synthetic import FakeEtf, make_panel


def test_DB의_시세와_분배금을_읽는다(session: Session) -> None:
    for day, close in ((2, 100), (3, 110), (4, 120)):
        session.add(
            EtfDailyPrice(
                trade_date=date(2024, 1, day),
                code="0184E0",
                name="옛 이름" if day < 4 else "새 이름",
                close=close,
                nav=Decimal("100.5"),
            )
        )
    session.add(
        EtfDistribution(
            code="0184E0",
            ex_date=date(2024, 1, 3),
            amount=Decimal(5),
            source=DistributionSource.YFINANCE,
        )
    )
    session.commit()

    panel = load_panel(session, date(2024, 1, 1), date(2024, 1, 31))

    assert panel.codes == ["0184E0"]
    assert [panel.price("0184E0", t) for t in range(3)] == [100, 110, 120]
    assert panel.label("0184E0", 1)[0] == "옛 이름"
    assert panel.label("0184E0", 2)[0] == "새 이름"
    assert panel.distribution_on("0184E0", 1) == 5


def test_상장일이_다르고_빈_값이_있어도_날짜와_종목이_어긋나지_않는다(
    session: Session,
) -> None:
    def add(code: str, day: int, close: int, nav: int | None, index: str | None):
        session.add(
            EtfDailyPrice(
                trade_date=date(2024, 1, day),
                code=code,
                name=code,
                index_name=index,
                close=close,
                nav=None if nav is None else Decimal(nav),
            )
        )

    add("000001", 2, 100, 101, "코스피 200")
    add("000001", 3, 110, None, "코스피 200")
    add("000001", 5, 120, 121, None)  # 4일은 시세가 없고, 5일에 기초지수명이 빠졌다
    add("000002", 3, 200, 201, None)  # 3일에 상장, 4일이 마지막
    add("000002", 4, 210, 211, None)
    session.commit()

    panel = load_panel(session, date(2024, 1, 1), date(2024, 1, 31))

    assert panel.days == [date(2024, 1, d) for d in (2, 3, 4, 5)]
    np.testing.assert_array_equal(
        panel.close, [[100, np.nan], [110, 200], [np.nan, 210], [120, np.nan]]
    )
    np.testing.assert_array_equal(
        panel.nav, [[101, np.nan], [np.nan, 201], [np.nan, 211], [121, np.nan]]
    )
    assert panel.label("000001", 2)[1] == "코스피 200"
    assert panel.label("000001", 3)[1] is None
    assert panel.first_index("000002") == 1
    assert panel.is_last_day("000002", 2)


def test_주간_수익률은_분배금을_더해_계산한다() -> None:
    etf = FakeEtf("000001", "가상", None, 0.0)
    panel = make_panel(
        [etf],
        date(2024, 1, 1),
        date(2024, 1, 31),
        distributions={"000001": {date(2024, 1, 24): 100.0}},
    )
    t = panel.day_index(date(2024, 1, 31))

    returns = panel.weekly_returns(["000001"], t, 2)

    # 기준점은 17·24·31일이다. 24일 분배금(1%)은 17일→24일 주에 든다
    assert returns[:, 0] == pytest.approx([0.01, 0.0])


def test_상장폐지일은_마지막_시세일이고_수집_마지막_날은_상장_중이다() -> None:
    panel = make_panel(
        [
            FakeEtf("000001", "가상 A", delisted=date(2024, 1, 10)),
            FakeEtf("000002", "가상 B"),
        ],
        date(2024, 1, 1),
        date(2024, 1, 31),
    )
    assert panel.is_last_day("000001", panel.day_index(date(2024, 1, 10)))
    assert not panel.is_last_day("000002", len(panel.days) - 1)
