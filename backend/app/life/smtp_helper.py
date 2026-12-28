"""可选 SMTP 邮件提醒（只发给用户自己配置的 smtp_to；不记录/返回密码）。"""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

from ..config import get_settings


def _recipients(settings: Any) -> list[str]:
    raw = str(getattr(settings, "smtp_to", "") or "")
    return [part.strip() for part in raw.replace(";", ",").split(",") if part.strip()]


def send_email(subject: str, body: str, *, settings: Any = None) -> None:
    """同步发送一封纯文本邮件；未配置/失败抛异常（调用方记录 failed/skipped）。"""
    settings = settings or get_settings()
    recipients = _recipients(settings)
    if not recipients:
        raise ValueError("未配置 SMTP 收件人（SMTP_TO）")
    sender = str(getattr(settings, "smtp_from", "") or "").strip() or str(getattr(settings, "smtp_user", "") or "").strip()
    if not sender:
        raise ValueError("未配置 SMTP 发件人（SMTP_FROM）")
    host = str(getattr(settings, "smtp_host", "") or "").strip()
    if not host:
        raise ValueError("未配置 SMTP_HOST")
    port = int(getattr(settings, "smtp_port", 587) or 587)
    timeout = float(getattr(settings, "smtp_timeout_seconds", 10) or 10)

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(body)

    if port == 465:
        client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout)
    else:
        client = smtplib.SMTP(host, port, timeout=timeout)
    try:
        client.ehlo()
        if port != 465 and bool(getattr(settings, "smtp_tls", True)):
            client.starttls()
            client.ehlo()
        user = str(getattr(settings, "smtp_user", "") or "").strip()
        if user:
            client.login(user, str(getattr(settings, "smtp_password", "") or ""))
        client.send_message(message, from_addr=sender, to_addrs=recipients)
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001 - 关闭失败不影响发送结果
            pass
