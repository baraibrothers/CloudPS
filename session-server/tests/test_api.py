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


def _request_and_approve(client: TestClient, token: str, minutes: int = 30) -> dict:
    """Client requests → pending 202 → admin approves → client receives grant 200."""
    pending = client.post("/v1/sessions/request", headers=_auth(token))
    assert pending.status_code == 202, pending.text
    lease_id = pending.json()["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(f"/v1/admin/leases/{lease_id}/approve", json={"minutes": minutes})
    assert appr.status_code == 200, appr.text
    assert appr.json()["status"] == "active"
    granted = client.post("/v1/sessions/request", headers=_auth(token))
    assert granted.status_code == 200, granted.text
    return granted.json()


def test_health(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_register_device_unique_username(client: TestClient, registered_device: dict):
    assert registered_device["device_id"]
    assert registered_device["token"]
    assert registered_device["system_username"].startswith("cloudps-")
    # Second registration creates a different device
    other = client.post("/v1/devices/register", json={"label": "other"}).json()
    assert other["system_username"] != registered_device["system_username"]
    assert other["token"] != registered_device["token"]


def test_request_fails_when_console_offline(client: TestClient, registered_device: dict, monkeypatch):
    from app.console_probe import ProbeResult

    monkeypatch.setattr(
        "app.services.probe_console_host",
        lambda host, capture_url="": ProbeResult(online=False, method="test", detail="down"),
    )
    resp = client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    assert resp.status_code == 503
    assert "online" in resp.json()["detail"].lower() or "console" in resp.json()["detail"].lower()


def test_admin_consoles_status(client: TestClient):
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    rows = client.get("/v1/admin/consoles?refresh=true").json()
    assert isinstance(rows, list) and len(rows) >= 1
    assert rows[0]["host"]
    assert "available" in rows[0]
    assert rows[0]["kind"] == "ps5"


def test_register_same_machine_id_keeps_username(client: TestClient):
    first = client.post(
        "/v1/devices/register",
        json={"label": "DESKTOP-A", "machine_id": "abc123macfingerprint"},
    ).json()
    second = client.post(
        "/v1/devices/register",
        json={"label": "DESKTOP-A", "machine_id": "abc123macfingerprint"},
    ).json()
    assert first["system_username"] == second["system_username"]
    assert first["device_id"] == second["device_id"]
    assert first["token"] != second["token"]  # token rotates; identity stays

    other_pc = client.post(
        "/v1/devices/register",
        json={"label": "DESKTOP-B", "machine_id": "differentfingerprint"},
    ).json()
    assert other_pc["system_username"] != first["system_username"]


def test_register_same_label_rebinds_when_fingerprint_shifts(client: TestClient):
    first = client.post(
        "/v1/devices/register",
        json={"label": "GAMING-PC", "machine_id": "fingerprint-v1"},
    ).json()
    # Same hostname, new MAC hash (adapter set changed) → keep username/device
    second = client.post(
        "/v1/devices/register",
        json={"label": "GAMING-PC", "machine_id": "fingerprint-v2-shifted"},
    ).json()
    assert first["system_username"] == second["system_username"]
    assert first["device_id"] == second["device_id"]


def test_pending_approve_and_busy(client: TestClient, registered_device: dict):
    token_a = registered_device["token"]
    device_b = client.post("/v1/devices/register", json={"label": "b"}).json()

    pending = client.post("/v1/sessions/request", headers=_auth(token_a))
    assert pending.status_code == 202
    body = pending.json()
    assert body["status"] == "pending"
    assert body["lease_id"]
    assert body.get("console_nickname") == "PS5-TEST"
    lease_id = body["lease_id"]

    # Same device still pending
    again = client.post("/v1/sessions/request", headers=_auth(token_a))
    assert again.status_code == 202
    assert again.json()["lease_id"] == lease_id

    # Other device blocked while pending
    busy = client.post("/v1/sessions/request", headers=_auth(device_b["token"]))
    assert busy.status_code == 409
    assert busy.json()["holder_username"] == registered_device["system_username"]

    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(f"/v1/admin/leases/{lease_id}/approve", json={"minutes": 45})
    assert appr.status_code == 200
    assert appr.json()["status"] == "active"
    assert appr.json()["seconds_remaining"] > 40 * 60

    granted = client.post("/v1/sessions/request", headers=_auth(token_a))
    assert granted.status_code == 200
    g = granted.json()
    assert g["ps5"]["host"] == "100.64.0.10"
    # PS5 grants never reuse stored stream keys — client ephemeral-regists each lease.
    assert g["ps5"]["regist_key"] == ""
    assert g["ps5"]["morning"] == ""
    assert g["tailscale"]["auth_key"].startswith("tskey-auth-mock-")
    assert g["tailscale"]["hostname"] == g["system_username"]

    busy2 = client.post("/v1/sessions/request", headers=_auth(device_b["token"]))
    assert busy2.status_code == 409
    assert busy2.json()["seconds_remaining"] > 0


def test_admin_deny_pending(client: TestClient, registered_device: dict):
    pending = client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    assert pending.status_code == 202
    lease_id = pending.json()["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    deny = client.post(f"/v1/admin/leases/{lease_id}/deny")
    assert deny.status_code == 200
    assert client.get("/v1/sessions/status").json()["busy"] is False
    # Can request again after deny
    again = client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    assert again.status_code == 202


def test_status_endpoint(client: TestClient, registered_device: dict):
    free = client.get("/v1/sessions/status").json()
    assert free["busy"] is False
    client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    busy = client.get("/v1/sessions/status").json()
    assert busy["busy"] is True
    assert busy["holder_username"] == registered_device["system_username"]


def test_heartbeat_and_extend(client: TestClient, registered_device: dict, db: Session):
    granted = _request_and_approve(client, registered_device["token"])
    lease_id = granted["lease_id"]
    ends_before = granted["ends_at"]

    hb = client.post(f"/v1/sessions/{lease_id}/heartbeat", headers=_auth(registered_device["token"]))
    assert hb.status_code == 200
    assert hb.json()["lease_id"] == lease_id

    # Already logged in via approve helper; extend via API
    ext = client.post(f"/v1/admin/leases/{lease_id}/extend", json={"extra_minutes": 10})
    assert ext.status_code == 200
    assert ext.json()["seconds_remaining"] >= hb.json()["seconds_remaining"]

    hb2 = client.post(f"/v1/sessions/{lease_id}/heartbeat", headers=_auth(registered_device["token"])).json()
    assert hb2["ends_at"] != ends_before or hb2["seconds_remaining"] > 0


def test_admin_revoke_calls_end(client: TestClient, registered_device: dict):
    granted = _request_and_approve(client, registered_device["token"])
    lease_id = granted["lease_id"]
    rev = client.post(f"/v1/admin/leases/{lease_id}/revoke")
    assert rev.status_code == 200
    status = client.get("/v1/sessions/status").json()
    assert status["busy"] is False


def test_end_session(client: TestClient, registered_device: dict):
    granted = _request_and_approve(client, registered_device["token"])
    end = client.post(f"/v1/sessions/{granted['lease_id']}/end", headers=_auth(registered_device["token"]))
    assert end.status_code == 200
    assert client.get("/v1/sessions/status").json()["busy"] is False


def test_pause_banks_time_and_rerequest_needs_admin(client: TestClient, registered_device: dict, db: Session):
    """Disconnect banks time; reconnect re-queues pending for admin Accept with banked rem."""
    token = registered_device["token"]
    granted = _request_and_approve(client, token, minutes=30)
    lease_id = granted["lease_id"]
    before = client.post(f"/v1/sessions/{lease_id}/heartbeat", headers=_auth(token)).json()
    rem_before = before["seconds_remaining"]
    assert rem_before > 0

    pause = client.post(f"/v1/sessions/{lease_id}/pause", headers=_auth(token))
    assert pause.status_code == 200, pause.text
    body = pause.json()
    assert body["status"] == "paused"
    assert body["remaining_seconds"] > 0
    assert body["remaining_seconds"] <= rem_before
    # Console stays reserved for this customer during the rejoin window (pause_rejoin_grace_sec).
    held = client.get("/v1/sessions/status").json()
    assert held["busy"] is True
    assert 0 < held["seconds_remaining"] <= 120

    lease = db.get(Lease, lease_id)
    assert lease is not None
    assert lease.status == LeaseStatus.paused
    banked = int(lease.remaining_seconds or 0)
    assert banked > 0

    # Admin can set absolute remaining on paused lease
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    set_rem = client.post(f"/v1/admin/leases/{lease_id}/set-remaining", json={"minutes": 12})
    assert set_rem.status_code == 200, set_rem.text
    assert set_rem.json()["status"] == "paused"
    assert 11 * 60 <= set_rem.json()["seconds_remaining"] <= 12 * 60

    # Reconnect does NOT auto-grant — waits for admin Accept again
    rereq = client.post("/v1/sessions/request", headers=_auth(token))
    assert rereq.status_code == 202, rereq.text
    pending = rereq.json()
    assert pending["lease_id"] == lease_id
    assert pending["resume"] is True
    assert 11 * 60 <= pending["seconds_remaining"] <= 12 * 60
    db.refresh(lease)
    assert lease.status == LeaseStatus.pending
    assert int(lease.remaining_seconds or 0) >= 11 * 60

    # CloudPS closed while waiting → abandon clears Needs attention; banked time kept
    abandon = client.post(f"/v1/sessions/{lease_id}/abandon", headers=_auth(token))
    assert abandon.status_code == 200, abandon.text
    assert abandon.json()["status"] == "paused"
    assert 11 * 60 <= abandon.json()["remaining_seconds"] <= 12 * 60
    db.refresh(lease)
    assert lease.status == LeaseStatus.paused
    assert int(lease.remaining_seconds or 0) >= 11 * 60
    page = client.get("/")
    assert b"Accept &amp; resume banked time" not in page.content

    # Re-open CloudPS → pending again
    rereq2 = client.post("/v1/sessions/request", headers=_auth(token))
    assert rereq2.status_code == 202, rereq2.text
    assert rereq2.json()["resume"] is True

    # Accept resumes banked time (form minutes ignored when banked)
    appr = client.post(f"/v1/admin/leases/{lease_id}/approve", json={"minutes": 99})
    assert appr.status_code == 200, appr.text
    assert appr.json()["status"] == "active"
    assert 11 * 60 <= appr.json()["seconds_remaining"] <= 12 * 60

    granted2 = client.post("/v1/sessions/request", headers=_auth(token))
    assert granted2.status_code == 200, granted2.text
    assert granted2.json()["lease_id"] == lease_id
    assert granted2.json()["ps5"]["regist_key"] == ""
    db.refresh(lease)
    assert lease.status == LeaseStatus.active
    assert seconds_remaining(lease.ends_at) <= 12 * 60
    assert seconds_remaining(lease.ends_at) >= 11 * 60


def test_sweeper_abandons_stale_pending_resume(client: TestClient, registered_device: dict, db: Session):
    """If CloudPS dies without abandon, sweeper clears Needs attention and keeps banked time."""
    import asyncio
    from datetime import timedelta

    from app.config import get_settings
    from app.services import sweep_expired, utcnow
    from app.tailscale import TailscaleClient

    token = registered_device["token"]
    granted = _request_and_approve(client, token, minutes=20)
    lease_id = granted["lease_id"]
    assert client.post(f"/v1/sessions/{lease_id}/pause", headers=_auth(token)).status_code == 200
    assert client.post("/v1/sessions/request", headers=_auth(token)).status_code == 202

    lease = db.get(Lease, lease_id)
    assert lease.status == LeaseStatus.pending
    banked = int(lease.remaining_seconds or 0)
    assert banked > 0
    lease.last_heartbeat_at = utcnow() - timedelta(seconds=get_settings().pending_abandon_grace_sec + 5)
    db.commit()

    n = asyncio.run(sweep_expired(db, TailscaleClient(get_settings()), get_settings()))
    assert n >= 1
    db.refresh(lease)
    assert lease.status == LeaseStatus.paused
    assert int(lease.remaining_seconds or 0) == banked


def test_admin_set_remaining_active(client: TestClient, registered_device: dict):
    granted = _request_and_approve(client, registered_device["token"], minutes=30)
    lease_id = granted["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    set_rem = client.post(f"/v1/admin/leases/{lease_id}/set-remaining", json={"minutes": 7})
    assert set_rem.status_code == 200
    assert 6 * 60 <= set_rem.json()["seconds_remaining"] <= 7 * 60
    page = client.get("/")
    assert b"Set remaining" in page.content or b"set-remaining" in page.content
    assert b"Paused leases" in page.content


def test_grant_ignores_stored_stream_keys_and_end_clears_them(
    client: TestClient, registered_device: dict, db: Session
):
    """Stale regist/morning must not be handed out; ending the lease clears them."""
    from app.config import get_settings
    from app.services import get_or_create_console

    console = get_or_create_console(db, get_settings())
    console.rp_regist_key = "stale-regist"
    console.rp_key = "stale-morning=="
    console.account_id = "FzQGQkZwAQA="
    console.pin = "87654321"
    console.host = "100.64.0.10"
    db.commit()

    token = registered_device["token"]
    granted = _request_and_approve(client, token)
    assert granted["ps5"]["regist_key"] == ""
    assert granted["ps5"]["morning"] == ""
    assert granted["ps5"]["pin"] == "87654321"

    up = client.post(
        f"/v1/sessions/{granted['lease_id']}/regist-keys",
        headers=_auth(token),
        json={"regist_key": "fresh-regist", "morning": "fresh-morning=="},
    )
    assert up.status_code == 200
    db.refresh(console)
    assert console.rp_regist_key == "fresh-regist"
    assert console.rp_key == "fresh-morning=="

    end = client.post(f"/v1/sessions/{granted['lease_id']}/end", headers=_auth(token))
    assert end.status_code == 200
    db.refresh(console)
    assert console.rp_regist_key == ""
    assert console.rp_key == ""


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

    device = Device(token_hash=hash_token("x"), system_username="cloudps-sweep")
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
    assert before["has_auth_key"] is False
    assert before["has_api_key"] is False
    assert "api_key" not in before
    assert "tailscale_api_key" not in before
    assert "tailscale_auth_key" not in before

    # Auth-key mode: tskey-auth alone is enough (no API token / tailnet required)
    put = client.put(
        "/v1/admin/tailscale",
        json={
            "tailscale_auth_key": "tskey-auth-test-reusable",
            "tailscale_mock": False,
            "public_base_url": "https://sessions.example.com",
        },
    )
    assert put.status_code == 200
    body = put.json()
    assert body["has_auth_key"] is True
    assert body["mode"] == "auth_key"
    assert body["status"] == "configured"
    assert body["public_base_url"] == "https://sessions.example.com"
    assert "tskey-auth-test-reusable" not in str(body)

    # Blank auth key keeps previous
    keep = client.put(
        "/v1/admin/tailscale",
        json={"tailscale_auth_key": "", "tailscale_mock": False},
    )
    assert keep.status_code == 200
    assert keep.json()["has_auth_key"] is True
    assert keep.json()["status"] == "configured"

    # Mis-paste: auth key into API field still stores as auth key
    mis = client.put(
        "/v1/admin/tailscale",
        json={"tailscale_api_key": "tskey-auth-from-api-field", "tailscale_mock": False},
    )
    assert mis.status_code == 200
    assert mis.json()["has_auth_key"] is True
    assert mis.json()["mode"] == "auth_key"


def test_admin_tailscale_form_html(client: TestClient):
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    page = client.get("/")
    assert page.status_code == 200
    assert b"Tailscale (for CloudPS clients)" in page.content
    assert b"Pending requests" in page.content
    assert b"tskey-auth" in page.content
    saved = client.post(
        "/tailscale",
        data={
            "tailscale_auth_key": "tskey-auth-from-form",
            "tailscale_tailnet": "form.net",
            "tailscale_tag": "tag:cloudps-session",
            "public_base_url": "http://192.168.1.7:18080",
            "tailscale_mock_mode": "real",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303
    ts = client.get("/v1/admin/tailscale").json()
    assert ts["has_auth_key"] is True
    assert ts["mode"] == "auth_key"
    assert ts["tailscale_tailnet"] == "form.net"
    assert ts["status"] == "configured"


def test_dashboard_shows_pending(client: TestClient, registered_device: dict):
    pending = client.post("/v1/sessions/request", headers=_auth(registered_device["token"]))
    assert pending.status_code == 202
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    page = client.get("/")
    assert page.status_code == 200
    assert b"WAITING" in page.content
    assert registered_device["system_username"].encode() in page.content
    assert b"Accept" in page.content


def test_approve_with_account_pin_without_regist(client: TestClient, registered_device: dict, db: Session):
    """Capture-style grant: host + PSN Account-ID + PIN is enough; client may ephemeral-regist."""
    from app.services import get_or_create_console
    from app.config import get_settings

    console = get_or_create_console(db, get_settings())
    console.rp_regist_key = ""
    console.rp_key = ""
    console.account_id = "FzQGQkZwAQA="
    console.pin = "12345678"
    console.host = "100.64.0.10"
    db.commit()

    token = registered_device["token"]
    pending = client.post("/v1/sessions/request", headers=_auth(token))
    assert pending.status_code == 202
    lease_id = pending.json()["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(f"/v1/admin/leases/{lease_id}/approve", json={"minutes": 20})
    assert appr.status_code == 200, appr.text
    granted = client.post("/v1/sessions/request", headers=_auth(token))
    assert granted.status_code == 200, granted.text
    body = granted.json()
    assert body["ps5"]["account_id"] == "FzQGQkZwAQA="
    assert body["ps5"]["pin"] == "12345678"
    assert body["ps5"]["regist_key"] == ""
    assert body["tailscale"]["auth_key"].startswith("tskey-auth-mock-")

    # Client uploads ephemeral regist result
    up = client.post(
        f"/v1/sessions/{body['lease_id']}/regist-keys",
        headers=_auth(token),
        json={"regist_key": "registfromclient", "morning": "bW9ybmluZ2Zyb21jbGk="},
    )
    assert up.status_code == 200
    assert up.json()["stored"] is True
    db.refresh(console)
    assert console.rp_regist_key == "registfromclient"
