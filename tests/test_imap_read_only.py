"""Listing or reading mail must not mark it as read (no network).

A real IMAP server sets the Seen flag when a client fetches RFC822 or BODY[...]. It does not for
BODY.PEEK[...] and RFC822.HEADER. FakeMailbox follows that rule, so these tests check the effect
on the mailbox and not the exact fetch command.
"""

import re

import pytest

from email_mcp.services import email_services
from email_mcp.services.email_services import EmailServiceConfig, EmailServiceFactory

RAW = (
    b"From: News <news@example.com>\r\nSubject: Weekly\r\nDate: Mon, 14 Dec 2026 19:33:02 +0000\r\n"
    b"Content-Type: text/plain\r\n\r\nHello body\r\n"
)


class FakeMailbox:
    seen: set[bytes] = set()

    def __init__(self, *_args, **_kwargs):
        pass

    def login(self, *_args):
        return "OK", []

    def select(self, *_args, **_kwargs):
        return "OK", [b"2"]

    def search(self, *_args):
        return "OK", [b"1 2"]

    def fetch(self, message_id, parts):
        if re.search(r"\bRFC822(?!\.(HEADER|SIZE))|\bBODY\[", parts):
            self.seen.add(message_id)
        raw = RAW.split(b"\r\n\r\n")[0] + b"\r\n\r\n" if "HEADER" in parts else RAW
        return "OK", [(b"1 (...)", raw), b")"]

    def close(self):
        pass

    def logout(self):
        pass


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(FakeMailbox, "seen", set())
    monkeypatch.setattr(email_services.imaplib, "IMAP4_SSL", FakeMailbox)
    config = {
        "smtp_server": "smtp.example.com",
        "smtp_port": 587,
        "smtp_user": "me@example.com",
        "smtp_password": "test-only",
        "imap_server": "imap.example.com",
        "imap_port": 993,
        "imap_user": "me@example.com",
        "imap_password": "test-only",
    }
    return EmailServiceFactory.create_service(EmailServiceConfig(name="default", type="smtp", config=config))


async def test_listing_leaves_mail_unread(service):
    result = await service.check_inbox(limit=5, unread_only=True, from_contains="news@example.com")
    assert [(e["subject"], e["from"]) for e in result["emails"]] == [("Weekly", "News <news@example.com>")] * 2
    assert not FakeMailbox.seen


async def test_reading_a_message_leaves_it_unread(service):
    result = await service.fetch_message("INBOX", "1")
    assert result["subject"] == "Weekly"
    assert "Hello body" in result["text_body"]
    assert not FakeMailbox.seen


async def test_forwarding_leaves_the_original_unread(service, monkeypatch):
    class FakeSMTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def starttls(self):
            pass

        def login(self, *_args):
            pass

        def sendmail(self, *_args):
            pass

    monkeypatch.setattr(email_services.smtplib, "SMTP", FakeSMTP)
    result = await service.forward_message("1", "you@example.com")
    assert result["success"], result
    assert not FakeMailbox.seen
