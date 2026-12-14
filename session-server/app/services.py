from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.capture import CaptureError, capture_bundle
from app.config import Settings, get_settings
from app.console_probe import probe_console_host
from app.models import (
    AuditLog,
    ConsoleConfig,
    ConsoleKind,
    Device,
    Lease,
    LeaseStatus,
    ServerSettings,
    utcnow,
)
from app.security import generate_device_token, generate_system_username, hash_token
from app.tailscale import EffectiveTailscaleConfig, TailscaleClient

# Plaintext auth keys are never persisted — held until the client fetches the grant once.
_AUTH_KEY_STASH: dict[str, str] = {}

# Chiaki target defaults
TARGET_PS5 = 1000100
TARGET_PS4_PRO = 1000  # CHIAKI_TARGET_PS4_10-ish; admin can override


class BusyError(Exception):
    def __init__(self, lease: Lease, holder_username: str):
        self.lease = lease
        self.holder_username = holder_username


class AuthError(Exception):
    pass


class NotFoundError(Exception):
    pass


class ConfigError(Exception):
    pass


class NoConsoleAvailableError(Exception):
    """No enabled console is online and free for a new pending lease."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def stash_auth_key(lease_id: str, key: str) -> None:
    _AUTH_KEY_STASH[lease_id] = key


def take_auth_key(lease_id: str) -> str | None:
    return _AUTH_KEY_STASH.pop(lease_id, None)


def peek_auth_key(lease_id: str) -> str | None:
    return _AUTH_KEY_STASH.get(lease_id)


def audit(db: Session, action: str, detail: str = "", actor: str = "system") -> None:
    db.add(AuditLog(action=action, detail=detail, actor=actor))


def list_consoles(db: Session) -> list[ConsoleConfig]:
    return list(db.scalars(select(ConsoleConfig).order_by(ConsoleConfig.id.asc())).all())


def get_or_create_console(db: Session, settings: Settings) -> ConsoleConfig:
    """Primary console (lowest id) — used for capture sync + legacy single-console paths."""
    console = db.scalar(select(ConsoleConfig).order_by(ConsoleConfig.id.asc()))
    if not console:
        host = (settings.ps5_lan_host or "").strip()
        console = ConsoleConfig(
            nickname="PS5",
            host=host,
            kind=ConsoleKind.ps5.value,
            target=TARGET_PS5,
            default_lease_minutes=settings.session_default_minutes,
            enabled=True,
        )
        db.add(console)
        db.commit()
        db.refresh(console)
    elif not (console.host or "").strip() and (settings.ps5_lan_host or "").strip():
        console.host = settings.ps5_lan_host.strip()
        db.commit()
        db.refresh(console)
    return console


def default_target_for_kind(kind: str) -> int:
    if (kind or "").lower() == ConsoleKind.ps4_pro.value:
        return TARGET_PS4_PRO
    return TARGET_PS5


def paused_hold_remaining(lease: Lease) -> int:
    """Seconds left of the post-pause rejoin hold (0 = not held / already lapsed).

    ``pause_lease`` freezes ``ends_at`` at the pause instant, so ``ends_at`` is the pause
    time for paused leases (no extra column needed; survives restarts).
    """
    if lease.status != LeaseStatus.paused or int(lease.remaining_seconds or 0) <= 0:
        return 0
    grace = int(get_settings().pause_rejoin_grace_sec or 0)
    if grace <= 0:
        return 0
    held_until = _as_utc(lease.ends_at) + timedelta(seconds=grace)
    return max(0, int((held_until - utcnow()).total_seconds()))


def console_busy_lease(
    db: Session, console_id: int, *, ignore_device_id: str | None = None
) -> Lease | None:
    """Lease holding this console: pending, active, or paused still inside its rejoin hold.

    ``ignore_device_id`` lets the pausing customer see the console as free for *their own*
    reconnect while it is still held for them.
    """
    busy = db.scalar(
        select(Lease)
        .where(Lease.console_id == console_id)
        .where(Lease.status.in_([LeaseStatus.pending, LeaseStatus.active]))
        .order_by(Lease.created_at.desc())
    )
    if busy is not None:
        return busy
    return _held_paused_lease(db, console_id, ignore_device_id=ignore_device_id)


def _held_paused_lease(
    db: Session, console_id: int | None = None, *, ignore_device_id: str | None = None
) -> Lease | None:
    query = (
        select(Lease)
        .where(Lease.status == LeaseStatus.paused)
        .where(Lease.remaining_seconds > 0)
        .order_by(Lease.ends_at.desc())
    )
    if console_id is not None:
        query = query.where(Lease.console_id == console_id)
    for lease in db.scalars(query).all():
        if ignore_device_id and lease.device_id == ignore_device_id:
            continue
        if paused_hold_remaining(lease) > 0:
            return lease
    return None


def refresh_console_reachability(db: Session, settings: Settings, console: ConsoleConfig) -> ConsoleConfig:
    host = (console.host or "").strip()
    if not host:
        console.last_online = False
        console.last_ping_at = utcnow()
        console.last_ping_method = "none"
        console.last_ping_rtt_ms = None
        db.add(console)
        db.commit()
        db.refresh(console)
        return console
    result = probe_console_host(host, capture_url=settings.capture_url or "")
    console.last_online = bool(result.online)
    console.last_ping_at = utcnow()
    console.last_ping_method = result.method or ""
    console.last_ping_rtt_ms = int(result.rtt_ms) if result.rtt_ms is not None else None
    db.add(console)
    db.commit()
    db.refresh(console)
    return console


def refresh_all_console_reachability(db: Session, settings: Settings) -> list[ConsoleConfig]:
    get_or_create_console(db, settings)
    out: list[ConsoleConfig] = []
    for console in list_consoles(db):
        if not console.enabled:
            console.last_online = False
            console.last_ping_at = utcnow()
            console.last_ping_method = "disabled"
            db.add(console)
            db.commit()
            db.refresh(console)
            out.append(console)
            continue
        out.append(refresh_console_reachability(db, settings, console))
    return out


def pick_available_console(
    db: Session,
    settings: Settings,
    *,
    refresh: bool = True,
    ignore_device_id: str | None = None,
) -> ConsoleConfig:
    """Choose an enabled console that is online and not already leased (or held for a rejoin)."""
    get_or_create_console(db, settings)
    consoles = list_consoles(db)
    if refresh:
        for c in consoles:
            if c.enabled and (c.host or "").strip():
                refresh_console_reachability(db, settings, c)
        consoles = list_consoles(db)

    online_free: list[ConsoleConfig] = []
    any_enabled = False
    any_online = False
    for c in consoles:
        if not c.enabled:
            continue
        any_enabled = True
        if not c.last_online:
            continue
        any_online = True
        if console_busy_lease(db, c.id, ignore_device_id=ignore_device_id):
            continue
        online_free.append(c)

    if online_free:
        return online_free[0]
    if not any_enabled:
        raise NoConsoleAvailableError("No consoles configured/enabled")
    if not any_online:
        raise NoConsoleAvailableError(
            "No console is available right now. Please try again later."
        )
    raise NoConsoleAvailableError("All consoles are in use right now. Please try again later.")


def apply_capture_bundle_to_console(
    db: Session,
    settings: Settings,
    bundle: dict,
    *,
    actor: str = "system",
) -> ConsoleConfig:
    """Merge ActRemoteLink capture fields into console_config (not regist/morning)."""
    console = get_or_create_console(db, settings)
    if settings.ps5_lan_host:
        console.host = settings.ps5_lan_host
    elif not console.host:
        console.host = bundle.get("host") or console.host

    current = bundle.get("current") or {}
    prepare = bundle.get("prepare_pin") or {}
    pin_info = bundle.get("pin") or {}

    account_id = (
        pin_info.get("account_id_base64")
        or prepare.get("account_id_base64")
        or current.get("account_id_base64")
        or ""
    )
    if account_id:
        console.account_id = account_id

    pin_raw = pin_info.get("pin_raw") or ""
    if pin_raw:
        console.pin = pin_raw

    db.add(console)
    audit(
        db,
        "console_sync_capture",
        f"account_id_set={bool(account_id)} pin_set={bool(pin_raw)} host={console.host}",
        actor=actor,
    )
    db.commit()
    db.refresh(console)
    return console


async def refresh_console_from_capture(
    db: Session,
    settings: Settings,
    *,
    include_pin: bool = True,
    actor: str = "system",
) -> ConsoleConfig:
    """Live-pull host/account/PIN from ps5-capture (ActRemoteLink). Raises CaptureError."""
    bundle = await capture_bundle(settings, include_pin=include_pin)
    return apply_capture_bundle_to_console(db, settings, bundle, actor=actor)


def get_or_create_server_settings(db: Session) -> ServerSettings:
    row = db.get(ServerSettings, 1)
    if not row:
        row = ServerSettings(id=1)
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def resolve_tailscale_config(db: Session, settings: Settings) -> EffectiveTailscaleConfig:
    """DB values override .env when non-empty / explicitly set."""
    row = get_or_create_server_settings(db)
    auth_key = (getattr(row, "tailscale_auth_key", "") or "").strip() or (
        getattr(settings, "tailscale_auth_key", "") or ""
    )
    api_key = (row.tailscale_api_key or "").strip() or settings.tailscale_api_key
    # If someone pasted tskey-auth into the API field previously, treat it as auth key.
    db_api = (row.tailscale_api_key or "").strip()
    if not auth_key and db_api.startswith("tskey-auth-"):
        auth_key = db_api
        api_key = (settings.tailscale_api_key or "").strip()
        row.tailscale_auth_key = db_api
        row.tailscale_api_key = ""
        db.commit()
    elif not auth_key and api_key.startswith("tskey-auth-"):
        auth_key = api_key
        api_key = ""
    tailnet = (row.tailscale_tailnet or "").strip() or settings.tailscale_tailnet
    tag = (row.tailscale_tag or "").strip() or settings.tailscale_tag
    if row.tailscale_mock is None:
        mock = bool(settings.tailscale_mock)
    else:
        mock = bool(row.tailscale_mock)
    public_base_url = (row.public_base_url or "").strip() or settings.public_base_url
    return EffectiveTailscaleConfig(
        auth_key=auth_key,
        api_key=api_key,
        tailnet=tailnet or "-",
        tag=tag or "tag:cloudps-session",
        mock=mock,
        public_base_url=public_base_url,
    )


def register_device(
    db: Session,
    label: str = "",
    machine_id: str = "",
) -> tuple[Device, str]:
    """Register or re-bind a PC.

    With ``machine_id`` (hashed MAC / machine GUID from Chiaki): same PC keeps the
    same ``system_username`` across launches; only the device token is rotated.
    Without it (legacy clients): always creates a new random ``cloudps-xxxxxx``.
    """
    mid = (machine_id or "").strip().lower()
    lab = (label or "").strip()[:128]
    token = generate_device_token()

    if mid:
        existing = db.scalar(
            select(Device)
            .where(Device.machine_id == mid)
            .where(Device.revoked.is_(False))
            .order_by(Device.created_at.desc())
        )
        if existing:
            existing.token_hash = hash_token(token)
            if lab:
                existing.label = lab
            db.add(existing)
            audit(db, "device_rebind", f"username={existing.system_username} machine_id={mid[:12]}", actor=existing.system_username)
            db.commit()
            db.refresh(existing)
            return existing, token

    # Fallback: unique PC hostname (label) — recovers continuity when MAC fingerprint
    # shifts (adapters up/down) but the same Windows machine name is still unique.
    if lab:
        same_label = list(
            db.scalars(
                select(Device)
                .where(Device.revoked.is_(False))
                .where(Device.label == lab)
                .order_by(Device.created_at.desc())
            ).all()
        )
        if len(same_label) == 1:
            existing = same_label[0]
            existing.token_hash = hash_token(token)
            if mid:
                existing.machine_id = mid
            db.add(existing)
            audit(
                db,
                "device_rebind",
                f"username={existing.system_username} label={lab} machine_id={mid[:12] if mid else '-'}",
                actor=existing.system_username,
            )
            db.commit()
            db.refresh(existing)
            return existing, token

    username = generate_system_username()
    for _ in range(5):
        exists = db.scalar(select(Device).where(Device.system_username == username))
        if not exists:
            break
        username = generate_system_username()
    device = Device(
        token_hash=hash_token(token),
        system_username=username,
        machine_id=mid,
        label=lab,
    )
    db.add(device)
    audit(db, "device_register", f"username={username} machine_id={mid[:12] if mid else '-'}", actor=username)
    db.commit()
    db.refresh(device)
    return device, token


def authenticate_device(db: Session, token: str) -> Device:
    if not token:
        raise AuthError("missing device token")
    device = db.scalar(select(Device).where(Device.token_hash == hash_token(token)))
    if not device:
        raise AuthError("invalid device token")
    if device.revoked:
        raise AuthError("device revoked")
    return device


def active_lease(db: Session) -> Lease | None:
    now = utcnow()
    lease = db.scalar(
        select(Lease)
        .where(Lease.status == LeaseStatus.active)
        .where(Lease.ends_at > now)
        .order_by(Lease.starts_at.desc())
    )
    return lease


def pending_lease(db: Session) -> Lease | None:
    """Newest open pending request (at most one should exist)."""
    return db.scalar(
        select(Lease)
        .where(Lease.status == LeaseStatus.pending)
        .order_by(Lease.created_at.desc())
    )


def pending_leases(db: Session) -> list[Lease]:
    return list(
        db.scalars(
            select(Lease)
            .where(Lease.status == LeaseStatus.pending)
            .order_by(Lease.created_at.asc())
        ).all()
    )


def paused_leases(db: Session) -> list[Lease]:
    return list(
        db.scalars(
            select(Lease)
            .where(Lease.status == LeaseStatus.paused)
            .where(Lease.remaining_seconds > 0)
            .order_by(Lease.created_at.desc())
        ).all()
    )


def paused_lease_for_device(db: Session, device_id: str) -> Lease | None:
    return db.scalar(
        select(Lease)
        .where(Lease.device_id == device_id)
        .where(Lease.status == LeaseStatus.paused)
        .where(Lease.remaining_seconds > 0)
        .order_by(Lease.created_at.desc())
    )


def blocking_lease(db: Session) -> Lease | None:
    """Legacy helper: any active/pending lease (status page 'busy' if nothing free).

    With multiple consoles, prefer ``pick_available_console``; this still returns
    the newest blocker when *no* console is free. A paused lease still inside its
    rejoin hold counts as a blocker too.
    """
    return active_lease(db) or pending_lease(db) or _held_paused_lease(db)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def seconds_remaining(ends_at: datetime) -> int:
    return max(0, int((_as_utc(ends_at) - utcnow()).total_seconds()))


async def request_session(
    db: Session,
    settings: Settings,
    ts: TailscaleClient,
    device: Device,
) -> Lease:
    """Create a pending lease on an available online console (no time start yet).

    Flow: pick free+online console → pending (waiting for admin) → approve.
    Does NOT capture PIN or hand Tailscale keys — that happens on admin approve.

    If this device has a paused lease with banked time, re-queue it as *pending*
    when a console is free. Admin must Accept/Deny again; Accept resumes the
    banked remaining seconds (fresh PIN/keys — nothing stored on the client).
    """
    del ts  # keys handed only on approve / admin resume

    # Same device already has active/pending → return it
    mine_active = db.scalar(
        select(Lease)
        .where(Lease.device_id == device.id)
        .where(Lease.status == LeaseStatus.active)
        .order_by(Lease.starts_at.desc())
    )
    if mine_active:
        return mine_active
    mine_pending = db.scalar(
        select(Lease)
        .where(Lease.device_id == device.id)
        .where(Lease.status == LeaseStatus.pending)
        .order_by(Lease.created_at.desc())
    )
    if mine_pending:
        # Client is still waiting on Accept — keep pending "alive" for the abandon sweeper.
        mine_pending.last_heartbeat_at = utcnow()
        db.commit()
        db.refresh(mine_pending)
        return mine_pending

    mine_paused = paused_lease_for_device(db, device.id)
    if mine_paused:
        try:
            # Our own rejoin hold must not block our own reconnect.
            console = pick_available_console(db, settings, refresh=True, ignore_device_id=device.id)
        except NoConsoleAvailableError:
            blocker = blocking_lease(db)
            if blocker:
                holder = db.get(Device, blocker.device_id)
                raise BusyError(blocker, holder.system_username if holder else "unknown") from None
            raise
        mine_paused.status = LeaseStatus.pending
        mine_paused.console_id = console.id
        mine_paused.assigned_hostname = device.system_username
        # Keep remaining_seconds banked; placeholder ends_at until Accept.
        mine_paused.ends_at = utcnow() + timedelta(seconds=int(mine_paused.remaining_seconds or 0) or 60)
        mine_paused.last_heartbeat_at = utcnow()
        audit(
            db,
            "lease_rerequest",
            f"lease={mine_paused.id} remaining_seconds={mine_paused.remaining_seconds} "
            f"console={console.id}:{console.nickname}",
            actor=device.system_username,
        )
        db.commit()
        db.refresh(mine_paused)
        return mine_paused

    try:
        console = pick_available_console(db, settings, refresh=True)
    except NoConsoleAvailableError:
        # If every console is held by someone else, surface busy with that lease.
        blocker = blocking_lease(db)
        if blocker:
            holder = db.get(Device, blocker.device_id)
            raise BusyError(blocker, holder.system_username if holder else "unknown") from None
        raise

    minutes = console.default_lease_minutes or settings.session_default_minutes
    starts = utcnow()
    ends = starts + timedelta(minutes=minutes)  # placeholder until approve sets real window
    lease = Lease(
        device_id=device.id,
        console_id=console.id,
        status=LeaseStatus.pending,
        starts_at=starts,
        ends_at=ends,
        assigned_hostname=device.system_username,
        last_heartbeat_at=starts,
    )
    db.add(lease)
    audit(
        db,
        "lease_request",
        f"lease={lease.id} device={device.system_username} console={console.id}:{console.nickname}",
        actor=device.system_username,
    )
    db.commit()
    db.refresh(lease)
    return lease


async def abandon_pending_lease(
    db: Session,
    lease: Lease,
    *,
    actor: str = "system",
) -> Lease:
    """Client left while waiting for Accept — clear Needs attention; keep banked time.

    Resume pending (remaining_seconds > 0) → paused.
    Fresh pending (no banked time) → revoked (same as cancel).
    """
    if lease.status != LeaseStatus.pending:
        return lease
    banked = int(lease.remaining_seconds or 0)
    take_auth_key(lease.id)
    if banked > 0:
        lease.status = LeaseStatus.paused
        lease.ends_at = utcnow()
        audit(
            db,
            "lease_pending_abandoned",
            f"lease={lease.id} remaining_seconds={banked} → paused",
            actor=actor,
        )
        db.commit()
        db.refresh(lease)
        return lease
    lease.status = LeaseStatus.revoked
    lease.remaining_seconds = 0
    audit(db, "lease_pending_abandoned", f"lease={lease.id} → revoked", actor=actor)
    db.commit()
    db.refresh(lease)
    return lease


async def approve_lease(
    db: Session,
    settings: Settings,
    ts: TailscaleClient,
    lease: Lease,
    *,
    minutes: int,
    prepaid_order_id: str | None = None,
    actor: str = "admin",
) -> Lease:
    """Admin accepts a pending request: re-check console online, capture PIN, hand auth key."""
    if lease.status != LeaseStatus.pending:
        raise NotFoundError("lease is not pending")

    console = db.get(ConsoleConfig, lease.console_id) if lease.console_id else None
    if not console:
        console = get_or_create_console(db, settings)
        lease.console_id = console.id

    # Console must still be online before we start the timed lease.
    refresh_console_reachability(db, settings, console)
    if not console.last_online:
        raise ConfigError(
            f"Console {console.nickname} ({console.host}) is offline — cannot allocate time. "
            "Power it on and retry Accept."
        )

    other = console_busy_lease(db, console.id)
    if other and other.id != lease.id:
        holder = db.get(Device, other.device_id)
        raise BusyError(other, holder.system_username if holder else "unknown")

    # ActRemoteLink capture for PS5 only (PS4 Pro uses stored keys / manual fields).
    # PS5 grants never reuse stored regist/morning — Accept needs a fresh PIN.
    is_ps5 = (console.kind or ConsoleKind.ps5.value) == ConsoleKind.ps5.value
    if is_ps5:
        try:
            await refresh_console_from_capture(
                db,
                settings,
                include_pin=True,
                actor=actor,
            )
            db.refresh(console)
        except CaptureError:
            has_regist_inputs = bool(console.host and console.account_id and console.pin)
            if not has_regist_inputs:
                raise ConfigError(
                    "PS5 capture failed and console is incomplete "
                    "(need bin loader :9021 / agent :31337, or host + PSN Account-ID + Remote Play PIN)"
                ) from None

    has_stream_keys = bool(console.host and console.rp_regist_key and console.rp_key)
    has_regist_inputs = bool(console.host and console.account_id and console.pin)
    if is_ps5:
        if not has_regist_inputs:
            raise ConfigError(
                "console not configured — need Host + PSN Account-ID + Remote Play PIN (from capture)"
            )
    elif not (has_stream_keys or has_regist_inputs):
        raise ConfigError(
            "console not configured — need Host + PSN Account-ID + Remote Play PIN "
            "(from capture) or saved regist/morning keys"
        )

    device = db.get(Device, lease.device_id)
    hostname = lease.assigned_hostname or (device.system_username if device else "cloudps-client")
    starts = utcnow()
    # Re-Accept of a paused session keeps banked remaining time (ignore form minutes + prepaid).
    banked = int(lease.remaining_seconds or 0)
    prepaid = None
    if banked > 0:
        ends = starts + timedelta(seconds=banked)
        duration_note = f"banked_seconds={banked}"
    else:
        if prepaid_order_id:
            from app.booking import BookingError, consume_prepaid_order, link_prepaid_on_approve

            try:
                prepaid = link_prepaid_on_approve(
                    db, lease, prepaid_order_id, banked_resume=False
                )
            except BookingError as exc:
                raise ConfigError(exc.message) from exc
            if prepaid is not None:
                minutes = max(1, int(prepaid.duration_minutes or minutes))
        ends = starts + timedelta(minutes=max(1, minutes))
        duration_note = f"minutes={max(1, minutes)}"
        if prepaid is not None:
            duration_note += f" prepaid={prepaid.id}"

    try:
        auth = await ts.create_auth_key(
            hostname=hostname,
            expires_at=ends,
            description=f"lease-{hostname}",
        )
    except Exception as exc:
        raise ConfigError(f"Tailscale auth key mint failed: {exc}") from exc

    lease.status = LeaseStatus.active
    lease.starts_at = starts
    lease.ends_at = ends
    lease.remaining_seconds = 0
    lease.last_heartbeat_at = starts
    lease.assigned_hostname = hostname
    lease.tailscale_auth_key_id = auth.key_id
    stash_auth_key(lease.id, auth.key)
    lease._auth_key_plaintext = auth.key  # type: ignore[attr-defined]

    if prepaid is not None:
        from app.booking import consume_prepaid_order

        consume_prepaid_order(db, prepaid, lease)

    audit(
        db,
        "lease_approve",
        f"lease={lease.id} {duration_note} device={hostname}",
        actor=actor,
    )
    db.commit()
    db.refresh(lease)
    return lease


async def deny_lease(
    db: Session,
    lease: Lease,
    *,
    actor: str = "admin",
) -> None:
    if lease.status != LeaseStatus.pending:
        raise NotFoundError("lease is not pending")
    lease.status = LeaseStatus.revoked
    lease.remaining_seconds = 0
    take_auth_key(lease.id)
    audit(db, "lease_deny", f"lease={lease.id}", actor=actor)
    db.commit()


def _clear_ps5_stream_keys(db: Session, lease: Lease, *, actor: str) -> None:
    """Drop ephemeral PS5 regist/morning so the next connect cannot reuse stale keys."""
    if not lease.console_id:
        return
    console = db.get(ConsoleConfig, lease.console_id)
    if not console or (console.kind or ConsoleKind.ps5.value) != ConsoleKind.ps5.value:
        return
    if console.rp_regist_key or console.rp_key:
        console.rp_regist_key = ""
        console.rp_key = ""
        audit(
            db,
            "console_stream_keys_cleared",
            f"lease={lease.id} console={console.id}",
            actor=actor,
        )


async def end_lease(
    db: Session,
    ts: TailscaleClient,
    lease: Lease,
    *,
    status: LeaseStatus = LeaseStatus.ended,
    actor: str = "system",
) -> None:
    if lease.status == LeaseStatus.pending:
        lease.status = status if status != LeaseStatus.ended else LeaseStatus.revoked
        lease.remaining_seconds = 0
        take_auth_key(lease.id)
        audit(db, f"lease_{lease.status.value}", f"lease={lease.id}", actor=actor)
        db.commit()
        return
    if lease.status == LeaseStatus.paused:
        lease.status = status
        lease.remaining_seconds = 0
        take_auth_key(lease.id)
        _clear_ps5_stream_keys(db, lease, actor=actor)
        audit(db, f"lease_{status.value}", f"lease={lease.id}", actor=actor)
        db.commit()
        return
    if lease.status != LeaseStatus.active:
        return
    lease.status = status
    lease.remaining_seconds = 0
    take_auth_key(lease.id)
    await ts.revoke_auth_key(lease.tailscale_auth_key_id)
    await ts.delete_device_by_hostname(lease.assigned_hostname)
    _clear_ps5_stream_keys(db, lease, actor=actor)
    audit(db, f"lease_{status.value}", f"lease={lease.id}", actor=actor)
    db.commit()


async def pause_lease(
    db: Session,
    ts: TailscaleClient,
    lease: Lease,
    *,
    actor: str = "system",
) -> Lease:
    """Stop the lease timer and free the console; bank remaining seconds for resume."""
    if lease.status != LeaseStatus.active:
        return lease
    rem = seconds_remaining(lease.ends_at)
    if rem <= 0:
        await end_lease(db, ts, lease, status=LeaseStatus.expired, actor=actor)
        return lease

    lease.status = LeaseStatus.paused
    lease.remaining_seconds = rem
    # Freeze ends_at at "now" so status views do not show a live countdown.
    lease.ends_at = utcnow()
    take_auth_key(lease.id)
    await ts.revoke_auth_key(lease.tailscale_auth_key_id)
    await ts.delete_device_by_hostname(lease.assigned_hostname)
    _clear_ps5_stream_keys(db, lease, actor=actor)
    audit(
        db,
        "lease_paused",
        f"lease={lease.id} remaining_seconds={rem}",
        actor=actor,
    )
    db.commit()
    db.refresh(lease)
    return lease


async def resume_lease(
    db: Session,
    settings: Settings,
    ts: TailscaleClient,
    lease: Lease,
    *,
    actor: str = "system",
) -> Lease:
    """Resume a paused lease with its banked remaining time (fresh PIN + Tailscale key)."""
    if lease.status != LeaseStatus.paused:
        raise NotFoundError("lease is not paused")
    rem = int(lease.remaining_seconds or 0)
    if rem <= 0:
        await end_lease(db, ts, lease, status=LeaseStatus.expired, actor=actor)
        raise NotFoundError("paused lease has no remaining time")

    console = db.get(ConsoleConfig, lease.console_id) if lease.console_id else None
    if not console:
        console = get_or_create_console(db, settings)
        lease.console_id = console.id

    refresh_console_reachability(db, settings, console)
    if not console.last_online:
        raise ConfigError(
            f"Console {console.nickname} ({console.host}) is offline — cannot resume. "
            "Power it on and retry."
        )

    other = console_busy_lease(db, console.id)
    if other and other.id != lease.id:
        holder = db.get(Device, other.device_id)
        raise BusyError(other, holder.system_username if holder else "unknown")

    is_ps5 = (console.kind or ConsoleKind.ps5.value) == ConsoleKind.ps5.value
    if is_ps5:
        try:
            await refresh_console_from_capture(
                db,
                settings,
                include_pin=True,
                actor=actor,
            )
            db.refresh(console)
        except CaptureError:
            has_regist_inputs = bool(console.host and console.account_id and console.pin)
            if not has_regist_inputs:
                raise ConfigError(
                    "PS5 capture failed and console is incomplete "
                    "(need bin loader :9021 / agent :31337, or host + PSN Account-ID + Remote Play PIN)"
                ) from None

    has_stream_keys = bool(console.host and console.rp_regist_key and console.rp_key)
    has_regist_inputs = bool(console.host and console.account_id and console.pin)
    if is_ps5:
        if not has_regist_inputs:
            raise ConfigError(
                "console not configured — need Host + PSN Account-ID + Remote Play PIN (from capture)"
            )
    elif not (has_stream_keys or has_regist_inputs):
        raise ConfigError(
            "console not configured — need Host + PSN Account-ID + Remote Play PIN "
            "(from capture) or saved regist/morning keys"
        )

    device = db.get(Device, lease.device_id)
    hostname = lease.assigned_hostname or (device.system_username if device else "cloudps-client")
    starts = utcnow()
    ends = starts + timedelta(seconds=rem)

    try:
        auth = await ts.create_auth_key(
            hostname=hostname,
            expires_at=ends,
            description=f"lease-{hostname}-resume",
        )
    except Exception as exc:
        raise ConfigError(f"Tailscale auth key mint failed: {exc}") from exc

    lease.status = LeaseStatus.active
    lease.starts_at = starts
    lease.ends_at = ends
    lease.remaining_seconds = 0
    lease.last_heartbeat_at = starts
    lease.assigned_hostname = hostname
    lease.tailscale_auth_key_id = auth.key_id
    stash_auth_key(lease.id, auth.key)
    lease._auth_key_plaintext = auth.key  # type: ignore[attr-defined]

    audit(
        db,
        "lease_resumed",
        f"lease={lease.id} remaining_seconds={rem} device={hostname}",
        actor=actor,
    )
    db.commit()
    db.refresh(lease)
    return lease


def heartbeat_lease(db: Session, lease: Lease) -> Lease:
    if lease.status == LeaseStatus.paused:
        raise NotFoundError("lease paused")
    if lease.status != LeaseStatus.active:
        raise NotFoundError("lease not active")
    if seconds_remaining(lease.ends_at) <= 0:
        raise NotFoundError("lease expired")
    lease.last_heartbeat_at = utcnow()
    db.commit()
    db.refresh(lease)
    return lease


async def extend_lease(db: Session, lease: Lease, extra_minutes: int, actor: str = "admin") -> Lease:
    mins = max(1, int(extra_minutes))
    if lease.status == LeaseStatus.active:
        lease.ends_at = lease.ends_at + timedelta(minutes=mins)
    elif lease.status == LeaseStatus.paused:
        lease.remaining_seconds = int(lease.remaining_seconds or 0) + mins * 60
    else:
        raise NotFoundError("lease not active or paused")
    audit(db, "lease_extend", f"lease={lease.id} +{mins}m", actor=actor)
    db.commit()
    db.refresh(lease)
    return lease


async def set_lease_remaining(
    db: Session,
    lease: Lease,
    minutes: int,
    actor: str = "admin",
) -> Lease:
    """Set absolute remaining allocation (active countdown or paused bank)."""
    mins = max(1, int(minutes))
    if lease.status == LeaseStatus.active:
        lease.ends_at = utcnow() + timedelta(minutes=mins)
    elif lease.status == LeaseStatus.paused:
        lease.remaining_seconds = mins * 60
    else:
        raise NotFoundError("lease not active or paused")
    audit(db, "lease_set_remaining", f"lease={lease.id} remaining={mins}m", actor=actor)
    db.commit()
    db.refresh(lease)
    return lease


async def sweep_expired(db: Session, ts: TailscaleClient, settings: Settings) -> int:
    now = utcnow()
    grace = timedelta(seconds=settings.heartbeat_grace_sec)
    pending_grace = timedelta(
        seconds=max(30, int(getattr(settings, "pending_abandon_grace_sec", 90) or 90))
    )
    count = 0

    # Abandoned Accept prompts: CloudPS closed / stopped polling while pending.
    for lease in db.scalars(select(Lease).where(Lease.status == LeaseStatus.pending)).all():
        last = _as_utc(lease.last_heartbeat_at) if lease.last_heartbeat_at else _as_utc(lease.created_at)
        if (now - last) > pending_grace:
            await abandon_pending_lease(db, lease, actor="sweeper")
            count += 1

    leases = db.scalars(select(Lease).where(Lease.status == LeaseStatus.active)).all()
    for lease in leases:
        expired_by_time = _as_utc(lease.ends_at) <= now
        stale_heartbeat = False
        if lease.last_heartbeat_at is not None:
            last = _as_utc(lease.last_heartbeat_at)
            stale_heartbeat = (now - last) > grace
        if expired_by_time:
            await end_lease(db, ts, lease, status=LeaseStatus.expired, actor="sweeper")
            count += 1
        elif stale_heartbeat:
            # Disconnect without burning remaining allocation — resume on next request.
            await pause_lease(db, ts, lease, actor="sweeper")
            count += 1
    return count
