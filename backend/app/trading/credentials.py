"""KIS 자격 증명 등록·삭제와 접근 토큰. 원문은 암호화해서만 저장하고 돌려주지 않는다."""

import json
from collections.abc import Callable
from datetime import timedelta

from pydantic import SecretStr
from sqlmodel import Session, select

from app.core import crypto
from app.core.clock import now_utc
from app.core.config import KisMode, get_settings
from app.trading.broker import Broker, BrokerError
from app.trading.kis import KisClient, KisCredential, KisToken, issue_token
from app.trading.models import KisAccount

# 만료 직전의 토큰을 쓰다 주문 도중에 끊기지 않게 여유를 둔다
_RENEW_BEFORE = timedelta(hours=2)
_ISSUE_INTERVAL = timedelta(minutes=1)  # KIS 제한: 1분에 1회

type OpenBroker = Callable[[Session, int, KisMode], Broker]
type IssueToken = Callable[[KisMode, KisCredential], KisToken]
type CheckAccount = Callable[[KisMode, KisCredential, KisToken], None]


class CredentialError(Exception):
    """자격 증명을 쓸 수 없다. 메시지를 사용자에게 보여 준다."""


def _context(user_id: int, mode: KisMode, what: str) -> str:
    return f"{user_id}:{mode.value}:{what}"


def find_account(
    session: Session, user_id: int, mode: KisMode, *, lock: bool = False
) -> KisAccount | None:
    query = select(KisAccount).where(
        KisAccount.user_id == user_id, KisAccount.mode == mode
    )
    return session.exec(query.with_for_update() if lock else query).one_or_none()


def check_account(mode: KisMode, credential: KisCredential, token: KisToken) -> None:
    """잔고를 조회해 본다. 토큰은 앱키만 보므로 계좌번호가 틀려도 발급된다."""
    try:
        KisClient(mode, credential, token.value, orders_allowed=False).balance()
    except BrokerError as e:
        raise CredentialError(
            f"앱키는 맞지만 계좌를 조회하지 못했습니다. {_name(mode)} 계좌번호가 맞는지 "
            f"확인하고 1분 뒤 다시 등록해 주세요. ({e})"
        ) from None


def register(
    session: Session,
    user_id: int,
    mode: KisMode,
    credential: KisCredential,
    issue: IssueToken = issue_token,
    check: CheckAccount = check_account,
) -> KisAccount:
    """토큰을 발급하고 잔고를 조회해 보고 맞으면 저장한다. 발급한 토큰은 그대로 쓴다."""
    account = find_account(session, user_id, mode, lock=True)
    if account is not None:
        _check_interval(account)
    try:
        token = issue(mode, credential)
    except BrokerError as e:
        raise CredentialError(str(e)) from None
    check(mode, credential, token)
    if account is None:
        account = KisAccount(
            user_id=user_id,
            mode=mode,
            credential="",
            account_masked="",
            registered_at=now_utc(),
        )
    number = credential.account_no.get_secret_value()
    account.credential = crypto.encrypt(
        crypto.get_master_key(),
        json.dumps(
            {
                "app_key": credential.app_key.get_secret_value(),
                "app_secret": credential.app_secret.get_secret_value(),
                "account_no": number,
            }
        ),
        _context(user_id, mode, "credential"),
    )
    account.account_masked = f"****{number[4:8]}"
    account.registered_at = now_utc()
    _keep_token(account, token)
    session.add(account)
    session.commit()
    session.refresh(account)
    return account


def delete(session: Session, user_id: int, mode: KisMode) -> None:
    account = find_account(session, user_id, mode, lock=True)
    if account is not None:
        session.delete(account)
    session.commit()


def open_broker(session: Session, user_id: int, mode: KisMode) -> Broker:
    """그 사용자의 계좌에 연결한다. 토큰이 남아 있으면 다시 발급하지 않는다."""
    account = find_account(session, user_id, mode)
    if account is None:
        raise CredentialError(f"{_name(mode)} 계좌가 등록되어 있지 않습니다.")
    stored = json.loads(
        crypto.decrypt(
            crypto.get_master_key(),
            account.credential,
            _context(user_id, mode, "credential"),
        )
    )
    credential = KisCredential(**{k: SecretStr(v) for k, v in stored.items()})
    return KisClient(
        mode,
        credential,
        _token(session, account, credential),
        orders_allowed=mode is KisMode.MOCK or get_settings().real_trading_enabled,
    )


def _token(
    session: Session, account: KisAccount, credential: KisCredential
) -> SecretStr:
    context = _context(account.user_id, KisMode(account.mode), "token")
    if (
        account.token
        and account.token_expires_at
        and account.token_expires_at - now_utc() > _RENEW_BEFORE
    ):
        return SecretStr(
            crypto.decrypt(crypto.get_master_key(), account.token, context)
        )
    # 부르는 쪽이 되돌리더라도 발급한 토큰은 남아야 해서 따로 저장한다. 잃으면 다시 발급해야 하고
    # 그때마다 계좌 주인에게 알림톡이 간다
    mode = KisMode(account.mode)
    with Session(session.get_bind()) as own:
        row = find_account(own, account.user_id, mode, lock=True)
        if row is None:
            raise CredentialError(f"{_name(mode)} 계좌가 등록되어 있지 않습니다.")
        _check_interval(row)
        row.token_requested_at = now_utc()
        own.add(row)
        own.commit()
        token = issue_token(mode, credential)
        _keep_token(row, token)
        own.add(row)
        own.commit()
    session.refresh(account)
    return token.value


def _keep_token(account: KisAccount, token: KisToken) -> None:
    account.token = crypto.encrypt(
        crypto.get_master_key(),
        token.value.get_secret_value(),
        _context(account.user_id, KisMode(account.mode), "token"),
    )
    account.token_expires_at = token.expires_at
    account.token_requested_at = now_utc()


def _check_interval(account: KisAccount) -> None:
    last = account.token_requested_at
    if last and now_utc() - last < _ISSUE_INTERVAL:
        raise CredentialError(
            "KIS 접근 토큰은 1분에 한 번만 받을 수 있습니다. 잠시 뒤 다시 시도해 주세요."
        )


def _name(mode: KisMode) -> str:
    return "모의투자" if mode is KisMode.MOCK else "실전투자"
