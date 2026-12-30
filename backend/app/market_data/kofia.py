"""금융투자협회 통계(신용융자 잔고, 투자자예탁금).

2021년 11월까지는 FreeSIS에서 받은 엑셀(`backend/data/kofia/`), 그 뒤는 공공데이터포털 API다.
인증키가 주소에 들어가므로 주소와 예외 원문을 로그에 남기지 않는다.
"""

import logging
import time
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from openpyxl import load_workbook

from app.core.config import ROOT_DIR
from app.market_data.sources import FetchError, IndicatorPoint, SourceUnavailableError

logger = logging.getLogger(__name__)

KOFIA_URL = "https://apis.data.go.kr/1160100/service/GetKofiaStatisticsInfoService"
MAX_ROWS = 10_000
# 지표 ID → (오퍼레이션, 값 필드)
OPERATIONS = {
    "margin_loan": ("getGrantingOfCreditBalanceInfo", "crdTrFingWhl"),
    "deposits": ("getSecuritiesMarketTotalCapitalInfo", "invrDpsgAmt"),
}

FREESIS_DIR = ROOT_DIR / "backend" / "data" / "kofia"
FREESIS_FILES = {
    "margin_loan": "credit_balance_*.xlsx",
    "deposits": "market_capital_*.xlsx",
}
_FREESIS_UNIT = 1_000_000  # 파일은 백만 원 단위다


class KofiaIndicatorSource:
    name = "kofia_api"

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
            raise ValueError(".env에 KOFIA_API_KEY가 없다")
        self._key = api_key
        self._client = client or httpx.Client(timeout=timeout_seconds)
        self._max_retries = max_retries
        self._sleep = sleep

    def fetch_series(
        self, indicator_id: str, start: date, end: date
    ) -> list[IndicatorPoint]:
        operation, field = OPERATIONS[indicator_id]
        response = self._get(operation, start)
        try:
            body: Any = response.json()["response"]
            code = body["header"]["resultCode"]
        except (ValueError, KeyError, TypeError):
            raise SourceUnavailableError(
                f"공공데이터포털 HTTP {response.status_code}, 예상하지 못한 응답"
            ) from None
        if code != "00":
            raise SourceUnavailableError(f"공공데이터포털 오류 {code}")
        if body["body"]["totalCount"] > MAX_ROWS:
            raise SourceUnavailableError("한 번에 받을 수 있는 건수를 넘었다")
        items = body["body"]["items"] or {}  # 없으면 빈 문자열이 온다
        points = [
            IndicatorPoint(
                datetime.strptime(row["basDt"], "%Y%m%d").date(), Decimal(row[field])
            )
            for row in items.get("item", [])
            if row.get(field)
        ]
        return sorted((p for p in points if p.period <= end), key=lambda p: p.period)

    def _get(self, operation: str, start: date) -> httpx.Response:
        params = {
            "serviceKey": self._key,
            "resultType": "json",
            "numOfRows": MAX_ROWS,
            "pageNo": 1,
            "beginBasDt": f"{start:%Y%m%d}",
        }
        for attempt in range(self._max_retries + 1):
            try:
                return self._client.get(f"{KOFIA_URL}/{operation}", params=params)
            except httpx.TransportError as e:
                if attempt == self._max_retries:
                    raise FetchError(f"네트워크 오류: {type(e).__name__}") from None
                self._sleep(2**attempt)
        raise AssertionError("unreachable")


def read_freesis(indicator_id: str, folder: Path = FREESIS_DIR) -> list[IndicatorPoint]:
    """FreeSIS 엑셀의 과거 값. 파일이 없으면 빈 목록이다. 형식은 docs/market-data.md."""
    points: dict[date, Decimal] = {}
    for path in sorted(folder.glob(FREESIS_FILES[indicator_id])):
        book = load_workbook(path, read_only=True, data_only=True)
        rows = list(book.worksheets[0].iter_rows(max_col=2, values_only=True))
        book.close()
        if "백만원" not in "".join(str(v) for r in rows[:4] for v in r if v).replace(
            " ", ""
        ):
            raise ValueError(f"{path.name}: 단위가 백만원인지 확인할 수 없다")
        for day, value in rows[4:]:
            if day is None or value is None or str(value).strip() in ("", "-"):
                continue
            period = (
                day.date()
                if isinstance(day, datetime)
                else datetime.strptime(str(day).strip(), "%Y/%m/%d").date()
            )
            points[period] = Decimal(str(value).replace(",", "")) * _FREESIS_UNIT
    return [IndicatorPoint(d, points[d]) for d in sorted(points)]
