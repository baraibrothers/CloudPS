from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Lease, LeaseStatus, utcnow
from app.services import seconds_remaining, sweep_expired
from app.tailscale import TailscaleClient
from app.config import get_settings


def _auth(token: str) -> dict:
    return {"X-Device-Token": token}


def test_health(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_register_device_unique_username(client: TestClient, registered_device: dict):
    assert registered_device["device_id"]
    assert registered_device["token"]
    assert registered_device["system_username"].startswith("chiaki-")
    # Second registration creates a different device
    other = client.post("/v1/devices/register", json={"label": "other"}).json()
    assert other["system_username"] != registered_device["system_username"]
    assert other["token"] != registered_device["token"]


def test_grant_and_busy(client: TestClient, registered_device: dict):
    token_a = registered_device["token"]
    device_b = client.post("/v1/devices/register", json={"label": "b"}).json()

    granted = client.post("/v1/sessions/request", headers=_auth(token_a))
    assert granted.status_code == 200
    body = granted.json()
    assert "lease_id" in body
    assert body["ps5"]["host"] == "100.64.0.10"
    assert body["ps5"]["regist_key"] == "registkeytest"
    assert body["tailscale"]["auth_key"].startswith("tskey-auth-mock-")
    assert body["tailscale"]["hostname"] == body["system_username"]

    busy = client.post("/v1/sessions/request", headers=_auth(device_b["token"]))
    assert busy.status_code == 409
    busy_body = busy.json()
    assert busy_body["busy"] is True
    assert busy_body["seconds_remaining"] > 0
    assert busy_body["holder_username"] == registered_device["system_username"]


def test_status_endpoint(client: TestClient, registered_device: dict):
    free = client.get("/v1/sessions/status").json()
    assert free["busy"] is False
    client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    busy = client.get("/v1/sessions/status").json()
    assert busy["busy"] is True
    assert busy["holder_username"] == registered_device["system_username"]


def test_heartbeat_and_extend(client: TestClient, registered_device: dict, db: Session):
    granted = client.post("/v1/sessions/request", headers=_auth(registered_device["token"])).json()
    lease_id = granted["lease_id"]
    ends_before = granted["ends_at"]

    hb = client.post(f"/v1/sessions/{lease_id}/heartbeat", headers=_auth(registered_device["token"]))
    assert hb.status_code == 200
    assert hb.json()["lease_id"] == lease_id

    # Admin login + extend via API
    login = client.post("/v1/admin/login", json={"password": "test-admin"})
    assert login.status_code == 200
    ext = client.post(f"/v1/admin/leases/{lease_id}/extend", json={"extra_minutes": 10})
    assert ext.status_code == 200
    assert ext.json()["seconds_remaining"] >= hb.json()["seconds_remaining"]

    hb2 = client.post(f"/v1/sessions/{lease_id}/heartbeat", headers=_auth(registered_device["token"])).json()
    assert hb2["ends_at"] != ends_before or hb2["seconds_remaining"] > 0


def test_admin_revoke_calls_end(client: TestClient, registered_device: dict):
    granted = client.post("/v1/sessions/request", headers=_auth(registered_device["token"])).json()
    lease_id = granted["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    rev = client.post(f"/v1/admin/leases/{lease_id}/revoke")
    assert rev.status_code == 200
    status = client.get("/v1/sessions/status").json()
    assert status["busy"] is False


def test_end_session(client: TestClient, registered_device: dict):
    granted = client.post("/v1/sessions/request", headers=_auth(registered_device["token"])).json()
    end = client.post(f"/v1/sessions/{granted['lease_id']}/end", headers=_auth(registered_device["token"]))
    assert end.status_code == 200
    assert client.get("/v1/sessions/status").json()["busy"] is False


def test_bad_token_401(client: TestClient):
    resp = client.post("/v1/sessions/request", headers=_auth("not-a-real-token"))
    assert resp.status_code == 401


def test_revoked_device_403(client: TestClient, registered_device: dict):
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    rev = client.post(f"/v1/admin/devices/{registered_device['device_id']}/revoke")
    assert rev.status_code == 200
    resp = client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    assert resp.status_code == 403


def test_console_secrets_not_in_admin_get(client: TestClient):
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    console = client.get("/v1/admin/console").json()
    assert "rp_regist_key" not in console
    assert "rp_key" not in console
    assert console["has_regist_key"] is True
    assert console["has_rp_key"] is True


def test_sweeper_expires_lease(db: Session):
    import asyncio

    settings = get_settings()
    ts = TailscaleClient(settings)
    from app.models import Device
    from app.security import hash_token

    device = Device(token_hash=hash_token("x"), system_username="chiaki-sweep")
    db.add(device)
    db.flush()
    lease = Lease(
        device_id=device.id,
        status=LeaseStatus.active,
        starts_at=utcnow() - timedelta(hours=2),
        ends_at=utcnow() - timedelta(minutes=1),
        assigned_hostname=device.system_username,
        tailscale_auth_key_id="mock-old",
    )
    db.add(lease)
    db.commit()

    n = asyncio.run(sweep_expired(db, ts, settings))
    assert n == 1
    db.refresh(lease)
    assert lease.status == LeaseStatus.expired


def test_seconds_remaining_nonnegative():
    assert seconds_remaining(utcnow() - timedelta(seconds=5)) == 0


def test_admin_tailscale_settings_api(client: TestClient):
    assert client.get("/v1/admin/tailscale").status_code == 401
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200

    before = client.get("/v1/admin/tailscale").json()
    assert before["status"] == "mock"
    assert before["has_api_key"] is False
    assert "api_key" not in before
    assert "tailscale_api_key" not in before

    put = client.put(
        "/v1/admin/tailscale",
        json={
            "tailscale_api_key": "tskey-api-test-secret",
            "tailscale_tailnet": "example.com",
            "tailscale_tag": "tag:chiaki-session",
            "tailscale_mock": False,
            "public_base_url": "https://sessions.example.com",
        },
    )
    assert put.status_code == 200
    body = put.json()
    assert body["has_api_key"] is True
    assert body["tailscale_tailnet"] == "example.com"
    assert body["public_base_url"] == "https://sessions.example.com"
    assert body["status"] == "configured"
    assert body["source"] in ("database", "mixed")
    assert "tskey-api-test-secret" not in str(body)

    # Blank key keeps previous
    keep = client.put(
        "/v1/admin/tailscale",
        json={"tailscale_api_key": "", "tailscale_tailnet": "example.com", "tailscale_mock": False},
    )
    assert keep.status_code == 200
    assert keep.json()["has_api_key"] is True


def test_admin_tailscale_form_html(client: TestClient):
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    page = client.get("/")
    assert page.status_code == 200
    assert b"Tailscale (for Chiaki clients)" in page.content
    saved = client.post(
        "/tailscale",
        data={
            "tailscale_api_key": "tskey-api-from-form",
            "tailscale_tailnet": "form.net",
            "tailscale_tag": "tag:chiaki-session",
            "public_base_url": "http://192.168.1.7:18080",
            "tailscale_mock_mode": "mock",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    ts = client.get("/v1/admin/tailscale").json()
    assert ts["has_api_key"] is True
    assert ts["tailscale_tailnet"] == "form.net"
    assert ts["status"] == "mock"
