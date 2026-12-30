"""쌓인 알림을 이메일로 보낸다. 예약 작업 워커가 부른다(docs/trading.md 알림)."""

import logging
import smtplib
from collections.abc import Callable
from datetime import timedelta
from email.message import EmailMessage

from sqlmodel import Session, col, select

from app.auth.models import User
from app.core.clock import now_utc
from app.core.config import Settings
from app.trading.models import Notification

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 5
_GIVE_UP_AFTER = timedelta(days=1)  # 지난 알림을 뒤늦게 몰아서 보내지 않는다
_TIMEOUT = 15

type SendMail = Callable[[Settings, EmailMessage], None]


def _send_smtp(settings: Settings, message: EmailMessage) -> None:
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT) as smtp:
        smtp.starttls()
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password.get_secret_value())
        smtp.send_message(message)


def send_pending(
    session: Session, settings: Settings, send: SendMail = _send_smtp
) -> int:
    """보내지 못한 알림을 보내고 보낸 수를 돌려준다."""
    if not settings.smtp_host:
        return 0
    rows = session.exec(
        select(Notification, User.email)
        .join(User, col(User.id) == col(Notification.user_id))
        .where(
            col(Notification.sent_at).is_(None),
            Notification.attempts < _MAX_ATTEMPTS,
            Notification.created_at > now_utc() - _GIVE_UP_AFTER,
        )
        .order_by(col(Notification.id))
        .limit(50)
    ).all()
    sent = 0
    for notice, email in rows:
        message = EmailMessage()
        message["Subject"] = f"[ETF 리밸런싱] {notice.subject}"
        message["From"] = settings.smtp_from
        message["To"] = email
        message.set_content(notice.body)
        notice.attempts += 1
        try:
            send(settings, message)
        except (OSError, smtplib.SMTPException) as e:
            # 받는 주소가 들어 있을 수 있어 예외 원문은 남기지 않는다
            logger.warning("알림 %s 발송 실패: %s", notice.id, type(e).__name__)
        else:
            notice.sent_at = now_utc()
            sent += 1
        session.add(notice)
        session.commit()
    return sent
