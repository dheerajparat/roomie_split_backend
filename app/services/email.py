"""Transactional email delivery service (Brevo -> Resend -> SMTP)."""

from email.message import EmailMessage
from html import escape
import json
import logging
import smtplib
import socket
import urllib.error
import urllib.request

from app.core.config import settings
from app.core.logging import mask_email

logger = logging.getLogger(__name__)


def _build_reset_email_html(reset_url: str) -> str:
    safe_url = escape(reset_url, quote=True)
    return f"""
    <div style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto">
      <h2 style="color:#333">Reset your RoomieSplit password</h2>
      <p>We received a request to reset your password. Click the button below
         to choose a new one. The link expires in
         {settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES} minutes.</p>
      <a href="{safe_url}"
         style="display:inline-block;padding:12px 24px;background:#4F46E5;
                color:#fff;text-decoration:none;border-radius:6px;font-weight:bold">
        Reset Password
      </a>
      <p style="margin-top:24px;color:#888;font-size:13px">
        If you didn't request this, you can safely ignore this email.
      </p>
    </div>
    """


def _build_reset_email_text(reset_url: str) -> str:
    return (
        "We received a request to reset your RoomieSplit password.\n\n"
        f"Open this link to choose a new password:\n{reset_url}\n\n"
        f"The link expires in {settings.PASSWORD_RESET_TOKEN_EXPIRE_MINUTES} minutes.\n\n"
        "If you did not request this, you can ignore this email."
    )


def _build_verification_email_html(verify_url: str) -> str:
    safe_url = escape(verify_url, quote=True)
    return f"""
    <div style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto">
      <h2 style="color:#333">Verify your RoomieSplit email</h2>
      <p>Please verify your email address to secure your RoomieSplit account.
         This link expires in {settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS} hours.</p>
      <a href="{safe_url}"
         style="display:inline-block;padding:12px 24px;background:#059669;
                color:#fff;text-decoration:none;border-radius:6px;font-weight:bold">
        Verify Email
      </a>
    </div>
    """


def _build_verification_email_text(verify_url: str) -> str:
    return (
        "Please verify your RoomieSplit email address:\n"
        f"{verify_url}\n\n"
        f"This link expires in {settings.EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS} hours."
    )


def is_email_configured() -> bool:
    """Return True if at least one email provider is configured."""
    return (
        bool(settings.BREVO_API_KEY)
        or bool(settings.RESEND_API_KEY)
        or bool(settings.SMTP_HOST and settings.SMTP_FROM_EMAIL)
    )


def _send_via_resend(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    try:
        import resend
    except ImportError:
        logger.error("resend package not installed")
        return False

    resend.api_key = settings.RESEND_API_KEY

    free_domains = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com"}
    raw = settings.RESEND_FROM_EMAIL or ""
    addr = raw.split("<")[-1].rstrip(">").strip()
    domain = addr.split("@")[-1].lower() if "@" in addr else ""
    if not raw or domain in free_domains:
        from_addr = "RoomieSplit <onboarding@resend.dev>"
    else:
        from_addr = raw

    try:
        params: resend.Emails.SendParams = {
            "from": from_addr,
            "to": [to_email],
            "subject": subject,
            "html": html_body,
            "text": text_body,
        }
        response = resend.Emails.send(params)
        logger.info("Resend email sent: id=%s recipient=%s", response.get("id"), mask_email(to_email))
        return True
    except Exception:
        logger.exception("Resend SDK send failed for %s", mask_email(to_email))
        return False


def _send_via_brevo(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    sender_email = settings.BREVO_FROM_EMAIL or settings.BREVO_SENDER_EMAIL
    if not sender_email:
        logger.error("BREVO_API_KEY is set but BREVO_FROM_EMAIL / BREVO_SENDER_EMAIL is missing")
        return False

    payload = json.dumps({
        "sender": {"name": "RoomieSplit", "email": sender_email},
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": html_body,
        "textContent": text_body,
    }).encode("utf-8")

    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=payload,
        headers={
            "api-key": settings.BREVO_API_KEY,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read())
            logger.info("Brevo email sent: messageId=%s recipient=%s", body.get("messageId"), mask_email(to_email))
            return True
    except urllib.error.HTTPError as exc:
        logger.error("Brevo API error %s for %s", exc.code, mask_email(to_email))
        return False
    except Exception:
        logger.exception("Brevo send failed for %s", mask_email(to_email))
        return False


class _IPv4SMTP(smtplib.SMTP):
    """SMTP subclass resolving IPv4 addresses without mutating global socket state."""

    def _get_socket(self, host: str, port: int, timeout: float):
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            return super()._get_socket(host, port, timeout)
        af, socktype, proto, _, sa = infos[0]
        sock = socket.socket(af, socktype, proto)
        sock.settimeout(timeout)
        sock.connect(sa)
        return sock


def _send_via_smtp(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.SMTP_FROM_EMAIL
    message["To"] = to_email
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")

    try:
        with _IPv4SMTP(
            settings.SMTP_HOST,
            settings.SMTP_PORT,
            timeout=settings.SMTP_TIMEOUT_SECONDS,
        ) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                password = settings.SMTP_PASSWORD
                if settings.SMTP_HOST == "smtp.gmail.com":
                    password = password.replace(" ", "")
                server.login(settings.SMTP_USERNAME, password)
            server.send_message(message)
        logger.info("SMTP email sent to %s", mask_email(to_email))
        return True
    except Exception:
        logger.exception("SMTP send failed for %s", mask_email(to_email))
        return False


def _send_email(to_email: str, subject: str, html_body: str, text_body: str) -> bool:
    if settings.BREVO_API_KEY:
        return _send_via_brevo(to_email, subject, html_body, text_body)
    if settings.RESEND_API_KEY:
        return _send_via_resend(to_email, subject, html_body, text_body)
    if settings.SMTP_HOST and settings.SMTP_FROM_EMAIL:
        return _send_via_smtp(to_email, subject, html_body, text_body)

    logger.warning("No email provider configured; skipping email delivery to %s", mask_email(to_email))
    return False


def send_password_reset_email(to_email: str, reset_url: str) -> bool:
    """Send a password-reset email using the first configured provider."""
    return _send_email(
        to_email=to_email,
        subject="Reset your RoomieSplit password",
        html_body=_build_reset_email_html(reset_url),
        text_body=_build_reset_email_text(reset_url),
    )


def send_verification_email(to_email: str, verify_url: str) -> bool:
    """Send an account email-verification link using the first configured provider."""
    return _send_email(
        to_email=to_email,
        subject="Verify your RoomieSplit email",
        html_body=_build_verification_email_html(verify_url),
        text_body=_build_verification_email_text(verify_url),
    )
