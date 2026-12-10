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
