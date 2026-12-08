"""The digest as a plain-text email to the owner's own address, and nobody else.

Off unless --email is passed. Uses an SMTP account you own (e.g. Gmail with an app password):
SMTP_USER, SMTP_APP_PASSWORD, DIGEST_EMAIL_TO in .env. The recipient must be the same address
as SMTP_USER; anything else is refused before a connection is opened.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage


class NotOwnAddress(ValueError):
    pass


def check_recipient(smtp_user: str | None, to: str | None) -> str:
    u, t = (smtp_user or "").strip().lower(), (to or "").strip().lower()
    if not u or not t:
        raise NotOwnAddress("SMTP_USER and DIGEST_EMAIL_TO must both be set")
    if u != t or "," in t or ";" in t:
        raise NotOwnAddress(
            "the digest only goes to your own address (DIGEST_EMAIL_TO = SMTP_USER)"
        )
    return t


def send(subject: str, body: str, smtp_user: str, password: str, to: str,
         host: str = "smtp.gmail.com", port: int = 465) -> None:  # fmt: skip
    to = check_recipient(smtp_user, to)
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = smtp_user, to, subject
    msg.set_content(body)
    with smtplib.SMTP_SSL(host, port, timeout=30) as s:
        s.login(smtp_user, password)
        s.send_message(msg)
