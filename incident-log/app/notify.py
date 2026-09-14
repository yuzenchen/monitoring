"""通知送出:Telegram(Bot API)、Email(SMTP)、LINE(Phase 2 預留)。"""
import smtplib
from email.message import EmailMessage
from email.utils import formataddr
from typing import Optional

import httpx

from .config import read_secret, registry


class NotifyError(Exception):
    pass


def telegram_send(chat_id: int | str, text: str, parse_mode: str = "HTML") -> None:
    token = read_secret("telegram_token")
    if not token:
        raise NotifyError("telegram_token 未設定")
    r = httpx.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text[:4000], "parse_mode": parse_mode, "disable_web_page_preview": True},
        timeout=20,
    )
    if r.status_code != 200:
        raise NotifyError(f"Telegram {r.status_code}: {r.text[:200]}")


def email_send(to: list[str], subject: str, html: str, text: Optional[str] = None) -> None:
    smtp = registry.smtp()
    if not smtp:
        raise NotifyError("SMTP 未設定(clients.yml smtp 或 secrets/smtp_password 缺少)")
    host, _, port = smtp["smarthost"].partition(":")
    addr = (smtp.get("from") or smtp["username"]).strip()
    name = (smtp.get("display_name") or "").strip()
    msg = EmailMessage()
    msg["From"] = formataddr((name, addr)) if name else addr
    msg["To"] = ", ".join(to)
    if smtp.get("reply_to"):
        msg["Reply-To"] = smtp["reply_to"]
    msg["Subject"] = subject
    msg.set_content(text or "請以支援 HTML 的信件軟體開啟。")
    msg.add_alternative(html, subtype="html")
    with smtplib.SMTP(host, int(port or 587), timeout=30) as s:
        s.starttls()
        s.login(smtp["username"], read_secret("smtp_password") or "")
        s.send_message(msg)


def line_push(target: dict, text: str) -> None:
    """LINE Messaging API push — Phase 2。需求見 docs/LINE-需求.md。"""
    token = read_secret("line_channel_token")
    if not token or not target:
        raise NotifyError("line_not_configured")
    r = httpx.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": target["id"], "messages": [{"type": "text", "text": text[:5000]}]},
        timeout=20,
    )
    if r.status_code != 200:
        raise NotifyError(f"LINE {r.status_code}: {r.text[:200]}")
