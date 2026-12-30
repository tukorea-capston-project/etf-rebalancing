"""회원가입, 로그인, 세션 테스트."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, select

from app.auth.models import LoginSession, User
from tests.api import new_client, signed_up

EMAIL, PASSWORD = "gildong@example.com", "password-1234"


def login(client, password: str = PASSWORD, email: str = EMAIL):
    return client.post("/api/auth/login", json={"email": email, "password": password})


@pytest.fixture(autouse=True)
def _db(db: Session) -> None:
    pass


def test_가입하면_로그인되고_로그아웃하면_세션이_사라진다(db: Session) -> None:
    client = signed_up("GilDong@example.com")
    assert client.get("/api/auth/me").json() == {"email": EMAIL}
    token = client.cookies["session"]

    assert client.post("/api/auth/logout").status_code == 204
    client.cookies.set("session", token)
    assert client.get("/api/auth/me").status_code == 401


def test_쿠키는_HttpOnly_Secure_Strict다() -> None:
    body = {"email": EMAIL, "password": PASSWORD}
    header = new_client().post("/api/auth/signup", json=body).headers["set-cookie"]
    assert "HttpOnly" in header and "Secure" in header and "SameSite=strict" in header


def test_비밀번호와_세션_원문을_DB에_남기지_않는다(db: Session) -> None:
    client = signed_up(EMAIL)
    user = db.exec(select(User)).one()
    assert PASSWORD not in user.password_hash
    assert db.exec(select(LoginSession)).one().token_hash != client.cookies.get(
        "session"
    )


def test_같은_이메일로_두_번_가입할_수_없다() -> None:
    signed_up(EMAIL)
    body = {"email": EMAIL.upper(), "password": PASSWORD}
    assert new_client().post("/api/auth/signup", json=body).status_code == 409


def test_틀린_비밀번호와_없는_이메일은_같은_답을_준다() -> None:
    signed_up(EMAIL)
    wrong = login(new_client(), "wrong-password")
    unknown = login(new_client(), email="nobody@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_다섯_번_틀리면_맞는_비밀번호도_잠시_막고_시간이_지나면_푼다(
    db: Session,
) -> None:
    signed_up(EMAIL)
    client = new_client()
    for _ in range(5):
        assert login(client, "wrong-password").status_code == 401
    assert login(client).status_code == 429

    user = db.exec(select(User)).one()
    user.locked_until = datetime.now(UTC) - timedelta(seconds=1)
    db.add(user)
    db.commit()
    assert login(client).status_code == 200


def test_만료된_세션은_쓸_수_없다(db: Session) -> None:
    client = signed_up(EMAIL)
    row = db.exec(select(LoginSession)).one()
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.add(row)
    db.commit()
    assert client.get("/api/auth/me").status_code == 401


def test_형식_오류_응답에_비밀번호가_없다() -> None:
    body = {"email": "이메일아님", "password": "short"}
    response = new_client().post("/api/auth/signup", json=body)
    assert response.status_code == 422
    assert "short" not in response.text


def test_다른_사이트에서_온_요청은_막는다() -> None:
    client = signed_up(EMAIL)
    headers = {"Sec-Fetch-Site": "cross-site"}
    assert client.post("/api/auth/logout", headers=headers).status_code == 403
    assert client.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize(
    "path",
    ["/api/market", "/api/strategies", "/api/drafts/dr_1", "/api/backtests/1"],
)
def test_로그인하지_않으면_데이터를_볼_수_없다(path: str) -> None:
    assert new_client().get(path).status_code == 401
