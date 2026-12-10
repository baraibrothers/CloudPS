from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    ConsoleConfig,
    ConsoleKind,
    Lease,
    LeaseStatus,
    PrepaidOrder,
    PrepaidOrderStatus,
    new_id,
    utcnow,
)
from app.schemas import AvailableInParts, KindAvailability, PrepaidOrderOut
from app.services import (
    console_busy_lease,
    list_consoles,
    seconds_remaining,
)


class BookingError(Exception):
    def __init__(self, message: str, code: str, status_code: int = 400):
        self.message = message
        self.code = code
        self.status_code = status_code
        super().__init__(message)


class BookingUnauthorized(Exception):
    """401 for GameVault clients — handled as flat {detail, code: BOOKING_UNAUTHORIZED}."""

    def __init__(self, detail: str = "booking API key required"):
        self.detail = detail
        super().__init__(detail)


VALID_CONSOLE_KINDS = {ConsoleKind.ps5.value, ConsoleKind.ps4_pro.value}


def seconds_to_hms(total: int) -> dict[str, int]:
    s = max(0, int(total or 0))
    hours, rem = divmod(s, 3600)
    minutes, seconds = divmod(rem, 60)
    return {"hours": hours, "minutes": minutes, "seconds": seconds}


def open_prepaid_orders(db: Session, kind: str) -> list[PrepaidOrder]:
    kind = (kind or "").strip().lower()
    return list(
        db.scalars(
            select(PrepaidOrder)
            .where(PrepaidOrder.console_kind == kind)
            .where(PrepaidOrder.status == PrepaidOrderStatus.open.value)
            .order_by(PrepaidOrder.created_at.asc())
        ).all()
    )


def list_open_prepaid_orders(db: Session) -> list[PrepaidOrder]:
    return list(
        db.scalars(
            select(PrepaidOrder)
            .where(PrepaidOrder.status == PrepaidOrderStatus.open.value)
            .order_by(PrepaidOrder.created_at.asc())
        ).all()
    )


def _blocking_seconds_for_kind(db: Session, settings: Settings, kind: str) -> tuple[int, bool]:
    """Return (max remaining seconds across busy consoles, has_free_online_console).

    Paused leases do not block. Active uses ends_at remaining; pending uses
    banked remaining_seconds or the console default duration.
    """
    kind = (kind or "").strip().lower()
    consoles = [
        c
        for c in list_consoles(db)
        if c.enabled and (c.kind or ConsoleKind.ps5.value) == kind
    ]
    blocking = 0
    has_free_online = False
    for console in consoles:
        busy = console_busy_lease(db, console.id)
        if busy is None:
            if console.last_online:
                has_free_online = True
            continue
        if busy.status == LeaseStatus.active:
            blocking = max(blocking, seconds_remaining(busy.ends_at))
        elif busy.status == LeaseStatus.pending:
            rem = int(busy.remaining_seconds or 0)
            if rem > 0:
                blocking = max(blocking, rem)
            else:
                mins = console.default_lease_minutes or settings.session_default_minutes
                blocking = max(blocking, max(1, int(mins)) * 60)
    return blocking, has_free_online


def compute_kind_availability(db: Session, settings: Settings, kind: str) -> KindAvailability:
    kind = (kind or "").strip().lower()
    if kind not in VALID_CONSOLE_KINDS:
        raise BookingError(
            f"invalid console_kind {kind!r}; use ps5 or ps4_pro",
            code="BOOKING_INVALID_KIND",
            status_code=400,
        )
    blocking_seconds, has_free_online = _blocking_seconds_for_kind(db, settings, kind)
    open_orders = open_prepaid_orders(db, kind)
    queue_seconds = sum(max(1, int(o.duration_minutes or 0)) * 60 for o in open_orders)

    # Free if an enabled console of this kind is online with no blocker and no open prepaid queue.
    free_now = bool(has_free_online and not open_orders)
    if free_now:
        available_in_seconds = 0
    elif has_free_online:
        available_in_seconds = queue_seconds
    else:
        available_in_seconds = blocking_seconds + queue_seconds

    parts = seconds_to_hms(available_in_seconds)
    return KindAvailability(
        kind=kind,  # type: ignore[arg-type]
        console_kind=kind,  # type: ignore[arg-type]
        free_now=free_now,
        available_in_seconds=available_in_seconds,
        available_in=AvailableInParts(**parts),
        open_order_count=len(open_orders),
        blocking_seconds=blocking_seconds,
    )


def compute_order_queue(db: Session, settings: Settings, order: PrepaidOrder) -> tuple[int, int]:
    """Return (queue_position 1-based among open, queue_eta_seconds until this order can start)."""
    kind = order.console_kind
    blocking_seconds, has_free_online = _blocking_seconds_for_kind(db, settings, kind)
    open_orders = open_prepaid_orders(db, kind)

    position = 0
    ahead_seconds = 0
    found = False
    for idx, o in enumerate(open_orders, start=1):
        if o.id == order.id:
            position = idx
            found = True
            break
        ahead_seconds += max(1, int(o.duration_minutes or 0)) * 60

    if not found:
        # Consumed/cancelled/linked — no queue
        return 0, 0

    if has_free_online and position == 1 and blocking_seconds == 0:
        eta = 0
    elif has_free_online:
        eta = ahead_seconds
    else:
        eta = blocking_seconds + ahead_seconds
    return position, eta


