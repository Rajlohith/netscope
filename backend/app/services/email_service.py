"""SMTP-backed email delivery abstraction for NetScope.

Reads SMTP configuration exclusively from Flask app config / environment variables.
Provides an in-memory backend for automated tests and a console logger fallback for
local development when no SMTP server is configured.
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage as StdEmailMessage
from typing import Protocol
from urllib.parse import quote

from flask import Flask, current_app

logger = logging.getLogger(__name__)


class EmailDeliveryError(Exception):
    """Raised when an outgoing email cannot be delivered."""


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text_body: str
    html_body: str | None = None
    sender: str | None = None


class EmailBackend(Protocol):
    def send(self, message: EmailMessage) -> None: ...


class SmtpEmailBackend:
    """Delivers email via SMTP using standard-library smtplib."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        use_tls: bool = True,
        username: str | None = None,
        password: str | None = None,
        default_sender: str = "noreply@netscope.local",
        timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.username = username
        self.password = password
        self.default_sender = default_sender
        self.timeout = timeout

    def send(self, message: EmailMessage) -> None:
        sender = message.sender or self.default_sender
        mime = StdEmailMessage()
        mime["Subject"] = message.subject
        mime["From"] = sender
        mime["To"] = message.to
        mime.set_content(message.text_body)
        if message.html_body:
            mime.add_alternative(message.html_body, subtype="html")

        try:
            if self.port == 465 and self.use_tls:
                context = ssl.create_default_context()
                with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=context) as smtp:
                    if self.username and self.password:
                        smtp.login(self.username, self.password)
                    smtp.send_message(mime)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                    if self.use_tls:
                        context = ssl.create_default_context()
                        smtp.starttls(context=context)
                    if self.username and self.password:
                        smtp.login(self.username, self.password)
                    smtp.send_message(mime)
        except (smtplib.SMTPException, OSError) as exc:
            logger.exception("SMTP delivery failed for recipient domain %s", _recipient_domain(message.to))
            raise EmailDeliveryError("Unable to deliver email right now.") from exc


class InMemoryEmailBackend:
    """Stores sent emails in memory (used by automated tests)."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    def send(self, message: EmailMessage) -> None:
        self.sent.append(message)

    def clear(self) -> None:
        self.sent.clear()


class ConsoleEmailBackend:
    """Logs outgoing emails instead of opening an SMTP connection (dev convenience only)."""

    def send(self, message: EmailMessage) -> None:
        logger.info(
            "Console email backend (no NETSCOPE_MAIL_SERVER configured):\n"
            "  To: %s\n  Subject: %s\n%s",
            message.to,
            message.subject,
            message.text_body,
        )


def _recipient_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1] if "@" in email else "unknown"


def get_email_backend(app: Flask | None = None) -> EmailBackend:
    """Return the configured EmailBackend for the Flask app."""
    target = app or current_app
    override = target.extensions.get("email_backend")
    if override is not None:
        return override

    host = target.config.get("MAIL_SERVER")
    if host:
        return SmtpEmailBackend(
            host=host,
            port=int(target.config.get("MAIL_PORT", 587)),
            use_tls=bool(target.config.get("MAIL_USE_TLS", True)),
            username=target.config.get("MAIL_USERNAME") or None,
            password=target.config.get("MAIL_PASSWORD") or None,
            default_sender=target.config.get("MAIL_DEFAULT_SENDER") or "noreply@netscope.local",
            timeout=float(target.config.get("MAIL_TIMEOUT_SECONDS", 10.0)),
        )

    if target.config.get("TESTING"):
        backend = InMemoryEmailBackend()
        target.extensions["email_backend"] = backend
        return backend

    if target.config.get("DEBUG") or target.config.get("ENV_NAME") == "development":
        return ConsoleEmailBackend()

    raise EmailDeliveryError("Email delivery is not configured on this server.")


def build_verification_url(raw_token: str, public_url: str | None = None) -> str:
    """Build the frontend verification link containing the raw single-use token."""
    base = (public_url or current_app.config.get("PUBLIC_URL") or "http://localhost:5173").rstrip("/")
    return f"{base}/verify-email?token={quote(raw_token, safe='')}"


def send_verification_email(recipient_email: str, verification_url: str, *, expires_in_hours: int = 24) -> None:
    """Compose and deliver the account verification email."""
    sender = current_app.config.get("MAIL_DEFAULT_SENDER") or "noreply@netscope.local"
    subject = "Verify your NetScope email address"
    text_body = (
        "Welcome to NetScope!\n\n"
        "Please verify your email address to activate your account by opening the link below:\n\n"
        f"{verification_url}\n\n"
        f"This link expires in {expires_in_hours} hour(s) and can only be used once.\n\n"
        "If you did not create a NetScope account, you can safely ignore this email."
    )
    html_body = (
        "<!doctype html><html><body style=\"font-family: -apple-system, BlinkMacSystemFont, "
        "'Segoe UI', sans-serif; color: #0f172a; line-height: 1.5;\">"
        "<div style=\"max-width: 520px; margin: 0 auto; padding: 24px;\">"
        "<h2 style=\"margin: 0 0 12px; color: #0f172a;\">Verify your NetScope email</h2>"
        "<p>Welcome to NetScope. Confirm your email address to activate your account:</p>"
        f"<p style=\"margin: 24px 0;\"><a href=\"{verification_url}\" "
        "style=\"background: #2563eb; color: #ffffff; text-decoration: none; "
        "padding: 10px 18px; border-radius: 6px; display: inline-block; font-weight: 600;\">"
        "Verify email address</a></p>"
        f"<p style=\"font-size: 13px; color: #475569;\">Or copy this link into your browser:<br>"
        f"<a href=\"{verification_url}\" style=\"color: #2563eb; word-break: break-all;\">"
        f"{verification_url}</a></p>"
        f"<p style=\"font-size: 13px; color: #64748b;\">This link expires in {expires_in_hours} "
        "hour(s) and can only be used once.</p>"
        "<p style=\"font-size: 12px; color: #94a3b8;\">If you did not create a NetScope account, "
        "you can safely ignore this email.</p>"
        "</div></body></html>"
    )
    backend = get_email_backend()
    backend.send(
        EmailMessage(
            to=recipient_email,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            sender=sender,
        )
    )
