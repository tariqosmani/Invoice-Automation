"""Pytest fixtures for invoice processor tests."""

from __future__ import annotations

import asyncio
import os
import socket
import tempfile
from contextvars import ContextVar
from pathlib import Path
from typing import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pydantic_settings.sources import DotEnvSettingsSource
from sqlalchemy import NullPool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Set test environment before importing app modules
test_dir = Path(tempfile.mkdtemp(prefix="invoice-processor-tests-"))
database_url = f"sqlite+aiosqlite:///{(test_dir / 'invoices.db').as_posix()}"
os.environ["DATABASE_URL"] = database_url
os.environ["STORAGE_BACKEND"] = "local"
os.environ["STORAGE_PATH"] = str(test_dir / "storage")
os.environ["LLM_PROVIDER"] = "custom"
os.environ["ANTHROPIC_API_KEY"] = "test-key"
os.environ["OPENAI_API_KEY"] = "test-key"
os.environ["CUSTOM_API_KEY"] = "test-key"
os.environ["CUSTOM_API_BASE"] = "https://model.invalid/v1"
os.environ["CONFIDENCE_THRESHOLD"] = "0.5"
os.environ["DEBUG"] = "false"
os.environ["SECRET_KEY"] = "test-secret-key"
os.environ["ADMIN_API_KEY"] = "test-admin-key"
os.environ["AIRTABLE_SYNC_ENABLED"] = "false"
os.environ["XERO_ENABLED"] = "false"
os.environ["N8N_ENABLED"] = "false"
for name in (
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASS",
    "EMAIL_HOST",
    "EMAIL_USERNAME",
    "EMAIL_PASSWORD",
    "APPROVAL_FROM_EMAIL",
    "APPROVAL_RECIPIENT_EMAIL",
    "PAYMENT_REMINDER_EMAIL",
    "ADMIN_EMAIL",
    "AIRTABLE_API_KEY",
    "AIRTABLE_BASE_ID",
    "AIRTABLE_INVOICES_TABLE",
    "AIRTABLE_LINE_ITEMS_TABLE",
    "N8N_WEBHOOK_URL",
    "XERO_CLIENT_ID",
    "XERO_CLIENT_SECRET",
):
    os.environ[name] = ""

# Settings normally read the repository's .env even when environment variables win.
with patch.object(DotEnvSettingsSource, "_read_env_files", return_value={}):
    from app.core.auth import get_api_key
    from app.database import Base, get_session
    from app.database import engine as app_engine
    from app.main import app


async def _bypass_auth() -> None:
    pass


app.dependency_overrides[get_api_key] = _bypass_auth


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Block outbound sockets and DNS while allowing asyncio's internal socket pairs."""
    attempted = False
    creating_socketpair = ContextVar("creating_socketpair", default=False)
    original_socketpair = socket.socketpair
    original_connect = socket.socket.connect

    def block(*args, **kwargs):
        nonlocal attempted
        attempted = True
        pytest.fail("Tests must mock outbound network access")

    def socketpair(*args, **kwargs):
        # Python on Windows implements socketpair with a private loopback connection.
        token = creating_socketpair.set(True)
        try:
            return original_socketpair(*args, **kwargs)
        finally:
            creating_socketpair.reset(token)

    def connect(sock, address):
        if creating_socketpair.get():
            return original_connect(sock, address)
        block()

    monkeypatch.setattr(socket, "socketpair", socketpair)
    monkeypatch.setattr(socket.socket, "connect", connect)
    for method in ("connect_ex", "sendto", "sendmsg"):
        if hasattr(socket.socket, method):
            monkeypatch.setattr(socket.socket, method, block)
    for resolver in (
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    ):
        monkeypatch.setattr(socket, resolver, block)

    yield

    if attempted:
        pytest.fail("Test attempted outbound network access")


@pytest.fixture(scope="session")
def event_loop():
    """Create event loop for the test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(autouse=True)
async def setup_db(no_network):
    """Create tables before each test, drop after."""
    engine = create_async_engine(
        database_url,
        poolclass=NullPool,
        echo=False,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    yield

    await app_engine.dispose()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

    await engine.dispose()


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide a test database session."""
    engine = create_async_engine(
        database_url,
        poolclass=NullPool,
        echo=False,
    )
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        # Override the dependency
        async def _override_session():
            yield session

        app.dependency_overrides[get_session] = _override_session
        yield session

    app.dependency_overrides.pop(get_session, None)
    await engine.dispose()


@pytest_asyncio.fixture
async def client(db_session) -> AsyncGenerator[AsyncClient, None]:
    """Provide an async test client for the FastAPI app.

    Mocks the Celery task to avoid needing Redis during tests.
    """
    with patch("app.routers.invoices.process_invoice_task.delay") as mock_task:
        mock_task.return_value = None
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            yield ac


@pytest.fixture
def sample_pdf_bytes() -> bytes:
    """Return minimal valid PDF bytes for testing."""
    return b"""%PDF-1.4
1 0 obj
<< /Type /Catalog /Pages 2 0 R >>
endobj
2 0 obj
<< /Type /Pages /Kids [3 0 R] /Count 1 >>
endobj
3 0 obj
<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>
endobj
xref
0 4
0000000000 65535 f
0000000009 00000 n
0000000058 00000 n
0000000115 00000 n
trailer
<< /Size 4 /Root 1 0 R >>
startxref
190
%%EOF"""


@pytest.fixture
def sample_jpg_bytes() -> bytes:
    """Return minimal JPEG bytes for testing."""
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xc4\x00\xb5\x10\x00\x02\x01\x03\x03\x02\x04\x03\x05\x05\x04\x04\x00\x00\x00\x00\x00\x00\x01\x02\x03\x00\x04\x11\x05\x12!1A\x06\x13Qa\x07\"q\x142\x81\x91\xa1\x08#B\xb1\xc1\x15R\xd1\xf0$3br\x82\t\n\x16\x17\x18\x19\x1a%&'()*456789:CDEFGHIJSTUVWXYZcdefghijstuvwxyz\x83\x84\x85\x86\x87\x88\x89\x8a\x92\x93\x94\x95\x96\x97\x98\x99\x9a\xa2\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xc2\xc3\xc4\xc5\xc6\xc7\xc8\xc9\xca\xd2\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe1\xe2\xe3\xe4\xe5\xe6\xe7\xe8\xe9\xea\xf1\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa\xff\xc4\x00\x1f\x01\x01\x01\x01\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xc4\x00\xb5\x11\x00\x02\x01\x02\x04\x04\x03\x04\x07\x05\x04\x04\x00\x01\x02\x77\x00\x01\x02\x03\x11\x04\x05!1\x06\x12AQ\x07aq\x13\"2\x81\x08\x14B\x91\xa1\xb1\xc1\t#3R\x15\x16\x17\x18\x19\x1a%&'()*456789:CDEFGHIJSTUVWXYZcdefghijstuvwxyz\x82\x83\x84\x85\x86\x87\x88\x89\x8a\x92\x93\x94\x95\x96\x97\x98\x99\x9a\xa2\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xc2\xc3\xc4\xc5\xc6\xc7\xc8\xc9\xca\xd2\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe2\xe3\xe4\xe5\xe6\xe7\xe8\xe9\xea\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa\xff\xd9"
