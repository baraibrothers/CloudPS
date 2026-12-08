from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AuditLog, ConsoleConfig, Device, Lease, LeaseStatus, ServerSettings, utcnow
from app.security import generate_device_token, generate_system_username, hash_token
from app.tailscale import EffectiveTailscaleConfig, TailscaleClient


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


def audit(db: Session, action: str, detail: str = "", actor: str = "system") -> None:
    db.add(AuditLog(action=action, detail=detail, actor=actor))


def get_or_create_console(db: Session, settings: Settings) -> ConsoleConfig:
    console = db.get(ConsoleConfig, 1)
    if not console:
        console = ConsoleConfig(id=1, default_lease_minutes=settings.session_default_minutes)
        db.add(console)
        db.commit()
        db.refresh(console)
    return console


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
    api_key = (row.tailscale_api_key or "").strip() or settings.tailscale_api_key
    tailnet = (row.tailscale_tailnet or "").strip() or settings.tailscale_tailnet
    tag = (row.tailscale_tag or "").strip() or settings.tailscale_tag
    if row.tailscale_mock is None:
        mock = bool(settings.tailscale_mock)
    else:
        mock = bool(row.tailscale_mock)
    public_base_url = (row.public_base_url or "").strip() or settings.public_base_url
    return EffectiveTailscaleConfig(
        api_key=api_key,
        tailnet=tailnet or "-",
        tag=tag or "tag:chiaki-session",
        mock=mock,
        public_base_url=public_base_url,
    )


def register_device(db: Session, label: str = "") -> tuple[Device, str]:
    token = generate_device_token()
    username = generate_system_username()
    # Extremely unlikely collision; retry a few times
    for _ in range(5):
        exists = db.scalar(select(Device).where(Device.system_username == username))
        if not exists:
            break
        username = generate_system_username()
    device = Device(token_hash=hash_token(token), system_username=username, label=label or "")
    db.add(device)
    audit(db, "device_register", f"username={username}", actor=username)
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
    current = active_lease(db)
    if current:
        if current.device_id == device.id:
            # Same device reclaiming / refreshing active lease: reissue is not done; return existing
            return current
        holder = db.get(Device, current.device_id)
        raise BusyError(current, holder.system_username if holder else "unknown")

    console = get_or_create_console(db, settings)
    if not console.host or not console.rp_regist_key or not console.rp_key:
        raise ConfigError("console not configured")

    minutes = console.default_lease_minutes or settings.session_default_minutes
    starts = utcnow()
    ends = starts + timedelta(minutes=minutes)
    hostname = device.system_username

    auth = await ts.create_auth_key(hostname=hostname, expires_at=ends, description=f"lease-{device.system_username}")
    lease = Lease(
        device_id=device.id,
        status=LeaseStatus.active,
        starts_at=starts,
        ends_at=ends,
        last_heartbeat_at=starts,
        assigned_hostname=hostname,
        tailscale_auth_key_id=auth.key_id,
    )
    db.add(lease)
    audit(db, "lease_grant", f"lease={lease.id} device={device.system_username}", actor=device.system_username)
    db.commit()
    db.refresh(lease)
    # Stash plaintext auth key on the instance for response (not persisted)
    lease._auth_key_plaintext = auth.key  # type: ignore[attr-defined]
    return lease


async def end_lease(
    db: Session,
    ts: TailscaleClient,
    lease: Lease,
    *,
    status: LeaseStatus = LeaseStatus.ended,
    actor: str = "system",
) -> None:
    if lease.status != LeaseStatus.active:
        return
    lease.status = status
    await ts.revoke_auth_key(lease.tailscale_auth_key_id)
    await ts.delete_device_by_hostname(lease.assigned_hostname)
    audit(db, f"lease_{status.value}", f"lease={lease.id}", actor=actor)
    db.commit()


def heartbeat_lease(db: Session, lease: Lease) -> Lease:
    if lease.status != LeaseStatus.active:
        raise NotFoundError("lease not active")
    if seconds_remaining(lease.ends_at) <= 0:
        raise NotFoundError("lease expired")
    lease.last_heartbeat_at = utcnow()
    db.commit()
    db.refresh(lease)
    return lease


async def extend_lease(db: Session, lease: Lease, extra_minutes: int, actor: str = "admin") -> Lease:
    if lease.status != LeaseStatus.active:
        raise NotFoundError("lease not active")
    lease.ends_at = lease.ends_at + timedelta(minutes=extra_minutes)
    audit(db, "lease_extend", f"lease={lease.id} +{extra_minutes}m", actor=actor)
    db.commit()
    db.refresh(lease)
    return lease


async def sweep_expired(db: Session, ts: TailscaleClient, settings: Settings) -> int:
    now = utcnow()
    grace = timedelta(seconds=settings.heartbeat_grace_sec)
    leases = db.scalars(select(Lease).where(Lease.status == LeaseStatus.active)).all()
    count = 0
    for lease in leases:
        expired_by_time = _as_utc(lease.ends_at) <= now
        stale_heartbeat = False
        if lease.last_heartbeat_at is not None:
            last = _as_utc(lease.last_heartbeat_at)
            stale_heartbeat = (now - last) > grace
        if expired_by_time or stale_heartbeat:
            reason = LeaseStatus.expired if expired_by_time else LeaseStatus.revoked
            await end_lease(db, ts, lease, status=reason, actor="sweeper")
            count += 1
    return count
