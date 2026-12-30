"""로그인 API와 로그인 확인 의존성."""

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, EmailStr, Field, SecretStr
from sqlmodel import Session

from app.auth import service
from app.auth.models import User
from app.core.db import get_session

COOKIE = "session"

router = APIRouter(prefix="/auth", tags=["auth"])
DbSession = Annotated[Session, Depends(get_session)]
SessionCookie = Annotated[str | None, Cookie(alias=COOKIE)]


class SignUpRequest(BaseModel):
    email: EmailStr
    password: SecretStr = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: SecretStr = Field(max_length=128)


class UserView(BaseModel):
    email: str


def current_user_id(session: DbSession, token: SessionCookie = None) -> int:
    user = service.find_user(session, token) if token else None
    if user is None or user.id is None:
        raise HTTPException(401, "로그인이 필요합니다.")
    return user.id


UserId = Annotated[int, Depends(current_user_id)]


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(service.SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=True,
        samesite="strict",
    )


@router.post("/signup", status_code=201)
def sign_up(body: SignUpRequest, response: Response, session: DbSession) -> UserView:
    try:
        user = service.sign_up(session, body.email, body.password.get_secret_value())
    except service.EmailTakenError as e:
        raise HTTPException(409, str(e)) from e
    _set_cookie(response, service.start_session(session, user))
    return UserView(email=body.email.lower())


@router.post("/login")
def log_in(body: LoginRequest, response: Response, session: DbSession) -> UserView:
    try:
        user = service.log_in(session, body.email, body.password.get_secret_value())
    except service.LockedError as e:
        raise HTTPException(429, str(e)) from e
    except service.LoginFailedError as e:
        raise HTTPException(401, str(e)) from e
    _set_cookie(response, service.start_session(session, user))
    return UserView(email=body.email.lower())


@router.post("/logout", status_code=204)
def log_out(
    response: Response, session: DbSession, token: SessionCookie = None
) -> None:
    if token:
        service.end_session(session, token)
    response.delete_cookie(COOKIE, httponly=True, secure=True, samesite="strict")


@router.get("/me")
def me(user_id: UserId, session: DbSession) -> UserView:
    user = session.get(User, user_id)
    assert user is not None
    return UserView(email=user.email)
