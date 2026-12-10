from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import (
    AuditLog,
    ConsoleConfig,
    ConsoleKind,
    Lease,
    LeaseStatus,
    PrepaidOrder,
    PrepaidOrderStatus,
    new_id,
    utcnow,
)
from app.schemas import AvailableInParts, KindAvailability, PrepaidOrderOut, PrepaidSessionOut
from app.services import (
    _as_utc,
    console_busy_lease,
    list_consoles,
    paused_hold_remaining,
    seconds_remaining,
)

# Customer-facing lifecycle for a prepaid order (see compute_order_session).
PHASE_QUEUED = "queued"  # paid, waiting for staff to accept
PHASE_LIVE = "live"  # session running, countdown ticking
PHASE_PAUSED = "paused"  # customer disconnected; remaining time banked
PHASE_RECONNECTING = "reconnecting"  # customer re-requested; waiting for staff Accept
PHASE_COMPLETED = "completed"  # all purchased time used
PHASE_ENDED = "ended"  # revoked early by staff
PHASE_CANCELLED = "cancelled"
PHASE_EXPIRED = "expired"  # never started before the order expired
TERMINAL_PHASES = frozenset({PHASE_COMPLETED, PHASE_ENDED, PHASE_CANCELLED, PHASE_EXPIRED})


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

    A paused lease only blocks while its rejoin hold lasts (``pause_rejoin_grace_sec``);
    after that the console is free for anyone. Active uses ends_at remaining; pending uses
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
        elif busy.status == LeaseStatus.paused:
            # Held for the pausing customer's rejoin window only.
            blocking = max(blocking, paused_hold_remaining(busy))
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


def _lease_for_order(db: Session, order: PrepaidOrder) -> Lease | None:
    if order.lease_id:
        lease = db.get(Lease, order.lease_id)
        if lease is not None:
            return lease
    return db.scalar(
        select(Lease)
        .where(Lease.prepaid_order_id == order.id)
        .order_by(Lease.created_at.desc())
    )


def _lease_audit_time(
    db: Session, lease: Lease, actions: tuple[str, ...], *, latest: bool
) -> datetime | None:
    """Timestamp of the first/last audit row for this lease (survives lease row edits)."""
    q = (
        select(AuditLog.created_at)
        .where(AuditLog.detail.like(f"lease={lease.id}%"))
        .where(AuditLog.action.in_(actions))
    )
    q = q.order_by(AuditLog.created_at.desc() if latest else AuditLog.created_at.asc()).limit(1)
    value = db.scalar(q)
    return _as_utc(value) if value is not None else None


def compute_order_session(
    db: Session, order: PrepaidOrder
) -> tuple[str, int, PrepaidSessionOut | None]:
    """Return (phase, seconds_remaining, session) for customer-facing order status.

    Read-only: never mutates leases or orders. Phases:
      queued        open order waiting for staff Accept
      live          linked lease active with time left (countdown = seconds_remaining)
      paused        customer disconnected; banked time kept for reconnect
      reconnecting  customer re-requested a paused lease; waiting for staff Accept
      completed     lease expired/ended or no time left
      ended         lease revoked early by staff
      cancelled     order cancelled before use
      expired       open order passed expires_at without being used
    """
    now = utcnow()
    status = order.status

    if status == PrepaidOrderStatus.cancelled.value:
        return PHASE_CANCELLED, 0, None
    if status == PrepaidOrderStatus.expired.value:
        return PHASE_EXPIRED, 0, None
    if status == PrepaidOrderStatus.open.value:
        if order.expires_at is not None and _as_utc(order.expires_at) <= now:
            return PHASE_EXPIRED, 0, None
        return PHASE_QUEUED, 0, None

    # linked / consumed → a lease exists (or was purged by admin cleanup).
    lease = _lease_for_order(db, order)
    if lease is None:
        if status == PrepaidOrderStatus.consumed.value:
            # The lease row is gone (admin "purge session data"): nothing is running, so never
            # show a live session. Report it as closed by staff rather than "time used up".
            return PHASE_ENDED, 0, None
        return PHASE_QUEUED, 0, None

    lease_status = lease.status
    remaining = 0
    ends_at = None
    finished_at = None

    if lease_status == LeaseStatus.active:
        remaining = seconds_remaining(lease.ends_at)
        if remaining > 0:
            phase = PHASE_LIVE
            ends_at = _as_utc(lease.ends_at)
        else:
            phase = PHASE_COMPLETED
            finished_at = _as_utc(lease.ends_at)
    elif lease_status == LeaseStatus.paused:
        remaining = int(lease.remaining_seconds or 0)
        phase = PHASE_PAUSED if remaining > 0 else PHASE_COMPLETED
    elif lease_status == LeaseStatus.pending:
        remaining = int(lease.remaining_seconds or 0)
        phase = PHASE_RECONNECTING
    elif lease_status == LeaseStatus.revoked:
        phase = PHASE_ENDED
    else:  # ended | expired
        phase = PHASE_COMPLETED

    if phase in TERMINAL_PHASES and finished_at is None:
        finished_at = _lease_audit_time(
            db,
            lease,
            ("lease_ended", "lease_expired", "lease_revoked"),
            latest=True,
        )
        if finished_at is None:
            end = _as_utc(lease.ends_at)
            finished_at = end if end <= now else now

    started_at = _lease_audit_time(db, lease, ("lease_approve",), latest=False) or (
        _as_utc(lease.starts_at) if lease.starts_at else None
    )
    heartbeat = _as_utc(lease.last_heartbeat_at) if lease.last_heartbeat_at else None
    # Paused: seconds left to rejoin before the console is released to other customers.
    rejoin_seconds = paused_hold_remaining(lease) if phase == PHASE_PAUSED else 0

    if phase in TERMINAL_PHASES:
        remaining = 0

    session = PrepaidSessionOut(
        lease_id=lease.id,
        lease_status=lease_status.value,
        started_at=started_at,
        ends_at=ends_at,
        finished_at=finished_at if phase in TERMINAL_PHASES else None,
        seconds_remaining=remaining,
        last_heartbeat_at=heartbeat,
        rejoin_seconds=rejoin_seconds,
    )
    return phase, remaining, session


def prepaid_order_out(db: Session, settings: Settings, order: PrepaidOrder) -> PrepaidOrderOut:
    position, eta = compute_order_queue(db, settings, order)
    phase, remaining, session = compute_order_session(db, order)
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
        lease_id=order.lease_id or (session.lease_id if session else None),
        created_at=order.created_at,
        expires_at=order.expires_at,
        phase=phase,
        seconds_remaining=remaining,
        server_time=utcnow(),
        session=session,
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


def list_prepaid_orders(
    db: Session,
    status: str | None = None,
    external_ids: list[str] | None = None,
) -> list[PrepaidOrder]:
    q = select(PrepaidOrder).order_by(PrepaidOrder.created_at.desc())
    if status:
        q = q.where(PrepaidOrder.status == status.strip().lower())
    if external_ids:
        q = q.where(PrepaidOrder.external_order_id.in_(external_ids))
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
