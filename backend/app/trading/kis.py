"""한국투자증권 KIS Open API 클라이언트. 자격 증명은 인자로만 받는다(docs/trading.md 자격 증명).

요청·응답 원문을 로그나 예외에 남기지 않는다. 앱키와 계좌번호가 들어 있다.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from app.core.clock import KST
from app.core.config import KIS_ENDPOINTS, KisMode
from app.portfolio.rebalance import Position
from app.trading.broker import (
    Balance,
    BrokerError,
    BrokerOrder,
    Component,
    Components,
    OrderReceipt,
    OrderUnknownError,
    Quote,
    Side,
)

_TRADING = "/uapi/domestic-stock/v1/trading"
_QUOTES = "/uapi/domestic-stock/v1/quotations"
_TOO_MANY = "EGW00201"  # 초당 호출 초과. 주문이 접수되기 전에 거절된다
_TOKEN_TOO_SOON = "EGW00133"
_INTERVAL = {KisMode.MOCK: 0.5, KisMode.REAL: 0.06}
_MAX_TRIES = 5
_MAX_PAGES = 20
_TIMEOUT = 10.0


@dataclass(frozen=True)
class KisCredential:
    app_key: SecretStr
    app_secret: SecretStr
    account_no: SecretStr  # 앞 8자리 + 상품코드 2자리


@dataclass(frozen=True)
class KisToken:
    value: SecretStr
    expires_at: datetime


def issue_token(
    mode: KisMode, credential: KisCredential, client: httpx.Client | None = None
) -> KisToken:
    """접근 토큰 발급. 발급할 때마다 계좌 주인에게 알림톡이 가므로 저장해 두고 다시 쓴다."""
    http = client or httpx.Client(timeout=_TIMEOUT)
    try:
        response = http.post(
            f"{KIS_ENDPOINTS[mode].rest_url}/oauth2/tokenP",
            json={
                "grant_type": "client_credentials",
                "appkey": credential.app_key.get_secret_value(),
                "appsecret": credential.app_secret.get_secret_value(),
            },
        )
        body: Any = response.json()
    except (httpx.HTTPError, ValueError):
        raise BrokerError("KIS에 연결할 수 없습니다.") from None
    token = body.get("access_token") if isinstance(body, dict) else None
    if not token:
        code = body.get("error_code", "") if isinstance(body, dict) else ""
        if code == _TOKEN_TOO_SOON:
            raise BrokerError(
                "KIS 접근 토큰은 1분에 한 번만 받을 수 있습니다. 1분 뒤 다시 시도해 주세요."
            )
        raise BrokerError(
            "KIS가 접근 토큰을 발급하지 않았습니다. 앱키와 시크릿을 확인해 주세요."
            + (f" ({code})" if code else "")
        )
    expires = datetime.strptime(
        body["access_token_token_expired"], "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=KST)
    return KisToken(SecretStr(token), expires)


class _Throttle:
    """앱키마다 호출 간격을 지킨다."""

    def __init__(self) -> None:
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, key: str, interval: float, sleep: Callable[[float], None]) -> None:
        with self._lock:
            now = time.monotonic()
            at = max(now, self._next.get(key, 0.0))
            self._next[key] = at + interval
        if at > now:
            sleep(at - now)


_throttle = _Throttle()


class KisClient:
    """한 사용자의 한 계좌. `orders_allowed`가 거짓이면 주문과 정정을 보내지 않는다."""

    def __init__(
        self,
        mode: KisMode,
        credential: KisCredential,
        token: SecretStr,
        *,
        orders_allowed: bool,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._mode = mode
        self._credential = credential
        self._token = token
        self._orders_allowed = orders_allowed
        self._http = client or httpx.Client(timeout=_TIMEOUT)
        self._sleep = sleep

    # --- 조회 ---

    def balance(self) -> Balance:
        positions: dict[str, Position] = {}
        summary: dict[str, Any] = {}
        for body in self._pages(
            f"{_TRADING}/inquire-balance",
            self._tr("TTTC8434R"),
            {
                "AFHR_FLPR_YN": "N",
                "OFL_YN": "",
                "INQR_DVSN": "02",
                "UNPR_DVSN": "01",
                "FUND_STTL_ICLD_YN": "N",
                "FNCG_AMT_AUTO_RDPT_YN": "N",
                "PRCS_DVSN": "00",
            },
        ):
            for row in body.get("output1") or []:
                quantity = int(row["hldg_qty"])
                if quantity > 0:
                    positions[row["pdno"][-6:]] = Position(
                        quantity, float(row["pchs_avg_pric"])
                    )
            summary = (body.get("output2") or [summary])[0]
        if "prvs_rcdl_excc_amt" not in summary:
            raise BrokerError("KIS 잔고 응답에 현금이 없습니다.")
        return Balance(int(summary["prvs_rcdl_excc_amt"]), positions)

    def buyable_cash(self) -> int:
        body = self._get(
            f"{_TRADING}/inquire-psbl-order",
            self._tr("TTTC8908R"),
            {
                **self._account(),
                "PDNO": "",
                "ORD_UNPR": "",
                "ORD_DVSN": "00",
                "CMA_EVLU_AMT_ICLD_YN": "N",
                "OVRS_ICLD_YN": "N",
            },
        ).json()
        return int(body["output"]["nrcvb_buy_amt"])

    def close_price(self, code: str, day: date) -> int | None:
        body = self._get(
            f"{_QUOTES}/inquire-daily-itemchartprice",
            "FHKST03010100",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_INPUT_DATE_1": f"{day:%Y%m%d}",
                "FID_INPUT_DATE_2": f"{day:%Y%m%d}",
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "1",  # 수정하지 않은 주가
            },
        ).json()
        for row in body.get("output2") or []:
            if row.get("stck_bsop_date") == f"{day:%Y%m%d}":
                return int(row["stck_clpr"])
        return None

    def quote(self, code: str) -> Quote:
        target = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}
        book = self._get(
            f"{_QUOTES}/inquire-asking-price-exp-ccn", "FHKST01010200", target
        ).json()["output1"]
        now = self._get(f"{_QUOTES}/inquire-price", "FHKST01010100", target).json()[
            "output"
        ]
        etf = self._get(
            "/uapi/etfetn/v1/quotations/inquire-price", "FHPST02400000", target
        ).json()["output"]
        return Quote(
            bid=int(book["bidp1"]),
            ask=int(book["askp1"]),
            nav=float(etf["nav"] or 0),
            # 58은 거래정지, temp_stop_yn은 일시 정지
            halted=now.get("iscd_stat_cls_code") == "58"
            or now.get("temp_stop_yn") == "Y",
        )

    def components(self, code: str) -> Components:
        body = self._get(
            "/uapi/etfetn/v1/quotations/inquire-component-stock-price",
            "FHKST121600C0",
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": code,
                "FID_COND_SCR_DIV_CODE": "11216",
            },
        ).json()
        etf = body["output1"]
        # 응답의 비중(etf_cnfg_issu_rlim)은 값이 나온 종목끼리의 비율이라, 주식이 절반인
        # 채권혼합 ETF도 합이 100%다. 설정단위(CU)의 순자산으로 나눠 실제 비중을 구한다
        unit = float(etf["nav"] or 0) * int(etf["etf_cu_unit_scrt_cnt"] or 0)
        rows = body.get("output2") or []
        return Components(
            count=int(etf["etf_cnfg_issu_cnt"] or 0),
            items=[
                Component(
                    row["stck_shrn_iscd"],
                    row["hts_kor_isnm"].strip(),
                    float(row["etf_cnfg_issu_avls"]) / unit,
                )
                for row in rows
                if unit and float(row["etf_cnfg_issu_avls"] or 0) > 0
            ],
        )

    def orders(self, day: date) -> list[BrokerOrder]:
        found: list[BrokerOrder] = []
        for body in self._pages(
            f"{_TRADING}/inquire-daily-ccld",
            self._tr("TTTC0081R"),
            {
                "INQR_STRT_DT": f"{day:%Y%m%d}",
                "INQR_END_DT": f"{day:%Y%m%d}",
                "SLL_BUY_DVSN_CD": "00",
                "PDNO": "",
                "CCLD_DVSN": "00",
                "INQR_DVSN": "00",
                "INQR_DVSN_3": "00",
                "ORD_GNO_BRNO": "",
                "ODNO": "",
                "INQR_DVSN_1": "",
            },
        ):
            for row in body.get("output1") or []:
                origin = str(row.get("orgn_odno") or "").strip()
                found.append(
                    BrokerOrder(
                        order_no=row["odno"],
                        origin_no="" if set(origin) <= {"0"} else origin,
                        branch_no=str(row.get("ord_gno_brno") or ""),
                        code=row["pdno"][-6:],
                        # 01 매도, 02 매수
                        side=Side.SELL if row["sll_buy_dvsn_cd"] == "01" else Side.BUY,
                        quantity=int(row["ord_qty"]),
                        price=int(float(row["ord_unpr"])),
                        filled=int(row["tot_ccld_qty"]),
                        filled_amount=int(float(row.get("tot_ccld_amt") or 0)),
                        remaining=int(row["rmn_qty"]),
                    )
                )
        return found

    # --- 주문 ---

    def place(self, side: Side, code: str, quantity: int, price: int) -> OrderReceipt:
        self._check_allowed()
        body = self._post(
            f"{_TRADING}/order-cash",
            self._tr("TTTC0011U" if side is Side.SELL else "TTTC0012U"),
            {
                "PDNO": code,
                "ORD_DVSN": "00",  # 지정가
                "ORD_QTY": str(quantity),
                "ORD_UNPR": str(price),
                "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "01" if side is Side.SELL else "",
                "CNDT_PRIC": "",
            },
        )
        return _receipt(body)

    def amend(self, order: OrderReceipt, quantity: int, price: int) -> OrderReceipt:
        self._check_allowed()
        return _receipt(self._revise(order, "01", quantity, price))

    def cancel(self, order: OrderReceipt) -> None:
        """취소는 위험을 줄이는 일이라 실전 스위치가 꺼져 있어도 보낸다."""
        self._revise(order, "02", 0, 0)

    def _revise(
        self, order: OrderReceipt, kind: str, quantity: int, price: int
    ) -> dict[str, Any]:
        return self._post(
            f"{_TRADING}/order-rvsecncl",
            self._tr("TTTC0013U"),
            {
                "KRX_FWDG_ORD_ORGNO": order.branch_no,
                "ORGN_ODNO": order.order_no,
                "ORD_DVSN": "00",
                "RVSE_CNCL_DVSN_CD": kind,
                "ORD_QTY": str(quantity),
                "ORD_UNPR": str(price),
                "QTY_ALL_ORD_YN": "Y",  # 남은 수량 전부
                "EXCG_ID_DVSN_CD": "KRX",
            },
        )

    def _check_allowed(self) -> None:
        if not self._orders_allowed:
            raise BrokerError("서버의 실전 스위치가 꺼져 있어 주문할 수 없습니다.")

    # --- HTTP ---

    def _tr(self, real_id: str) -> str:
        """모의투자의 거래 ID는 첫 글자가 V다."""
        return real_id if self._mode is KisMode.REAL else f"V{real_id[1:]}"

    def _account(self) -> dict[str, str]:
        number = self._credential.account_no.get_secret_value()
        return {"CANO": number[:8], "ACNT_PRDT_CD": number[8:]}

    def _pages(
        self, path: str, tr_id: str, params: dict[str, str]
    ) -> list[dict[str, Any]]:
        """이어지는 쪽까지 모두 받는다."""
        bodies: list[dict[str, Any]] = []
        cont, fk, nk = "", "", ""
        for _ in range(_MAX_PAGES):
            response = self._get(
                path,
                tr_id,
                {
                    **self._account(),
                    **params,
                    "CTX_AREA_FK100": fk,
                    "CTX_AREA_NK100": nk,
                },
                cont=cont,
            )
            body = response.json()
            bodies.append(body)
            if response.headers.get("tr_cont") not in ("F", "M"):
                return bodies
            cont = "N"
            fk, nk = body.get("ctx_area_fk100", ""), body.get("ctx_area_nk100", "")
        raise BrokerError("KIS 조회 결과가 너무 많아 다 받지 못했습니다.")

    def _get(
        self, path: str, tr_id: str, params: dict[str, str], cont: str = ""
    ) -> httpx.Response:
        return self._send("GET", path, tr_id, params=params, cont=cont)

    def _post(self, path: str, tr_id: str, body: dict[str, str]) -> dict[str, Any]:
        return self._send("POST", path, tr_id, json={**self._account(), **body}).json()

    def _send(
        self,
        method: str,
        path: str,
        tr_id: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, str] | None = None,
        cont: str = "",
    ) -> httpx.Response:
        app_key = self._credential.app_key.get_secret_value()
        headers = {
            "authorization": f"Bearer {self._token.get_secret_value()}",
            "appkey": app_key,
            "appsecret": self._credential.app_secret.get_secret_value(),
            "tr_id": tr_id,
            "tr_cont": cont,
            "custtype": "P",
        }
        url = KIS_ENDPOINTS[self._mode].rest_url + path
        for attempt in range(1, _MAX_TRIES + 1):
            _throttle.wait(app_key, _INTERVAL[self._mode], self._sleep)
            try:
                response = self._http.request(
                    method, url, headers=headers, params=params, json=json
                )
                body: Any = response.json()
            except (httpx.HTTPError, ValueError):
                # 주문은 이미 접수됐을 수 있어 다시 보내지 않는다
                if method == "POST":
                    raise OrderUnknownError(
                        "KIS의 답을 받지 못해 주문이 접수됐는지 확인이 필요합니다."
                    ) from None
                if attempt == _MAX_TRIES:
                    raise BrokerError("KIS에 연결할 수 없습니다.") from None
                self._sleep(attempt)
                continue
            if not isinstance(body, dict):
                raise BrokerError("KIS 응답 형식이 예상과 다릅니다.")
            if body.get("rt_cd") == "0":
                return response
            if body.get("msg_cd") == _TOO_MANY and attempt < _MAX_TRIES:
                self._sleep(attempt)
                continue
            raise BrokerError(self._clean(body))
        raise AssertionError("도달하지 않는다")

    def _clean(self, body: dict[str, Any]) -> str:
        text = f"{str(body.get('msg1') or '').strip()} ({body.get('msg_cd') or '-'})"
        account = self._credential.account_no.get_secret_value()
        for secret in (
            self._credential.app_key.get_secret_value(),
            self._credential.app_secret.get_secret_value(),
            self._token.get_secret_value(),
            account,
            account[:8],
        ):
            text = text.replace(secret, "****")
        return f"KIS 오류: {text}"


def _receipt(body: dict[str, Any]) -> OrderReceipt:
    output = body.get("output") or {}
    number = output.get("ODNO") or output.get("odno")
    if not number:
        # 접수는 됐는데 번호를 모르는 상태라, 주문 조회로 찾게 한다
        raise OrderUnknownError("KIS가 주문번호를 돌려주지 않았습니다.")
    branch = output.get("KRX_FWDG_ORD_ORGNO") or output.get("krx_fwdg_ord_orgno")
    return OrderReceipt(number, branch or "")
