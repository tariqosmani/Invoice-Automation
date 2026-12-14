from email.message import EmailMessage
from unittest.mock import AsyncMock, MagicMock

from sqlalchemy import select

from app.config import settings
from app.database import async_session_factory
from app.models.invoice import Invoice
from app.services import email_monitor
from app.workers import invoice_worker


async def test_email_stays_unread_until_invoice_is_committed_and_dispatched(monkeypatch):
    monkeypatch.setattr(settings, "email_host", "email.invalid")
    monkeypatch.setattr(settings, "email_username", "offline-test")
    message = EmailMessage()
    message.set_content("An invoice is attached.")
    message.add_attachment(b"%PDF-test", maintype="application", subtype="pdf", filename="test.pdf")
    mailbox = MagicMock()
    mailbox.__enter__.return_value = mailbox
    mailbox.select.return_value = "OK", [b"1"]
    seen = []

    def uid(command, *args):
        if command == "SEARCH":
            return "OK", [b"17"]
        if command == "FETCH":
            assert args == (b"17", "(BODY.PEEK[])")
            return "OK", [(b"17 BODY[]", message.as_bytes()), b")"]
        assert (command, args) == ("STORE", (b"17", "+FLAGS.SILENT", r"(\Seen)"))
        seen.append(args[0])
        return "OK", [None]

    mailbox.uid.side_effect = uid
    monkeypatch.setattr(email_monitor.imaplib, "IMAP4_SSL", MagicMock(return_value=mailbox))
    attempts = []

    async def dispatch(invoice_id):
        async with async_session_factory() as session:
            saved = await session.scalar(select(Invoice))
            assert str(saved.id) == invoice_id
        attempts.append(invoice_id)
        if len(attempts) == 1:
            raise RuntimeError("Temporary queue error")

    monkeypatch.setattr(
        invoice_worker, "dispatch_invoice", AsyncMock(side_effect=dispatch), raising=False
    )

    assert await email_monitor.check_email_inbox() == 0
    assert seen == []
    assert await email_monitor.check_email_inbox() == 1
    assert seen == [b"17"]
    assert attempts[0] == attempts[1]
