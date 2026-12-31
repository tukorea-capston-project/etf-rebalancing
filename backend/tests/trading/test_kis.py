"""KIS 요청 형식과 오류 처리. 실제 KIS를 부르지 않고 응답을 흉내 낸다."""

import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlmodel import Session

from app.auth.service import sign_up
from app.core import crypto
from app.core.clock import KST, now_utc
from app.core.config import KisMode
from app.trading import credentials
from app.trading.broker import BrokerError, OrderReceipt, OrderUnknownError, Side
from app.trading.kis import KisClient, KisCredential, KisToken, issue_token
from app.trading.models import KisAccount

SECRETS = {"key": "APPKEY-SECRET", "secret": "APPSECRET-SECRET", "no": "5012345601"}
CREDENTIAL = KisCredential(
    SecretStr(SECRETS["key"]), SecretStr(SECRETS["secret"]), SecretStr(SECRETS["no"])
)
OK = {"rt_cd": "0", "msg_cd": "0", "msg1": "정상"}


def client(
    handler: Callable[[httpx.Request], httpx.Response],
    mode: KisMode = KisMode.MOCK,
    *,
    allowed: bool = True,
) -> KisClient:
    return KisClient(
        mode,
        CREDENTIAL,
        SecretStr("TOKEN-SECRET"),
        orders_allowed=allowed,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda _: None,
    )


@pytest.mark.parametrize(
    ("mode", "side", "tr_id", "host"),
    [
        (KisMode.MOCK, Side.BUY, "VTTC0012U", "openapivts.koreainvestment.com"),
        (KisMode.MOCK, Side.SELL, "VTTC0011U", "openapivts.koreainvestment.com"),
        (KisMode.REAL, Side.BUY, "TTTC0012U", "openapi.koreainvestment.com"),
        (KisMode.REAL, Side.SELL, "TTTC0011U", "openapi.koreainvestment.com"),
    ],
)
def test_지정가_주문의_주소와_내용(
    mode: KisMode, side: Side, tr_id: str, host: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        output = {"KRX_FWDG_ORD_ORGNO": "91252", "ODNO": "0000117057"}
        return httpx.Response(200, json={**OK, "output": output})

    receipt = client(handler, mode).place(side, "0184E0", 3, 10_005)
    assert receipt == OrderReceipt("0000117057", "91252")
    [request] = seen
    body = json.loads(request.content)
    assert request.url.host == host
    assert request.url.path == "/uapi/domestic-stock/v1/trading/order-cash"
    assert request.headers["tr_id"] == tr_id
    assert (body["CANO"], body["ACNT_PRDT_CD"]) == ("50123456", "01")
    assert (body["PDNO"], body["ORD_QTY"], body["ORD_UNPR"]) == ("0184E0", "3", "10005")
    assert body["ORD_DVSN"] == "00"


def test_주문을_허용하지_않으면_요청을_보내지_않는다() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        pytest.fail("주문을 보냈다")

    blocked = client(handler, KisMode.REAL, allowed=False)
    with pytest.raises(BrokerError, match="스위치"):
        blocked.place(Side.BUY, "069500", 1, 1)
    with pytest.raises(BrokerError, match="스위치"):
        blocked.amend(OrderReceipt("1", "1"), 1, 1)


def test_주문_답을_받지_못하면_다시_보내지_않는다() -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("늦다")

    with pytest.raises(OrderUnknownError):
        client(handler).place(Side.BUY, "069500", 1, 1)
    assert len(calls) == 1


def test_초당_호출을_넘으면_다시_보낸다() -> None:
    answers: list[dict[str, Any]] = [
        {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과"},
        {**OK, "output": {"nrcvb_buy_amt": "123456"}},
    ]
    found = client(lambda _: httpx.Response(200, json=answers.pop(0)))
    assert found.buyable_cash() == 123_456


def test_오류_문장에_자격_증명이_섞여_있어도_지운다() -> None:
    message = " ".join([*SECRETS.values(), "TOKEN-SECRET", "50123456"])
    body = {"rt_cd": "1", "msg_cd": "X", "msg1": message}
    with pytest.raises(BrokerError) as e:
        client(lambda _: httpx.Response(200, json=body)).buyable_cash()
    for secret in (*SECRETS.values(), "TOKEN-SECRET", "50123456"):
        assert secret not in str(e.value)


def test_잔고는_이어지는_쪽까지_받는다() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        first = request.headers["tr_cont"] == ""
        code, quantity = ("069500", "10") if first else ("360750", "0")
        row = {"pdno": code, "hldg_qty": quantity, "pchs_avg_pric": "10005.5000"}
        return httpx.Response(
            200,
            headers={"tr_cont": "M" if first else "D"},
            json={
                **OK,
                "ctx_area_fk100": "F",
                "ctx_area_nk100": "N",
                "output1": [row],
                "output2": [{"prvs_rcdl_excc_amt": "1000000"}],
            },
        )

    balance = client(handler).balance()
    assert balance.cash == 1_000_000
    assert {c: p.quantity for c, p in balance.positions.items()} == {"069500": 10}


def test_주문_조회에서_정정한_주문의_원래_번호를_읽는다() -> None:
    row = {
        "odno": "0000000002", "orgn_odno": "0000000001", "ord_gno_brno": "06010",
        "pdno": "069500", "sll_buy_dvsn_cd": "01", "ord_qty": "5",
        "ord_unpr": "10000", "tot_ccld_qty": "2", "tot_ccld_amt": "20000",
        "rmn_qty": "3",
    }  # fmt: skip
    first = {**row, "odno": "0000000001", "orgn_odno": ""}
    body = {**OK, "output1": [first, row], "output2": {}}
    found = client(lambda _: httpx.Response(200, json=body)).orders(date(2026, 1, 5))
    assert [o.origin_no for o in found] == ["", "0000000001"]
    assert (found[1].side, found[1].filled, found[1].remaining) == (Side.SELL, 2, 3)


def test_종가는_수정하지_않은_그날_값만_쓴다() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["FID_ORG_ADJ_PRC"] == "1"
        rows = [{"stck_bsop_date": "20260105", "stck_clpr": "10010"}]
        return httpx.Response(200, json={**OK, "output2": rows})

    found = client(handler)
    assert found.close_price("069500", date(2026, 1, 5)) == 10_010
    assert found.close_price("069500", date(2026, 1, 6)) is None


def test_토큰_만료_시각은_한국_시간이다() -> None:
    body = {
        "access_token": "T",
        "access_token_token_expired": "2026-01-06 08:00:00",
    }
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )
    token = issue_token(KisMode.MOCK, CREDENTIAL, http)
    assert token.expires_at == datetime(2026, 1, 6, 8, tzinfo=KST)


def test_토큰을_1분_안에_다시_받으려_하면_그렇게_알린다() -> None:
    http = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(403, json={"error_code": "EGW00133"})
        )
    )
    with pytest.raises(BrokerError, match="1분"):
        issue_token(KisMode.MOCK, CREDENTIAL, http)


