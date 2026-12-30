"""계산일 테스트. 규칙은 docs/rebalancing.md 시점, docs/strategy-schema.md 주기."""

from datetime import date

from app.portfolio.schedule import monthly_dates, rebalance_days, week_ends
from app.strategy.schema import (
    Band,
    BandRebalance,
    Cycle,
    CycleRebalance,
    MixedRebalance,
)
from tests.synthetic import business_days

DAYS = business_days(date(2026, 1, 1), date(2026, 12, 31))
BAND = Band(abs=0.05, rel=0.25)


def test_없는_날은_말일로_휴장일은_다음_영업일로_한다() -> None:
    dates = sorted(monthly_dates(DAYS, 31))

    assert date(2026, 3, 2) in dates  # 2월 28일이 토요일 → 3월 2일
    assert date(2026, 4, 30) in dates  # 4월은 30일까지
    assert date(2026, 6, 1) in dates  # 5월 31일이 일요일


def test_분기는_시작_월부터_석_달마다다() -> None:
    dates = monthly_dates(DAYS, 1, every_months=3, start_month=2)
    assert sorted(d.month for d in dates) == [2, 5, 8, 11]


def test_매주_마지막_영업일은_휴장일을_빼고_정한다() -> None:
    days = [d for d in DAYS if d != date(2026, 1, 9)]  # 금요일 휴장
    ends = week_ends(days)
    assert date(2026, 1, 8) in ends
    assert date(2026, 1, 16) in ends


def test_조건마다_전체와_밴드_확인일이_다르다() -> None:
    cycle = CycleRebalance(cycle=Cycle.MONTH, day=1)
    mixed = MixedRebalance(cycle=Cycle.MONTH, day=1, band=BAND)

    full, check = rebalance_days(cycle, DAYS)
    assert full and not check
    full, check = rebalance_days(BandRebalance(band=BAND), DAYS)
    assert not full and check == week_ends(DAYS)
    full, check = rebalance_days(mixed, DAYS)
    assert not full and check == monthly_dates(DAYS, 1)