def prepaid_order_out(db: Session, settings: Settings, order: PrepaidOrder) -> PrepaidOrderOut:
    position, eta = compute_order_queue(db, settings, order)
    return PrepaidOrderOut(
        order_id=order.id,
        external_order_id=order.external_order_id,
        redeem_code=order.redeem_code,
        duration_minutes=order.duration_minutes,
        console_kind=order.console_kind,
        status=order.status,
        queue_eta_seconds=eta,
        queue_position=position,
        customer_label=order.customer_label or "",
        amount=order.amount or "",
        currency=order.currency or "",
        lease_id=order.lease_id,
        created_at=order.created_at,
        expires_at=order.expires_at,
    )


def _generate_redeem_code(db: Session) -> str:
    for _ in range(16):
        code = secrets.token_hex(4).upper()
        exists = db.scalar(select(PrepaidOrder).where(PrepaidOrder.redeem_code == code))
        if not exists:
            return code
    return secrets.token_hex(8).upper()


def create_prepaid_order(
    db: Session,
    settings: Settings,
    *,
    external_order_id: str,
    console_kind: str,
    duration_minutes: int,
    customer_label: str | None = None,
    amount: str | None = None,
    currency: str | None = None,
    require_free_now: bool = False,
    expires_at: datetime | None = None,
) -> PrepaidOrder:
    external_order_id = (external_order_id or "").strip()
    if not external_order_id:
        raise BookingError("external_order_id required", code="BOOKING_INVALID", status_code=400)

    kind = (console_kind or "").strip().lower()
    if kind not in VALID_CONSOLE_KINDS:
        raise BookingError(
            "console_kind must be ps5 or ps4_pro",
            code="BOOKING_INVALID_KIND",
            status_code=400,
        )

    existing = db.scalar(
        select(PrepaidOrder).where(PrepaidOrder.external_order_id == external_order_id)
    )
    if existing:
        return existing

    avail = compute_kind_availability(db, settings, kind)
    if require_free_now and not avail.free_now:
        raise BookingError(
            "console kind is not free now",
            code="BOOKING_NOT_FREE",
            status_code=409,
        )

    if expires_at is None:
        ttl = int(getattr(settings, "booking_order_ttl_days", 0) or 0)
        if ttl > 0:
            expires_at = utcnow() + timedelta(days=ttl)

    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    order = PrepaidOrder(
        id=new_id(),
        external_order_id=external_order_id,
        console_kind=kind,
        duration_minutes=max(1, min(24 * 60, int(duration_minutes))),
        status=PrepaidOrderStatus.open.value,
        customer_label=(customer_label or "").strip()[:256],
        redeem_code=_generate_redeem_code(db),
        amount=(amount or "").strip()[:64],
        currency=(currency or "").strip()[:16],
        expires_at=expires_at,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def get_prepaid_order(db: Session, order_id: str) -> PrepaidOrder | None:
    """Lookup by internal id or external_order_id."""
    key = (order_id or "").strip()
    if not key:
        return None
    return db.scalar(
        select(PrepaidOrder).where(
            or_(PrepaidOrder.id == key, PrepaidOrder.external_order_id == key)
        )
    )


def list_prepaid_orders(db: Session, status: str | None = None) -> list[PrepaidOrder]:
    q = select(PrepaidOrder).order_by(PrepaidOrder.created_at.desc())
    if status:
        q = q.where(PrepaidOrder.status == status.strip().lower())
    return list(db.scalars(q).all())


def cancel_prepaid_order(db: Session, order: PrepaidOrder) -> PrepaidOrder:
    if order.status != PrepaidOrderStatus.open.value:
        raise BookingError(
            f"order status is {order.status}; only open orders can be cancelled",
            code="BOOKING_NOT_CANCELLABLE",
            status_code=409,
        )
    order.status = PrepaidOrderStatus.cancelled.value
    db.add(order)
    db.commit()
    db.refresh(order)
    return order


def link_prepaid_on_approve(
    db: Session,
    lease: Lease,
    prepaid_order_id: str | None,
    *,
    banked_resume: bool,
) -> PrepaidOrder | None:
    """Attach a prepaid order when approving a fresh (non-banked) lease.

    Banked resume must not consume the order. On success path the caller marks
    the order consumed after the grant succeeds.
    """
    if banked_resume or not (prepaid_order_id or "").strip():
        return None

    order = get_prepaid_order(db, prepaid_order_id.strip())
    if not order:
        raise BookingError("prepaid order not found", code="BOOKING_ORDER_NOT_FOUND", status_code=404)
    if order.status not in (
        PrepaidOrderStatus.open.value,
        PrepaidOrderStatus.linked.value,
    ):
        raise BookingError(
            f"prepaid order is {order.status}, expected open or linked",
            code="BOOKING_ORDER_UNAVAILABLE",
            status_code=409,
        )

    console: ConsoleConfig | None = None
    if lease.console_id:
        console = db.get(ConsoleConfig, lease.console_id)
    lease_kind = (console.kind if console else ConsoleKind.ps5.value) or ConsoleKind.ps5.value
    if order.console_kind != lease_kind:
        raise BookingError(
            f"prepaid order kind {order.console_kind} does not match console kind {lease_kind}",
            code="BOOKING_KIND_MISMATCH",
            status_code=409,
        )

    order.status = PrepaidOrderStatus.linked.value
    order.lease_id = lease.id
    lease.prepaid_order_id = order.id
    db.add(order)
    db.add(lease)
    return order


def consume_prepaid_order(db: Session, order: PrepaidOrder, lease: Lease) -> None:
    order.status = PrepaidOrderStatus.consumed.value
    order.lease_id = lease.id
    lease.prepaid_order_id = order.id
    db.add(order)
    db.add(lease)
