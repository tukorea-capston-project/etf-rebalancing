"""yfinance(Yahoo Finance) 출처.

- 분배금: 티커는 `<종목코드>.KS`, 날짜는 분배락일이다.
- 미국 금리·지수: 날짜는 미국 거래일이다.
"""

import logging
import math
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as clock
from decimal import Decimal
from typing import Any

import yfinance as yf
from yfinance.exceptions import YFTickerMissingError

from app.core.clock import KST, now_kst
from app.market_data.sources import Distribution, FetchError, IndicatorPoint

logger = logging.getLogger(__name__)

# 지표 ID → 티커
INDEX_TICKERS = {"us10y": "^TNX", "us3m": "^IRX", "sp500": "^GSPC"}


def _fetch_dividends(ticker: str, timeout_seconds: float) -> list[tuple[Any, float]]:
    # 분배금 열은 수정주가 여부(auto_adjust)와 관계없이 주당 분배금 원값이다.
    history = yf.Ticker(ticker).history(
        period="max",
        auto_adjust=False,
        actions=True,
        timeout=timeout_seconds,
        raise_errors=True,
    )
    if "Dividends" not in history.columns:
        return []
    amounts: list[Any] = history["Dividends"].tolist()
    # 0은 분배금이 없는 날이다. NaN도 함께 거른다(NaN은 참으로 평가된다).
    return [
        (ts, float(v))
        for ts, v in zip(history.index, amounts, strict=True)
        if v and not math.isnan(v)
    ]


def _to_kst_date(ts: Any) -> date:
    # 야후는 한국 시간 자정(또는 09:00) 시각으로 준다. 시간대를 맞춘 뒤 날짜만 쓴다.
    if getattr(ts, "tzinfo", None) is not None:
        ts = ts.tz_convert(KST)
    return ts.date()


class YahooDistributionSource:
    def __init__(
        self,
        *,
        timeout_seconds: float,
        max_retries: int,
        fetch: Callable[[str, float], list[tuple[Any, float]]] = _fetch_dividends,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._fetch = fetch
        self._sleep = sleep

    def fetch_distributions(self, code: str) -> list[Distribution]:
        ticker = f"{code}.KS"
        try:
            raw = _retry(
                lambda: self._fetch(ticker, self._timeout),
                ticker,
                self._max_retries,
                self._sleep,
            )
        # 종목이 없다(상장폐지 등). 다시 시도해도 같으므로 분배금 0건으로 본다.
        # DB에 기존 분배금이 있으면 수집 쪽에서 값을 유지하고 경고한다.
        except YFTickerMissingError as e:
            logger.info("%s yfinance에 종목이 없어 분배금 0건으로 본다: %s", ticker, e)
            return []

        # float 오차를 남기지 않도록 문자열을 거쳐 Decimal로 바꾼다.
        return [Distribution(_to_kst_date(ts), Decimal(str(v))) for ts, v in raw]


def _retry[T](
    call: Callable[[], T], label: str, max_retries: int, sleep: Callable[[float], None]
) -> T:
    """yfinance는 네트워크·데이터 오류를 여러 예외로 던진다. 종목이 없는 것만 그대로 올린다."""
    for attempt in range(max_retries + 1):
        try:
            return call()
        except YFTickerMissingError:
            raise
        except Exception as e:
            if attempt == max_retries:
                raise FetchError(f"{type(e).__name__}: {e}") from e
            delay = 2**attempt
            logger.info("%s yfinance 오류, %s초 뒤 재시도: %s", label, delay, e)
            sleep(delay)
    raise AssertionError("unreachable")


def _fetch_closes(
    ticker: str, start: date, end: date, timeout_seconds: float
) -> list[tuple[date, float]]:
    history = yf.Ticker(ticker).history(
        start=start.isoformat(),
        end=(end + timedelta(days=1)).isoformat(),  # end는 빼고 준다
        auto_adjust=False,
        timeout=timeout_seconds,
        raise_errors=True,
    )
    closes: list[Any] = history["Close"].tolist()
    return [
        (ts.date(), float(v))
        for ts, v in zip(history.index, closes, strict=True)
        if not math.isnan(v)
    ]


class YahooIndicatorSource:
    """미국 금리·지수의 일별 종가."""

    name = "yfinance"

    def __init__(
        self,
        *,
        timeout_seconds: float,
        max_retries: int,
        fetch: Callable[
            [str, date, date, float], list[tuple[date, float]]
        ] = _fetch_closes,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = now_kst,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._fetch = fetch
        self._sleep = sleep
        self._now = now

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        ticker = INDEX_TICKERS[indicator_id]
        try:
            raw = _retry(
                lambda: self._fetch(ticker, start, end, self._timeout),
                ticker,
                self._max_retries,
                self._sleep,
            )
        except YFTickerMissingError as e:
            # 지수는 없어지지 않는다. 야후에 연결하지 못해도 이 오류가 난다
            raise FetchError(f"{type(e).__name__}: {e}") from e
        now = self._now()
        return [
            # 야후는 32비트 실수로 줘서 끝자리가 흔들린다. 저장한 값과 비교할 수 있게 반올림한다
            IndicatorPoint(day, Decimal(str(round(value, 4))))
            for day, value in raw
            # 장이 끝나지 않은 날은 종가가 아니라 그때의 값이 온다
            if now >= datetime.combine(day + timedelta(days=1), clock(6), KST)
        ]
