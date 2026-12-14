from datetime import datetime, timezone
from types import SimpleNamespace

from app.services.xero_client import XeroClient


def test_naive_token_expiry_is_read_as_utc():
    naive = datetime(2030, 1, 1, 12, 0)
    client = XeroClient(
        SimpleNamespace(access_token="a", refresh_token="r", token_expires_at=naive)
    )
    expected = naive.replace(tzinfo=timezone.utc).timestamp()
    assert client._api_client.oauth2_token_getter  # registered
    assert client._expires_at.timestamp() == expected
