"""계좌 등록부터 시작·중지까지 API로 따라간다. KIS는 가짜다."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.main import app
from app.portfolio.rebalance import Position
from app.trading.broker import Component, Components
from app.trading.models import KisAccount
from app.trading.planning import Market
from app.trading.router import get_open_broker
from tests.api import new_client, signed_up
from tests.trading.conftest import PASSWORD, Desk

BODY = {
    "app_key": "APPKEY-SECRET-1",
    "app_secret": "APPSECRET-SECRET-1",
    "account_no": "50123456-01",
}


@pytest.fixture
def client(desk: Desk) -> Iterator[TestClient]:
    app.dependency_overrides[get_open_broker] = lambda: desk.accounts
    found = new_client()
    login = {"email": "a@example.com", "password": PASSWORD}
    assert found.post("/api/auth/login", json=login).status_code == 200
    yield found
    app.dependency_overrides.clear()


def test_시작하고_긴급_중지하고_재개한다(client: TestClient, desk: Desk) -> None:
    job = desk.approve()
    desk.db.commit()
    assert client.get("/api/trading/operation").json()["status"] == "종료"
    preview = client.get(
        "/api/trading/operation/start-preview", params={"backtest_id": job}
    )
    assert preview.json()["cautions"] == []
    started = client.post("/api/trading/operation/start", json={"backtest_id": job})
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "시작대기"
    assert started.json()["strategy_name"] == "테스트"
    again = client.post("/api/trading/operation/start", json={"backtest_id": job})
    assert again.status_code == 409
    assert client.get("/api/trading/balance").json()["cash"] == 10_000_000

    stopped = client.post("/api/trading/operation/emergency-stop")
    assert stopped.json() == {"cancelled": True}
    assert client.get("/api/trading/operation").json()["halt_reason"] == "긴급중지"
    resumed = client.post("/api/trading/operation/resume", json={})
    assert resumed.json()["halt_reason"] is None
    assert client.get("/api/trading/notices").json()
    assert client.get("/api/macro").json()["as_of"] is None


def test_확인이_필요한_요청은_화면이_구분할_수_있다(
    client: TestClient, desk: Desk
) -> None:
    desk.accounts.mock.cash = 1_000_000
    job = desk.approve()
    body = {"backtest_id": job}
    refused = client.post("/api/trading/operation/start", json=body)
    assert refused.status_code == 409 and refused.json()["needs_confirmation"]
    body["confirmed"] = True
    assert client.post("/api/trading/operation/start", json=body).status_code == 200


def test_주문_기록은_자기_것만_보인다(client: TestClient, desk: Desk) -> None:
    desk.run_until_started()
    [batch] = client.get("/api/trading/orders").json()
    assert batch["kind"] == "전체" and batch["status"] == "완료"
    assert {o["code"] for o in batch["orders"]} == set(desk.record.holdings)
    assert all(o["filled"] == o["quantity"] and o["name"] for o in batch["orders"])
    assert signed_up("b@example.com").get("/api/trading/orders").json() == []


def test_구성종목은_여러_ETF를_합치고_받지_못한_부분을_드러낸다(
    client: TestClient, desk: Desk
) -> None:
    broker = desk.accounts.mock
    market = Market.load(desk.db)
    codes = ("069500", "229200", "360750")
    price = {c: market.last_price(c) or 0 for c in codes}
    broker.held = {c: Position(10) for c in codes}
    broker.cash = 0
    samsung = Component("005930", "삼성전자", 0.5)
    broker.inside = {
        "069500": Components(201, [samsung, Component("000660", "SK하이닉스", 0.2)]),
        "229200": Components(50, [samsung]),
    }
    found = client.get("/api/trading/components").json()
    total = sum(price.values())
    share = {c: p / total for c, p in price.items()}
    first, second = found["components"]
    assert first["code"] == "005930" and len(first["etfs"]) == 2
    assert first["weight"] == pytest.approx(0.5 * (share["069500"] + share["229200"]))
    assert second["weight"] == pytest.approx(0.2 * share["069500"])
    # 조회하지 못한 ETF가 있어도 나머지는 보여 준다
    assert {e["code"]: e["count"] for e in found["etfs"]} == {
        "069500": 201,
        "229200": 50,
        "360750": None,
    }
    assert found["cash"] + found["unknown"] + first["weight"] + second[
        "weight"
    ] == pytest.approx(1)
    assert new_client().get("/api/trading/components").status_code == 401


def test_다른_사용자의_백테스트로는_시작할_수_없다(
    client: TestClient, desk: Desk
) -> None:
    job = desk.approve()
    other = signed_up("b@example.com")
    response = other.post("/api/trading/operation/start", json={"backtest_id": job})
    assert response.status_code == 404
    assert new_client().get("/api/trading/operation").status_code == 401


def test_자격_증명은_어떤_응답에도_나오지_않는다(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db: Session
) -> None:
    from app.trading import credentials
    from app.trading.credentials import CredentialError

    def refuse(*_: object, **__: object) -> KisAccount:
        raise CredentialError("KIS가 접근 토큰을 발급하지 않았습니다.")

    monkeypatch.setattr(credentials, "register", refuse)
    wrong = client.put("/api/trading/accounts/mock", json=BODY)
    assert wrong.status_code == 409
    short = client.put("/api/trading/accounts/mock", json={**BODY, "account_no": "501"})
    assert short.status_code == 422 and "10자리" in short.json()["detail"]
    for response in (wrong, short):
        for secret in BODY.values():
            assert secret not in response.text
