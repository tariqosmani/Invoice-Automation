"""Xero OAuth2 credentials per organization."""

from __future__ import annotations

import uuid
from base64 import urlsafe_b64encode
from datetime import datetime
from typing import Optional

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import DateTime, ForeignKey, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.config import settings
from app.database import Base


class XeroToken(TypeDecorator[str]):
    """Encrypt new token writes while reading legacy plaintext rows."""

    impl = Text
    cache_ok = True
    prefix = "fernet:v1:"

    @staticmethod
    def _cipher() -> Fernet:
        if not settings.secret_key:
            raise ValueError("SECRET_KEY is required to encrypt or decrypt Xero tokens")
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"invoice-processor/xero-tokens/v1",
        ).derive(settings.secret_key.encode("utf-8"))
        return Fernet(urlsafe_b64encode(key))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return self.prefix + self._cipher().encrypt(value.encode("utf-8")).decode("ascii")

    def process_result_value(self, value, dialect):
        if value is None or not value.startswith(self.prefix):
            return value
        return (
            self._cipher().decrypt(value.removeprefix(self.prefix).encode("ascii")).decode("utf-8")
        )


class XeroCredential(Base):
    __tablename__ = "xero_credentials"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id"), nullable=False, unique=True, index=True
    )
    access_token: Mapped[str] = mapped_column(XeroToken(), nullable=False)
    refresh_token: Mapped[str] = mapped_column(XeroToken(), nullable=False)
    token_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tenant_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    tenant_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"<XeroCredential org={self.organization_id}>"
