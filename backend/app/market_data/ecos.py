"""한국은행 ECOS 출처. 인증키가 주소에 들어가므로 주소와 예외 원문을 로그에 남기지 않는다."""

import logging
import time
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import httpx

from app.market_data.sources import FetchError, IndicatorPoint, SourceUnavailableError

logger = logging.getLogger(__name__)

ECOS_URL = "https://ecos.bok.or.kr/api/StatisticSearch"
MAX_ROWS = 100_000
# 지표 ID → (통계표, 항목). docs/market-data.md 금리·지수·환율
SERIES = {
    "cd91": ("817Y002", "010502000"),
    "ktb10y": ("817Y002", "010210000"),
    "ktb3y": ("817Y002", "010200000"),
    "kospi": ("802Y001", "0001000"),
    "usdkrw": ("731Y001", "0000001"),
}
_NO_DATA = "INFO-200"


class EcosIndicatorSource:
    name = "ecos"

    def __init__(
        self,
        api_key: str,
        *,
        timeout_seconds: float,
        max_retries: int,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError(".env에 ECOS_API_KEY가 없다")
        self._key = api_key
        self._client = client or httpx.Client(timeout=timeout_seconds)
        self._max_retries = max_retries
        self._sleep = sleep

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        table, item = SERIES[indicator_id]
        url = (
            f"{ECOS_URL}/{self._key}/json/kr/1/{MAX_ROWS}/{table}/D/"
            f"{start:%Y%m%d}/{end:%Y%m%d}/{item}"
        )
        response = self._get(url, indicator_id)
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        if response.status_code != 200 or not isinstance(body, dict):
            raise SourceUnavailableError(f"ECOS HTTP {response.status_code}")
        if "StatisticSearch" not in body:
            result = body.get("RESULT") or {}
            if result.get("CODE") == _NO_DATA:
                return []
            raise SourceUnavailableError(f"ECOS 오류 {result.get('CODE')}")
        return [
            IndicatorPoint(
                datetime.strptime(row["TIME"], "%Y%m%d").date(),
                Decimal(row["DATA_VALUE"]),
            )
            for row in body["StatisticSearch"]["row"]
            if row["DATA_VALUE"]
        ]

    def _get(self, url: str, indicator_id: str) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            try:
                return self._client.get(url)
            except httpx.TransportError as e:
                if attempt == self._max_retries:
                    # 원래 예외에는 인증키가 든 주소가 있을 수 있어 잇지 않는다
                    raise FetchError(f"네트워크 오류: {type(e).__name__}") from None
                delay = 2**attempt
                logger.info(
                    "%s ECOS 네트워크 오류, %s초 뒤 재시도", indicator_id, delay
                )
                self._sleep(delay)
        raise AssertionError("unreachable")
