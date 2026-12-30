"""회원가입, 로그인, 세션. 설계는 docs/auth.md."""

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, select

from app.auth.models import LoginSession, User

# 아래 값은 잠정이다(docs/auth.md 미정)
SESSION_LIFETIME = timedelta(days=7)
MAX_FAILED_LOGINS = 5
LOCK_TIME = timedelta(minutes=5)
_SCRYPT = {"n": 2**14, "r": 8, "p": 5}


class AuthError(Exception):
    """사용자에게 보여 줄 수 있는 오류."""


class EmailTakenError(AuthError):
    pass


class LoginFailedError(AuthError):
    pass


class LockedError(AuthError):
    pass


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${_encode(salt)}${_encode(_digest(password, salt))}"


def verify_password(password: str, stored: str) -> bool:
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(
        _digest(password, base64.b64decode(salt)), base64.b64decode(digest)
    )


def _digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode()


# 없는 이메일에도 같은 계산을 해서, 응답 시간으로 가입 여부를 알 수 없게 한다
_DUMMY_HASH = hash_password(secrets.token_hex())


def sign_up(session: Session, email: str, password: str) -> User:
    user = User(
        email=email.lower(),
        password_hash=hash_password(password),
        created_at=datetime.now(UTC),
    )
    session.add(user)
    try:
        session.commit()
    except IntegrityError as e:
        session.rollback()
        raise EmailTakenError("이미 가입한 이메일입니다.") from e
    session.refresh(user)
    return user


def log_in(session: Session, email: str, password: str) -> User:
    now = datetime.now(UTC)
    # 동시에 여러 번 시도해도 실패 횟수를 빠뜨리지 않게 행을 잠근다
    user = session.exec(
        select(User).where(User.email == email.lower()).with_for_update()
    ).one_or_none()
    if user is None:
        verify_password(password, _DUMMY_HASH)
        raise LoginFailedError("이메일이나 비밀번호가 맞지 않습니다.")
    if user.locked_until and user.locked_until > now:
        raise LockedError("로그인에 여러 번 실패했습니다. 5분 뒤에 다시 해 주세요.")
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED_LOGINS:
            user.failed_logins, user.locked_until = 0, now + LOCK_TIME
        session.commit()
        raise LoginFailedError("이메일이나 비밀번호가 맞지 않습니다.")
    user.failed_logins, user.locked_until = 0, None
    session.commit()
    session.refresh(user)
    return user


def start_session(session: Session, user: User) -> str:
    """세션을 만들고 쿠키에 넣을 원문을 돌려준다."""
    assert user.id is not None
    now = datetime.now(UTC)
    session.exec(delete(LoginSession).where(col(LoginSession.expires_at) < now))
    token = secrets.token_urlsafe(32)
    session.add(
        LoginSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            expires_at=now + SESSION_LIFETIME,
        )
    )
    session.commit()
    return token


def find_user(session: Session, token: str) -> User | None:
    return session.exec(
        select(User)
        .join(LoginSession, col(LoginSession.user_id) == col(User.id))
        .where(
            LoginSession.token_hash == _token_hash(token),
            col(LoginSession.expires_at) > datetime.now(UTC),
        )
    ).one_or_none()


def end_session(session: Session, token: str) -> None:
    session.exec(
        delete(LoginSession).where(col(LoginSession.token_hash) == _token_hash(token))
    )
    session.commit()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
