"""Unit tests for email formatting escaping and socket thread safety."""

import socket

from app.core.config import settings
from app.services import email as email_service


def test_reset_email_html_escapes_url():
    html = email_service._build_reset_email_html('https://example.com/?token="><script>')
    assert "<script>" not in html
    assert "&quot;&gt;&lt;script&gt;" in html


def test_smtp_does_not_mutate_global_socket_getaddrinfo(monkeypatch):
    orig_getaddrinfo = socket.getaddrinfo

    class DummySMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, *args):
            pass

        def send_message(self, *args):
            pass

    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.com")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@example.com")
    monkeypatch.setattr(email_service, "_IPv4SMTP", DummySMTP)

    ok = email_service._send_via_smtp("user@example.com", "Subj", "<p>Hi</p>", "Hi")
    assert ok is True
    assert socket.getaddrinfo is orig_getaddrinfo
