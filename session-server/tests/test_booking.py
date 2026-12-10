from __future__ import annotations

from fastapi.testclient import TestClient


def _booking_headers(key: str = "test-booking-key") -> dict:
    return {"X-Booking-Key": key}


def test_booking_unauthorized_without_key(client: TestClient):
    resp = client.get("/v1/booking/availability")
    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == "BOOKING_UNAUTHORIZED"
    assert "detail" in body


def test_booking_unauthorized_wrong_key(client: TestClient):
    resp = client.get("/v1/booking/availability", headers=_booking_headers("wrong"))
    assert resp.status_code == 401
    assert resp.json()["code"] == "BOOKING_UNAUTHORIZED"


def test_booking_availability_ok(client: TestClient):
    resp = client.get("/v1/booking/availability", headers=_booking_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["consoles"]) == 2
    kinds = {c["kind"] for c in data["consoles"]}
    assert kinds == {"ps5", "ps4_pro"}
    ps5 = next(c for c in data["consoles"] if c["kind"] == "ps5")
    assert ps5["console_kind"] == "ps5"
    assert "free_now" in ps5
    assert "available_in_seconds" in ps5
    assert set(ps5["available_in"].keys()) == {"hours", "minutes", "seconds"}


def test_create_order_idempotent_and_echo(client: TestClient):
    payload = {
        "external_order_id": "gv-order-1001",
        "console_kind": "ps5",
        "duration_minutes": 90,
        "customer_label": "Alice",
        "amount": "199",
        "currency": "INR",
    }
    r1 = client.post("/v1/booking/orders", headers=_booking_headers(), json=payload)
    assert r1.status_code == 200, r1.text
    o1 = r1.json()
    assert o1["external_order_id"] == "gv-order-1001"
    assert o1["duration_minutes"] == 90
    assert o1["console_kind"] == "ps5"
    assert o1["status"] == "open"
    assert o1["redeem_code"]
    assert o1["queue_position"] == 1
    assert "queue_eta_seconds" in o1

    r2 = client.post("/v1/booking/orders", headers=_booking_headers(), json=payload)
    assert r2.status_code == 200, r2.text
    o2 = r2.json()
    assert o2["order_id"] == o1["order_id"]
    assert o2["redeem_code"] == o1["redeem_code"]


def test_reject_catalog_console_kinds(client: TestClient):
    resp = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-bad-kind",
            "console_kind": "ps4",
            "duration_minutes": 60,
        },
    )
    assert resp.status_code == 422  # pydantic Literal


def test_cancel_only_while_open(client: TestClient, registered_device: dict):
    created = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-cancel-1",
            "console_kind": "ps5",
            "duration_minutes": 60,
        },
    ).json()
    order_id = created["order_id"]

    cancel = client.post(f"/v1/booking/orders/{order_id}/cancel", headers=_booking_headers())
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "cancelled"

    again = client.post(f"/v1/booking/orders/{order_id}/cancel", headers=_booking_headers())
    assert again.status_code == 409
    assert again.json()["code"] == "BOOKING_NOT_CANCELLABLE"


def test_get_by_external_order_id(client: TestClient):
    client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-lookup-9",
            "console_kind": "ps5",
            "duration_minutes": 45,
        },
    )
    resp = client.get("/v1/booking/orders/gv-lookup-9", headers=_booking_headers())
    assert resp.status_code == 200
    assert resp.json()["external_order_id"] == "gv-lookup-9"
    assert resp.json()["duration_minutes"] == 45


def test_approve_consumes_prepaid_order(client: TestClient, registered_device: dict):
    order = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-consume-1",
            "console_kind": "ps5",
            "duration_minutes": 42,
            "customer_label": "Bob",
        },
    ).json()

    pending = client.post(
        "/v1/sessions/request",
        headers={"X-Device-Token": registered_device["token"]},
    )
    assert pending.status_code == 202, pending.text
    lease_id = pending.json()["lease_id"]

    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(
        f"/v1/admin/leases/{lease_id}/approve",
        json={"minutes": 15, "prepaid_order_id": order["order_id"]},
    )
    assert appr.status_code == 200, appr.text
    assert appr.json()["status"] == "active"
    # Minutes come from prepaid order, not the form minutes
    rem = appr.json()["seconds_remaining"]
    assert 41 * 60 <= rem <= 42 * 60

    got = client.get(f"/v1/booking/orders/{order['order_id']}", headers=_booking_headers())
    assert got.status_code == 200
    assert got.json()["status"] == "consumed"
    assert got.json()["lease_id"] == lease_id