def test_구성종목_비중은_ETF_순자산에서_차지하는_값이다() -> None:
    """KIS의 비중은 값이 나온 종목끼리의 비율이라 쓰지 않는다."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["FID_INPUT_ISCD"] == "0162Z0"
        assert request.headers["tr_id"] == "FHKST121600C0"
        row = {"etf_cnfg_issu_rlim": "50.00", "etf_cnfg_issu_avls": "250000"}
        return httpx.Response(
            200,
            json={
                **OK,
                "output1": {
                    "nav": "100.00",
                    "etf_cu_unit_scrt_cnt": "10000",
                    "etf_cnfg_issu_cnt": "11",
                },
                "output2": [
                    {**row, "stck_shrn_iscd": "005930", "hts_kor_isnm": "삼성전자"},
                    {**row, "stck_shrn_iscd": "000660", "hts_kor_isnm": "SK하이닉스"},
                ],
            },
        )

    found = client(handler).components("0162Z0")
    assert found.count == 11
    assert [(c.code, c.weight) for c in found.items] == [
        ("005930", 0.25),
        ("000660", 0.25),
    ]


# --- 저장 -------------------------------------------------------------------------


@pytest.fixture
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    local = crypto.LocalMasterKey(SecretStr(base64.b64encode(b"k" * 32).decode()))
    monkeypatch.setattr(crypto, "get_master_key", lambda: local)


def token(hours: int = 24) -> KisToken:
    return KisToken(SecretStr("TOKEN-SECRET"), now_utc() + timedelta(hours=hours))


@pytest.mark.usefixtures("_key")
def test_자격_증명은_암호화해_저장하고_토큰은_다시_발급하지_않는다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = sign_up(db, "a@example.com", "password-1234").id
    assert user_id is not None
    account = credentials.register(
        db, user_id, KisMode.MOCK, CREDENTIAL, lambda *_: token(), lambda *_: None
    )
    assert account.account_masked == "****3456"
    stored = f"{account.credential}{account.token}"
    for secret in (*SECRETS.values(), "TOKEN-SECRET"):
        assert secret not in stored
    monkeypatch.setattr(
        credentials, "issue_token", lambda *_: pytest.fail("또 발급했다")
    )
    credentials.open_broker(db, user_id, KisMode.MOCK)


@pytest.mark.usefixtures("_key")
def test_만료가_가까우면_새로_받아_되돌려도_남기고_1분에_한_번만_받는다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = sign_up(db, "a@example.com", "password-1234").id
    assert user_id is not None
    credentials.register(
        db, user_id, KisMode.MOCK, CREDENTIAL, lambda *_: token(1), lambda *_: None
    )
    with pytest.raises(credentials.CredentialError, match="1분"):
        credentials.open_broker(db, user_id, KisMode.MOCK)
    db.rollback()
    account = db.get_one(KisAccount, (user_id, KisMode.MOCK))
    account.token_requested_at = now_utc() - timedelta(minutes=2)
    db.commit()
    issued: list[int] = []

    def issue(*_: object) -> KisToken:
        issued.append(1)
        return token()

    monkeypatch.setattr(credentials, "issue_token", issue)
    credentials.open_broker(db, user_id, KisMode.MOCK)
    db.rollback()
    credentials.open_broker(db, user_id, KisMode.MOCK)
    assert len(issued) == 1


@pytest.mark.usefixtures("_key")
def test_계좌를_조회하지_못하면_등록하지_않는다(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """토큰은 앱키만 보고 나온다. 틀린 계좌번호를 저장하면 운용을 시작할 때에야 드러난다."""
    user_id = sign_up(db, "a@example.com", "password-1234").id
    assert user_id is not None
    body = {"rt_cd": "2", "msg_cd": "OPSQ2000", "msg1": "INVALID_CHECK_ACNO"}
    refused = client(lambda _: httpx.Response(200, json=body))
    monkeypatch.setattr(credentials, "KisClient", lambda *_, **__: refused)
    with pytest.raises(credentials.CredentialError, match="계좌번호"):
        credentials.register(db, user_id, KisMode.MOCK, CREDENTIAL, lambda *_: token())
    db.rollback()
    assert credentials.find_account(db, user_id, KisMode.MOCK) is None


def test_등록하지_않은_계좌는_열_수_없다(db: Session) -> None:
    with pytest.raises(credentials.CredentialError, match="등록"):
        credentials.open_broker(db, 1, KisMode.REAL)
