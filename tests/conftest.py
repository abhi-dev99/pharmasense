"""
Test harness: a REAL PostgreSQL (no mocks of the SQL layer). Point TEST_DATABASE_URL at an empty database; the suite
rebuilds the schema + seed once per session. Tests that need it are skipped (not failed) if no database is reachable.
"""
import os

import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://pharma:pharma@127.0.0.1/pharma_test")
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret")
os.environ["DATABASE_URL"] = TEST_DB
os.environ["DB_CLUSTER_ARN"] = ""
os.environ["WHATSAPP_PROVIDER"] = "mock"

DEMO_PASSWORD = "demo-pass-123"
RAJIV = "a4174db7-8319-4494-9585-c4777f408ed9"      # Chennai (low malaria)
GODDA = None                                         # resolved in a fixture (uuid5)


def _db_up() -> bool:
    try:
        import psycopg2

        psycopg2.connect(TEST_DB).close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session", autouse=True)
def _database():
    if not _db_up():
        pytest.skip("no PostgreSQL reachable at TEST_DATABASE_URL")
    import psycopg2

    c = psycopg2.connect(TEST_DB)
    c.autocommit = True
    c.cursor().execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    c.close()
    from backend.config import reset_settings_cache
    reset_settings_cache()
    from backend.db import db
    db.configure(None)
    from backend.db.migrate import apply_schema
    from backend.seed.loader import seed_all

    apply_schema()
    seed_all(demo_password=DEMO_PASSWORD)
    yield


@pytest.fixture
def cfg(monkeypatch):
    """Set env vars and drop the settings cache so the change is seen. Restores everything afterwards."""
    from backend.config import reset_settings_cache

    def _set(**kw):
        for k, v in kw.items():
            monkeypatch.setenv(k.upper(), str(v))
        reset_settings_cache()

    yield _set
    monkeypatch.undo()
    reset_settings_cache()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from backend.main import app
    return TestClient(app)


def login(client, email="rajivgandhi@pharmasense.in", password=DEMO_PASSWORD):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}, r.json()["user"]


@pytest.fixture
def rajiv(client):
    return login(client)


@pytest.fixture(autouse=True)
def _clean_mock_outbox():
    from backend.whatsapp import mock_provider
    mock_provider().outbox.clear()
    yield
