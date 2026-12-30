"""ETF 분배금 수집과 점검. 설계는 docs/market-data.md 분배금."""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import delete, or_
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, col, func, select

from app.market_data.models import (
    DistributionSource,
    EtfDailyPrice,
    EtfDistribution,
)
from app.market_data.overrides import DistributionOverride
from app.market_data.prices import COLLECTION_START
from app.market_data.sources import (
    CollectionReport,
    DistributionHistorySource,
    FetchError,
    SourceUnavailableError,
)


def _apply_overrides(
    session: Session, code: str, overrides: Sequence[DistributionOverride]
) -> None:
    for o in overrides:
        if o.code != code:
            continue
        if o.delete:
            session.exec(
                delete(EtfDistribution).where(
                    col(EtfDistribution.code) == o.code,
                    col(EtfDistribution.ex_date) == o.ex_date,
                )
            )
            continue
        values = {
            "code": o.code,
            "ex_date": o.ex_date,
            "amount": o.amount,
            "source": DistributionSource.OVERRIDE,
        }
        session.exec(
            insert(EtfDistribution)
            .values(values)
            .on_conflict_do_update(
                index_elements=["code", "ex_date"],
                set_={"amount": o.amount, "source": DistributionSource.OVERRIDE},
            )
        )


# 기준가는 호가 단위로 반올림한 값이라 이만큼은 분배금이 없어도 어긋난다
_TICK = 5
# yfinance의 분배락일이 며칠 어긋나 있어도 같은 분배금을 두 번 넣지 않는다
_SAME_DISTRIBUTION = timedelta(days=7)
# 기준가가 이보다 크게 바뀌면 분배금이 아니라 분할·병합을 의심한다
_SPLIT_SUSPECT = 0.15


def _base_price_cuts(
    session: Session, report: CollectionReport
) -> dict[str, dict[date, int]]:
    """종목코드 → 날짜 → 그날 기준가(종가 - 전일대비)가 전일 종가보다 낮아진 금액.

    KRX는 분배락일의 기준가를 주당 분배금만큼 낮춘다.
    """
    price = EtfDailyPrice
    previous = func.lag(col(price.close)).over(
        partition_by=col(price.code), order_by=col(price.trade_date)
    )
    cut = (previous - col(price.close) + col(price.change)).label("cut")
    days = select(
        col(price.code), col(price.trade_date), cut, previous.label("previous")
    ).subquery()
    found: dict[str, dict[date, int]] = {}
    for code, day, amount, before in session.exec(
        select(days.c.code, days.c.trade_date, days.c.cut, days.c.previous).where(
            or_(days.c.cut > _TICK, days.c.cut < -_SPLIT_SUSPECT * days.c.previous)
        )
    ):
        if abs(amount) > _SPLIT_SUSPECT * before:
            report.warnings.append(
                f"점검: {code} {day} 기준가가 전일 종가 {before}원에서 "
                f"{before - amount}원으로 바뀌었다. 분할·병합이면 백테스트가 틀린다"
            )
            continue
        found.setdefault(code, {})[day] = amount
    return found


def _apply_base_price(session: Session, code: str, cuts: Mapping[date, int]) -> None:
    """yfinance에 빠졌거나 크게 다른 분배금을 KRX 기준가로 바로잡는다."""
    rows = session.exec(
        select(EtfDistribution).where(EtfDistribution.code == code)
    ).all()
    by_day = {r.ex_date: r for r in rows}
    for day, cut in cuts.items():
        row = by_day.get(day)
        if row is not None:
            if abs(row.amount - cut) > max(2 * _TICK, row.amount / 10):
                row.amount = Decimal(cut)
                row.source = DistributionSource.KRX
        elif not any(abs(day - d) <= _SAME_DISTRIBUTION for d in by_day):
            session.add(
                EtfDistribution(
                    code=code,
                    ex_date=day,
                    amount=Decimal(cut),
                    source=DistributionSource.KRX,
                )
            )
    session.flush()


