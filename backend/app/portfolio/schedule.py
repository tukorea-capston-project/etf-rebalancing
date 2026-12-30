"""계산일 정하기. 설계는 docs/rebalancing.md 시점."""

from bisect import bisect_left
from calendar import monthrange
from collections.abc import Sequence
from datetime import date

from app.strategy.schema import (
    BandRebalance,
    CycleRebalance,
    MixedRebalance,
    RebalanceRule,
)


def next_business_day(day: date, business_days: Sequence[date]) -> date | None:
    """그날이 영업일이면 그날, 휴장일이면 다음 영업일. 달력 밖이면 None."""
    i = bisect_left(business_days, day)
    return business_days[i] if i < len(business_days) else None


def monthly_dates(
    business_days: Sequence[date],
    day: int,
    *,
    every_months: int = 1,
    start_month: int | None = None,
) -> set[date]:
    """정해진 일자의 영업일. 없는 날은 말일, 휴장일은 다음 영업일로 한다."""
    if not business_days:
        return set()
    first, last = business_days[0], business_days[-1]
    result: set[date] = set()
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        if (month - (start_month or month)) % every_months == 0:
            nominal = date(year, month, min(day, monthrange(year, month)[1]))
            actual = next_business_day(nominal, business_days)
            if nominal >= first and actual is not None:
                result.add(actual)
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return result


def week_ends(business_days: Sequence[date]) -> set[date]:
    """매주 마지막 영업일."""
    last: dict[tuple[int, int], date] = {}
    for d in business_days:
        iso = d.isocalendar()
        last[(iso.year, iso.week)] = d
    return set(last.values())


def rebalance_days(
    rule: RebalanceRule, business_days: Sequence[date]
) -> tuple[set[date], set[date]]:
    """(전체 리밸런싱일, 밴드 확인일). 운용 시작일 같은 조건 밖의 계산일은 넣지 않는다."""
    if isinstance(rule, BandRebalance):
        return set(), week_ends(business_days)
    days = monthly_dates(
        business_days,
        rule.day,
        every_months=rule.cycle.months,
        start_month=rule.start_month,
    )
    if isinstance(rule, MixedRebalance):
        return set(), days
    assert isinstance(rule, CycleRebalance)
    return days, set()
