"""시세·분배금·국면 지표 수집의 순서. 설계는 docs/market-data.md 수집 명령.

CLI(`python -m app.market_data`)는 `run_collection`으로 한 번에, 예약 작업 워커는 아침
(`collect_morning`)과 저녁(`collect_evening`)으로 나눠 부른다.
"""

import logging
from dataclasses import dataclass
from datetime import date
from typing import Self

from sqlmodel import Session, col, select

from app.core.clock import today_kst
from app.core.config import Settings
from app.market_data.bok import BokStatementSource
from app.market_data.calendar import MarketCalendar
from app.market_data.distributions import check_distributions, refresh_distributions
from app.market_data.ecos import EcosIndicatorSource
from app.market_data.indicators import (
    ECOS_SERIES,
    KOFIA_SERIES,
    US_SERIES,
    collect_indicators,
    collect_vkospi,
    past_business_days,
    save_points,
)
from app.market_data.kofia import KofiaIndicatorSource, read_freesis
from app.market_data.krx import KrxPriceSource
from app.market_data.models import EtfDailyPrice, IndicatorValue
from app.market_data.overrides import load_overrides
from app.market_data.prices import collect_prices
from app.market_data.sources import (
    CollectionReport,
    DailyPriceSource,
    DistributionHistorySource,
    IndicatorSource,
    StatementSource,
    VkospiSource,
)
from app.market_data.statements import collect_statements
from app.market_data.yahoo import YahooDistributionSource, YahooIndicatorSource

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Sources:
    """수집에 쓰는 출처. 인증키가 없는 출처는 None이고 경고를 남긴다."""

    prices: DailyPriceSource
    distributions: DistributionHistorySource
    vkospi: VkospiSource | None = None
    us: IndicatorSource | None = None
    ecos: IndicatorSource | None = None
    kofia: IndicatorSource | None = None
    statements: StatementSource | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        timeout = settings.market_data_timeout_seconds
        retries = settings.market_data_max_retries
        krx = KrxPriceSource(
            settings.krx_api_key,
            interval_seconds=settings.krx_request_interval_seconds,
            timeout_seconds=timeout,
            max_retries=retries,
        )
        return cls(
            prices=krx,
            vkospi=krx,
            distributions=YahooDistributionSource(
                timeout_seconds=timeout, max_retries=retries
            ),
            us=YahooIndicatorSource(timeout_seconds=timeout, max_retries=retries),
            ecos=EcosIndicatorSource(
                settings.ecos_api_key, timeout_seconds=timeout, max_retries=retries
            )
            if settings.ecos_api_key
            else None,
            kofia=KofiaIndicatorSource(
                settings.kofia_api_key, timeout_seconds=timeout, max_retries=retries
            )
            if settings.kofia_api_key
            else None,
            statements=BokStatementSource(
                interval_seconds=settings.bok_request_interval_seconds,
                timeout_seconds=timeout,
                max_retries=retries,
            ),
        )


def stored_codes(session: Session) -> set[str]:
    """시세가 한 번이라도 저장된 ETF 전체. 상장폐지된 ETF도 들어 있다."""
    return set(session.exec(select(EtfDailyPrice.code).distinct()).all())


def collect_morning(
    session: Session,
    sources: Sources,
    settings: Settings,
    today: date,
    report: CollectionReport | None = None,
) -> CollectionReport:
    """아침 판단 전에 공개되는 것: KRX 시세와 VKOSPI, 미국 금리·지수."""
    report = report or CollectionReport()
    collect_prices(session, sources.prices, today, settings, report)
    if sources.vkospi:
        collect_vkospi(session, sources.vkospi, today, settings, report)
    if sources.us:
        collect_indicators(session, sources.us, US_SERIES, today, report)
    report.warnings += MarketCalendar.load().warnings(session, today)
    return report


def collect_evening(
    session: Session,
    sources: Sources,
    today: date,
    report: CollectionReport | None = None,
) -> CollectionReport:
    """오후까지 공개되는 것: 분배금, ECOS, 금융투자협회 통계, 금통위 결정문.

    분배금 대상은 DB에 시세가 있는 ETF 전체다. KRX가 멈춰도 진행한다(출처가 다르다).
    보정 YAML에 시세가 없는 종목코드가 있으면 오류다.
    """
    report = report or CollectionReport()
    if sources.ecos:
        collect_indicators(session, sources.ecos, ECOS_SERIES, today, report)
    else:
        report.warnings.append(
            ".env에 ECOS_API_KEY가 없어 금리·환율을 받지 않았다. "
            "샤프·소르티노 지수와 국면을 계산하지 못한다"
        )
    if sources.kofia:
        _load_freesis(session, report)
        collect_indicators(session, sources.kofia, KOFIA_SERIES, today, report)
    else:
        report.warnings.append(
            ".env에 KOFIA_API_KEY가 없어 신용융자 잔고와 투자자예탁금을 받지 않았다"
        )
    if sources.statements:
        collect_statements(session, sources.statements, today, report)

    codes = stored_codes(session)
    overrides = load_overrides()
    unknown = sorted({o.code for o in overrides} - codes)
    if unknown:
        raise ValueError(f"보정 YAML에 시세가 없는 종목코드가 있다: {unknown}")
    refresh_distributions(session, sources.distributions, codes, overrides, report)
    check_distributions(session, codes, report)
    return report


def _load_freesis(session: Session, report: CollectionReport) -> None:
    """FreeSIS 엑셀이 있으면 과거 값을 넣는다. API가 값을 주는 날짜는 넣지 않는다."""
    calendar = past_business_days(session)
    for series in KOFIA_SERIES:
        points = read_freesis(series.indicator_id)
        if not points:
            continue
        stored = set(
            session.exec(
                select(col(IndicatorValue.period)).where(
                    IndicatorValue.indicator_id == series.indicator_id
                )
            )
        )
        new = [p for p in points if p.period not in stored]
        save_points(session, series, new, "freesis", calendar, report, history=True)


def run_collection(
    session: Session,
    sources: Sources,
    settings: Settings,
    today: date | None = None,
) -> CollectionReport:
    """아침에 받는 것과 저녁에 받는 것을 한 번에 모두 받는다."""
    today = today or today_kst()
    report = collect_morning(session, sources, settings, today)
    return collect_evening(session, sources, today, report)