def refresh_distributions(
    session: Session,
    source: DistributionHistorySource,
    codes: set[str],
    overrides: Sequence[DistributionOverride],
    report: CollectionReport,
) -> None:
    """② ETF별 분배금 전체 이력을 다시 받아 바꾸고, 그 위에 KRX 기준가와 보정 YAML을 적용한다."""
    cuts = _base_price_cuts(session, report)

    def correct(code: str) -> None:
        _apply_base_price(session, code, cuts.get(code, {}))
        _apply_overrides(session, code, overrides)
        session.commit()

    for code in sorted(codes):
        try:
            fetched = [
                d
                for d in source.fetch_distributions(code)
                if d.ex_date >= COLLECTION_START
            ]
        except (FetchError, SourceUnavailableError) as e:
            report.warnings.append(f"{code} 분배금을 받지 못해 기존 값을 유지했다: {e}")
            correct(code)
            continue

        if not fetched:
            existing = session.exec(
                select(col(EtfDistribution.ex_date)).where(
                    EtfDistribution.code == code,
                    EtfDistribution.source == DistributionSource.YFINANCE,
                )
            ).first()
            if existing is not None:
                report.warnings.append(
                    f"{code} 분배금이 0건으로 왔지만 DB에는 있어 기존 값을 유지했다"
                )
                correct(code)
                continue

        session.exec(delete(EtfDistribution).where(col(EtfDistribution.code) == code))
        session.add_all(
            EtfDistribution(
                code=code,
                ex_date=d.ex_date,
                amount=d.amount,
                source=DistributionSource.YFINANCE,
            )
            for d in fetched
        )
        session.flush()
        correct(code)
        report.distribution_codes_updated += 1


# 분배율(주당 분배금 ÷ 분배락 전일 종가)이 이 범위 밖이면 단위 오류 등을 의심한다.
MIN_DISTRIBUTION_YIELD = Decimal("0.0001")  # 0.01%
MAX_DISTRIBUTION_YIELD = Decimal("0.10")  # 10%


def _previous_close(session: Session, code: str, ex_date: date) -> int | None:
    """분배락 전일 종가. 그 전에 시세가 없으면(초기 적재 전 등) None이다."""
    return session.exec(
        select(EtfDailyPrice.close)
        .where(
            col(EtfDailyPrice.code) == code,
            col(EtfDailyPrice.trade_date) < ex_date,
        )
        .order_by(col(EtfDailyPrice.trade_date).desc())
        .limit(1)
    ).first()


def check_distributions(
    session: Session, codes: set[str], report: CollectionReport
) -> None:
    """③ yfinance 분배금 중 의심 건을 경고한다.

    보정 YAML로 확인·수정한 항목(source=override)은 건너뛴다. 값이 맞는 의심 건은
    보정 YAML에 같은 금액과 근거를 적으면 경고가 꺼진다.
    """
    rows = session.exec(
        select(EtfDistribution)
        .where(
            col(EtfDistribution.code).in_(codes),
            EtfDistribution.source == DistributionSource.YFINANCE,
        )
        .order_by(col(EtfDistribution.code), col(EtfDistribution.ex_date))
    ).all()
    for row in rows:
        label = f"{row.code} {row.ex_date} 분배금 {row.amount}원"
        # 주당 분배금은 원 단위 정수다. 소수는 단위·구분 기호를 잘못 읽은 값일 수 있다.
        if row.amount != row.amount.to_integral_value():
            report.warnings.append(f"점검: {label}이 정수가 아니다")
            continue
        close = _previous_close(session, row.code, row.ex_date)
        if close is None or close <= 0:
            continue
        rate = row.amount / close
        if not MIN_DISTRIBUTION_YIELD <= rate <= MAX_DISTRIBUTION_YIELD:
            report.warnings.append(
                f"점검: {label}의 분배율 {rate:.4%}가 범위"
                f"({MIN_DISTRIBUTION_YIELD:.2%}~{MAX_DISTRIBUTION_YIELD:.0%}) 밖이다"
                f" (전일 종가 {close}원)"
            )
