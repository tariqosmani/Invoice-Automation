import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from scripts.seed_demo import demo_app


def test_demo_seed_ignores_inherited_database_and_credentials():
    root = Path(__file__).resolve().parents[1]
    marker = "isolation-test-secret"
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "seed_demo.py"), "--seed-only"],
        cwd=root,
        env={
            **os.environ,
            "DATABASE_URL": "not-a-database",
            "STORAGE_BACKEND": "s3",
            "ADMIN_API_KEY": marker,
            "CUSTOM_API_KEY": marker,
            "XERO_ENABLED": "true",
            "AIRTABLE_SYNC_ENABLED": "true",
        },
        capture_output=True,
        text=True,
        timeout=45,
        check=True,
    )
    assert marker not in result.stdout + result.stderr
    folder = Path(result.stdout.splitlines()[0].removeprefix("Synthetic demo data: "))
    with closing(sqlite3.connect((folder / "demo.db").as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT status, count(*) FROM invoices GROUP BY status").fetchall() == [
            ("done", 2),
            ("needs_review", 3),
        ]
        assert db.execute(
            "SELECT vendor_name, count(*) FROM extracted_data GROUP BY vendor_name ORDER BY vendor_name"
        ).fetchall() == [
            ("Demo Fixture Works", 1),
            ("Demo Paper Supply", 3),
            ("Demo Studio Goods", 1),
        ]
        for table in ("ai_usage", "api_keys", "xero_credentials", "webhook_deliveries"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    assert len(list((folder / "documents" / "invoices").glob("*.pdf"))) == 5


async def test_demo_ui_serves_the_review_without_write_routes():
    transport = ASGITransport(app=demo_app())
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        page = await client.get("/review")
        assert page.status_code == 200
        assert "<body data-demo>" in page.text
        assert (await client.get("/api/v1/invoices")).status_code == 200
        assert (await client.post("/api/v1/invoices/upload")).status_code == 405
        assert (await client.get("/api/v1/integrations/xero/status")).status_code == 404
        assert (await client.get("/review", headers={"Host": "example.invalid"})).status_code == 400