def test_banked_resume_does_not_consume_order(client: TestClient, registered_device: dict, db):
    from app.models import Lease, LeaseStatus, utcnow
    from datetime import timedelta

    order = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-banked-1",
            "console_kind": "ps5",
            "duration_minutes": 60,
        },
    ).json()

    pending = client.post(
        "/v1/sessions/request",
        headers={"X-Device-Token": registered_device["token"]},
    )
    assert pending.status_code == 202
    lease_id = pending.json()["lease_id"]

    # Simulate banked remaining on the pending lease (resume path)
    lease = db.get(Lease, lease_id)
    assert lease is not None
    lease.remaining_seconds = 25 * 60
    lease.ends_at = utcnow() + timedelta(hours=1)
    db.commit()

    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(
        f"/v1/admin/leases/{lease_id}/approve",
        json={"minutes": 60, "prepaid_order_id": order["order_id"]},
    )
    assert appr.status_code == 200, appr.text
    rem = appr.json()["seconds_remaining"]
    assert 24 * 60 <= rem <= 25 * 60

    got = client.get(f"/v1/booking/orders/{order['order_id']}", headers=_booking_headers())
    assert got.json()["status"] == "open"


def test_require_free_now_conflict(client: TestClient, registered_device: dict):
    # Occupy console with a pending request
    pending = client.post(
        "/v1/sessions/request",
        headers={"X-Device-Token": registered_device["token"]},
    )
    assert pending.status_code == 202

    resp = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={
            "external_order_id": "gv-instant-1",
            "console_kind": "ps5",
            "duration_minutes": 30,
            "require_free_now": True,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "BOOKING_NOT_FREE"


def test_bearer_auth_works(client: TestClient):
    resp = client.get(
        "/v1/booking/availability",
        headers={"Authorization": "Bearer test-booking-key"},
    )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Customer-facing session phase + time left (GameVault order page / Orders tab)
# ---------------------------------------------------------------------------


def _create_order(client: TestClient, external_id: str, minutes: int = 60) -> dict:
    resp = client.post(
        "/v1/booking/orders",
        headers=_booking_headers(),
        json={"external_order_id": external_id, "console_kind": "ps5", "duration_minutes": minutes},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _accept_with_order(client: TestClient, token: str, order_id: str) -> str:
    pending = client.post("/v1/sessions/request", headers={"X-Device-Token": token})
    assert pending.status_code == 202, pending.text
    lease_id = pending.json()["lease_id"]
    assert client.post("/v1/admin/login", json={"password": "test-admin"}).status_code == 200
    appr = client.post(
        f"/v1/admin/leases/{lease_id}/approve",
        json={"minutes": 15, "prepaid_order_id": order_id},
    )
    assert appr.status_code == 200, appr.text
    return lease_id


def _get(client: TestClient, key: str) -> dict:
    resp = client.get(f"/v1/booking/orders/{key}", headers=_booking_headers())
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_phase_queued_before_accept(client: TestClient):
    order = _create_order(client, "gv-phase-queued", 45)
    got = _get(client, "gv-phase-queued")
    assert got["order_id"] == order["order_id"]
    assert got["phase"] == "queued"
    assert got["seconds_remaining"] == 0
    assert got["session"] is None
    assert got["server_time"].endswith("Z")


def test_phase_live_then_paused_then_reconnecting_then_live(
    client: TestClient, registered_device: dict
):
    token = registered_device["token"]
    order = _create_order(client, "gv-phase-cycle", 40)
    lease_id = _accept_with_order(client, token, order["order_id"])

    live = _get(client, "gv-phase-cycle")
    assert live["status"] == "consumed"
    assert live["phase"] == "live"
    assert live["session"]["lease_id"] == lease_id
    assert live["session"]["lease_status"] == "active"
    assert live["session"]["ends_at"].endswith("Z")
    assert live["session"]["started_at"].endswith("Z")
    assert live["session"]["finished_at"] is None
    assert 39 * 60 <= live["seconds_remaining"] <= 40 * 60
    assert live["seconds_remaining"] == live["session"]["seconds_remaining"]

    pause = client.post(f"/v1/sessions/{lease_id}/pause", headers={"X-Device-Token": token})
    assert pause.status_code == 200, pause.text
    paused = _get(client, "gv-phase-cycle")
    assert paused["phase"] == "paused"
    assert paused["session"]["lease_status"] == "paused"
    assert paused["session"]["ends_at"] is None
    assert 0 < paused["seconds_remaining"] <= 40 * 60

    rereq = client.post("/v1/sessions/request", headers={"X-Device-Token": token})
    assert rereq.status_code == 202, rereq.text
    reconnecting = _get(client, "gv-phase-cycle")
    assert reconnecting["phase"] == "reconnecting"
    assert reconnecting["seconds_remaining"] == paused["seconds_remaining"] or (
        0 < reconnecting["seconds_remaining"] <= 40 * 60
    )

    appr = client.post(f"/v1/admin/leases/{lease_id}/approve", json={"minutes": 99})
    assert appr.status_code == 200, appr.text
    live_again = _get(client, "gv-phase-cycle")
    assert live_again["phase"] == "live"
    # Resume keeps the banked time; the first-start timestamp stays the original Accept.
    assert live_again["session"]["started_at"] == live["session"]["started_at"]


def test_phase_completed_when_time_runs_out(
    client: TestClient, registered_device: dict, db
):
    import asyncio

    from app.config import get_settings
    from app.models import Lease, utcnow
    from app.services import sweep_expired
    from app.tailscale import TailscaleClient
    from datetime import timedelta

    token = registered_device["token"]
    order = _create_order(client, "gv-phase-done", 30)
    lease_id = _accept_with_order(client, token, order["order_id"])

    lease = db.get(Lease, lease_id)
    assert lease is not None
    lease.ends_at = utcnow() - timedelta(minutes=2)
    db.commit()

    # Before the sweeper runs, an overdue active lease must already read as completed.
    pre = _get(client, "gv-phase-done")
    assert pre["phase"] == "completed"
    assert pre["seconds_remaining"] == 0

    settings = get_settings()
    assert asyncio.run(sweep_expired(db, TailscaleClient(settings), settings)) == 1
    done = _get(client, "gv-phase-done")
    assert done["phase"] == "completed"
    assert done["session"]["lease_status"] == "expired"
    assert done["session"]["seconds_remaining"] == 0
    assert done["session"]["ends_at"] is None
    assert done["session"]["finished_at"].endswith("Z")


def test_phase_ended_when_staff_revokes(client: TestClient, registered_device: dict):
    token = registered_device["token"]
    order = _create_order(client, "gv-phase-revoked", 30)
    lease_id = _accept_with_order(client, token, order["order_id"])

    assert client.post(f"/v1/admin/leases/{lease_id}/revoke").status_code == 200
    got = _get(client, "gv-phase-revoked")
    assert got["phase"] == "ended"
    assert got["session"]["lease_status"] == "revoked"
    assert got["seconds_remaining"] == 0
    assert got["session"]["finished_at"].endswith("Z")


def test_phase_cancelled_and_expired_open(client: TestClient, db):
    from datetime import timedelta

    from app.models import PrepaidOrder, utcnow

    created = _create_order(client, "gv-phase-cancel", 30)
    assert (
        client.post(
            f"/v1/booking/orders/{created['order_id']}/cancel", headers=_booking_headers()
        ).status_code
        == 200
    )
    assert _get(client, "gv-phase-cancel")["phase"] == "cancelled"

    other = _create_order(client, "gv-phase-expired", 30)
    row = db.get(PrepaidOrder, other["order_id"])
    assert row is not None
    row.expires_at = utcnow() - timedelta(hours=1)
    db.commit()
    assert _get(client, "gv-phase-expired")["phase"] == "expired"


def test_list_orders_filter_by_ids(client: TestClient):
    _create_order(client, "gv-batch-a", 30)
    _create_order(client, "gv-batch-b", 30)
    _create_order(client, "gv-batch-c", 30)

    resp = client.get(
        "/v1/booking/orders?ids=gv-batch-a,gv-batch-c", headers=_booking_headers()
    )
    assert resp.status_code == 200, resp.text
    ids = {row["external_order_id"] for row in resp.json()}
    assert ids == {"gv-batch-a", "gv-batch-c"}
    assert all("phase" in row and "server_time" in row for row in resp.json())

    empty = client.get("/v1/booking/orders?ids=", headers=_booking_headers())
    assert empty.status_code == 200
    assert empty.json() == []


# ---------------------------------------------------------------------------
# Pause -> rejoin hold (console reserved for the pausing customer, then released)
# ---------------------------------------------------------------------------


def _ps5_availability(client: TestClient) -> dict:
    resp = client.get("/v1/booking/availability", headers=_booking_headers())
    assert resp.status_code == 200, resp.text
    rows = resp.json().get("kinds") or resp.json()["consoles"]
    return next(row for row in rows if row["kind"] == "ps5")


def _register_other_device(client: TestClient) -> str:
    resp = client.post(
        "/v1/devices/register", json={"label": "other-pc", "machine_id": "other-machine-0002"}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def test_pause_holds_console_for_rejoin_window(client: TestClient, registered_device: dict):
    token = registered_device["token"]
    order = _create_order(client, "gv-hold", 40)
    lease_id = _accept_with_order(client, token, order["order_id"])
    other_token = _register_other_device(client)

    assert client.post(f"/v1/sessions/{lease_id}/pause", headers={"X-Device-Token": token}).status_code == 200

    # Inside the window: console is reserved, so it is not free for anyone else.
    held = _ps5_availability(client)
    assert held["free_now"] is False
    assert 0 < held["blocking_seconds"] <= 120
    status = client.get("/v1/sessions/status").json()
    assert status["busy"] is True
    assert 0 < status["seconds_remaining"] <= 120

    blocked = client.post("/v1/sessions/request", headers={"X-Device-Token": other_token})
    assert blocked.status_code in (409, 503), blocked.text

    # The order page can show a rejoin countdown.
    paused = _get(client, "gv-hold")
    assert paused["phase"] == "paused"
    assert 0 < paused["session"]["rejoin_seconds"] <= 120

    # The pausing customer can still rejoin within the window.
    rejoin = client.post("/v1/sessions/request", headers={"X-Device-Token": token})
    assert rejoin.status_code == 202, rejoin.text


def test_pause_hold_lapses_and_console_is_free_for_anyone(
    client: TestClient, registered_device: dict, db
):
    from datetime import timedelta

    from app.models import Lease, utcnow

    token = registered_device["token"]
    order = _create_order(client, "gv-hold-lapse", 40)
    lease_id = _accept_with_order(client, token, order["order_id"])
    other_token = _register_other_device(client)
    assert client.post(f"/v1/sessions/{lease_id}/pause", headers={"X-Device-Token": token}).status_code == 200

    # Simulate 2+ minutes passing since the pause (ends_at is frozen at the pause instant).
    lease = db.get(Lease, lease_id)
    assert lease is not None
    lease.ends_at = utcnow() - timedelta(seconds=125)
    db.commit()

    free = _ps5_availability(client)
    assert free["free_now"] is True
    assert free["blocking_seconds"] == 0
    assert client.get("/v1/sessions/status").json()["busy"] is False

    # Banked time is kept, but the rejoin countdown is over.
    paused = _get(client, "gv-hold-lapse")
    assert paused["phase"] == "paused"
    assert paused["seconds_remaining"] > 0
    assert paused["session"]["rejoin_seconds"] == 0

    # Another customer can now take the console.
    taken = client.post("/v1/sessions/request", headers={"X-Device-Token": other_token})
    assert taken.status_code == 202, taken.text

    # The original customer can no longer jump the queue; their banked time waits.
    late = client.post("/v1/sessions/request", headers={"X-Device-Token": token})
    assert late.status_code in (409, 503), late.text


def test_consumed_order_with_purged_lease_reads_as_ended(client: TestClient, registered_device: dict, db):
    from app.models import Lease

    token = registered_device["token"]
    order = _create_order(client, "gv-purged", 30)
    lease_id = _accept_with_order(client, token, order["order_id"])

    lease = db.get(Lease, lease_id)
    assert lease is not None
    db.delete(lease)
    db.commit()

    got = _get(client, "gv-purged")
    assert got["status"] == "consumed"
    assert got["phase"] == "ended"
    assert got["seconds_remaining"] == 0
