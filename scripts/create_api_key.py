"""Create an API key in the configured database and print it once.

python scripts/create_api_key.py
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets

from app.database import async_session_factory, close_db, engine
from app.models.api_key import ApiKey


async def main() -> None:
    engine.echo = False
    logging.disable(logging.INFO)
    raw_key = f"ip_{secrets.token_urlsafe(32)}"
    async with async_session_factory() as session:
        session.add(
            ApiKey(key_hash=hashlib.sha256(raw_key.encode()).hexdigest(), client_name="review")
        )
        await session.commit()
    await close_db()
    print(f"\nYour API key (shown only now, keep it private):\n\n{raw_key}\n")


if __name__ == "__main__":
    asyncio.run(main())
