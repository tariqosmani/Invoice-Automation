from unittest.mock import patch

from app.core.llm_client import llm_client


def test_extraction_leaves_room_for_long_invoices():
    # A 34-line reply did not fit in 4096 tokens: every line repeats about a dozen field names.
    with patch.object(llm_client, "_complete", return_value={}) as call:
        llm_client.extract([b"\xff\xd8\xff"], schema={})
    assert call.call_args.args[2] >= 16000
