from __future__ import annotations

import os
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

os.environ["TAILSCALE_MOCK"] = "true"
os.environ["ADMIN_PASSWORD"] = "test-admin"
os.environ["ADMIN_SESSION_SECRET"] = "test-secret"
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SESSION_DEFAULT_MINUTES"] = "30"
os.environ["TAILSCALE_API_KEY"] = ""
# Avoid hanging session grants on live Chromebox capture during unit tests
os.environ["CAPTURE_URL"] = ""
os.environ["BOOKING_API_KEY"] = "test-booking-key"
os.environ["BOOKING_ORDER_TTL_DAYS"] = "7"
os.environ["BOOKING_API_KEY"] = "test-booking-key"
os.environ["BOOKING_ORDER_TTL_DAYS"] = "7"

from app import database as dbmod
from app.config import get_settings
from app.console_probe import ProbeResult
from app.main import create_app
from app.services import get_or_create_console

get_settings.cache_clear()


@pytest.fixture()
def db_engine():
    get_settings.cache_clear()
    dbmod.reset_engine()
    engine = dbmod.configure_engine("sqlite://", force=True)
    dbmod.Base.metadata.drop_all(bind=engine)
    dbmod.Base.metadata.create_all(bind=engine)
    yield engine
    dbmod.reset_engine()
    get_settings.cache_clear()


@pytest.fixture()
def db(db_engine) -> Generator[Session, None, None]:
    assert dbmod.SessionLocal is not None
    session = dbmod.SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _consoles_probe_online(monkeypatch):
    """Unit tests assume LAN consoles respond so request/approve can proceed."""

    def _online(host: str, capture_url: str = "") -> ProbeResult:
        del capture_url
        if not (host or "").strip():
            return ProbeResult(online=False, method="test", detail="empty")
        return ProbeResult(online=True, method="test", rtt_ms=1.0)

    monkeypatch.setattr("app.services.probe_console_host", _online)
    monkeypatch.setattr("app.console_probe.probe_console_host", _online)


@pytest.fixture()
def client(db_engine) -> Generator[TestClient, None, None]:
    get_settings.cache_clear()
    settings = get_settings()
    dbmod.init_db()

    assert dbmod.SessionLocal is not None
    seed = dbmod.SessionLocal()
    console = get_or_create_console(seed, settings)
    console.host = "100.64.0.10"
    console.nickname = "PS5-TEST"
    console.kind = "ps5"
    console.enabled = True
    console.last_online = True
    console.rp_regist_key = "registkeytest"
    console.rp_key = "morningkeytest=="
    # Managed PS5 Accept requires PIN + Account-ID (stream keys are not reused on grant).
    console.account_id = "FzQGQkZwAQA="
    console.pin = "12345678"
    console.default_lease_minutes = 30
    seed.commit()
    seed.close()

    app = create_app()
    with TestClient(app, raise_server_exceptions=True) as test_client:
        yield test_client
    get_settings.cache_clear()


@pytest.fixture()
def registered_device(client: TestClient) -> dict:
    resp = client.post("/v1/devices/register", json={"label": "test-pc"})
    assert resp.status_code == 200
    return resp.json()
