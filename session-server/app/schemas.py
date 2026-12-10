from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, PlainSerializer


def _utc_z(dt: datetime) -> str:
    """Emit UTC with trailing Z so clients do not treat naive ISO as local time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


UtcDateTime = Annotated[datetime, PlainSerializer(_utc_z, return_type=str, when_used="json")]


class DeviceRegisterResponse(BaseModel):
    device_id: str
    token: str
    system_username: str


class DeviceInfo(BaseModel):
    device_id: str
    system_username: str
    label: str
    has_machine_id: bool = False
    machine_id_short: str = ""  # first 12 hex chars of hashed MAC/GUID fingerprint
    revoked: bool
    created_at: UtcDateTime


class Ps5Payload(BaseModel):
    host: str
    nickname: str
    target: int
    regist_key: str
    morning: str
    pin: str = ""
    account_id: str = ""


class TailscalePayload(BaseModel):
    auth_key: str
    hostname: str
    login_server: Optional[str] = None


class SessionGranted(BaseModel):
    lease_id: str
    ends_at: UtcDateTime
    heartbeat_interval_sec: int
    system_username: str
    ps5: Ps5Payload
    tailscale: TailscalePayload


class SessionPending(BaseModel):
    status: str = "pending"
    lease_id: str
    message: str = "Waiting for admin approval"
    requested_at: UtcDateTime
    system_username: str = ""
    device_label: str = ""  # PC hostname for admin spotting
    console_id: int | None = None
    console_nickname: str = ""
    console_kind: str = ""
    console_host: str = ""
    # Banked time from a prior disconnect (0 for brand-new requests).
    seconds_remaining: int = 0
    resume: bool = False


class ConsoleStatusOut(BaseModel):
    id: int
    nickname: str
    host: str
    kind: str
    target: int
    enabled: bool
    online: bool
    available: bool  # online + enabled + not leased
    lease_status: str | None = None  # pending | active | None
    holder_username: str | None = None
    last_ping_at: datetime | None = None
    last_ping_method: str = ""
    last_ping_rtt_ms: int | None = None
    has_regist_key: bool = False
    has_rp_key: bool = False
    pin: str = ""
    account_id: str = ""
    default_lease_minutes: int = 60


class SessionBusy(BaseModel):
    busy: bool = True
    active_lease_id: str
    active_lease_ends_at: UtcDateTime
    seconds_remaining: int
    holder_username: str


class ApproveRequest(BaseModel):
    minutes: int = Field(default=60, ge=1, le=24 * 60)
    # Optional GameVault prepaid order to link on Accept (ignored on banked resume).
    prepaid_order_id: str | None = None


class AvailableInParts(BaseModel):
    hours: int = 0
    minutes: int = 0
    seconds: int = 0


class KindAvailability(BaseModel):
    kind: Literal["ps5", "ps4_pro"]
    # Alias for GameVault clients that prefer console_kind naming
    console_kind: Literal["ps5", "ps4_pro"] | None = None
    free_now: bool
    available_in_seconds: int = 0
    available_in: AvailableInParts
    open_order_count: int = 0
    blocking_seconds: int = 0


class BookingAvailabilityOut(BaseModel):
    consoles: list[KindAvailability]
    kinds: list[KindAvailability] | None = None


class PrepaidOrderCreate(BaseModel):
    external_order_id: str = Field(min_length=1, max_length=128)
    console_kind: Literal["ps5", "ps4_pro"]
    duration_minutes: int = Field(ge=1, le=24 * 60)
    customer_label: str | None = None
    amount: str | None = None
    currency: str | None = None
    require_free_now: bool = False
    expires_at: datetime | None = None


class PrepaidSessionOut(BaseModel):
    """Live view of the lease linked to a prepaid order (customer-facing progress)."""

    lease_id: str
    # pending | active | paused | ended | revoked | expired
    lease_status: str
    # First time this order went live (Accept). Falls back to the current run start.
    started_at: UtcDateTime | None = None
    # Wall-clock end for the *current* run; only set while the session is live.
    ends_at: UtcDateTime | None = None
    # When a finished session stopped (ended / expired / revoked); None while in progress.
    finished_at: UtcDateTime | None = None
    # live: countdown; paused/reconnecting: banked time; finished: 0
    seconds_remaining: int = 0
    last_heartbeat_at: UtcDateTime | None = None
    # paused only: seconds left to rejoin before the console is released to other customers
    # (0 = hold lapsed; the banked time is kept and resumes once a console is free).
    rejoin_seconds: int = 0


class PrepaidOrderOut(BaseModel):
    order_id: str
    external_order_id: str
    redeem_code: str
    duration_minutes: int
    console_kind: str
    status: str
    queue_eta_seconds: int = 0
    queue_position: int = 0
    customer_label: str = ""
    amount: str = ""
    currency: str = ""
    lease_id: str | None = None
    created_at: UtcDateTime
    expires_at: UtcDateTime | None = None
    # Customer-facing lifecycle (additive; older clients can ignore):
    #   queued | live | paused | reconnecting | completed | ended | cancelled | expired
    phase: str = "queued"
    # Same value as session.seconds_remaining when a session exists, else 0.
    seconds_remaining: int = 0
    # Server clock (UTC) so clients can correct local clock skew for countdowns.
    server_time: UtcDateTime | None = None
    session: PrepaidSessionOut | None = None


class RegistKeysIn(BaseModel):
    """Ephemeral Chiaki regist result — stored once so later leases skip re-register."""

    regist_key: str
    morning: str  # base64 or raw morning/rp_key


class HeartbeatResponse(BaseModel):
    lease_id: str
    status: str
    ends_at: UtcDateTime
    seconds_remaining: int


class SessionStatus(BaseModel):
    busy: bool
    active_lease_id: Optional[str] = None
    active_lease_ends_at: Optional[UtcDateTime] = None
    seconds_remaining: int = 0
    holder_username: Optional[str] = None


class ConsoleConfigIn(BaseModel):
    nickname: str = "PS5"
    host: str
    kind: str = "ps5"  # ps5 | ps4_pro
    target: int = 1000100
    rp_regist_key: str = ""
    rp_key: str = ""
    pin: str = ""
    account_id: str = ""
    default_lease_minutes: int = Field(default=60, ge=1, le=24 * 60)
    enabled: bool = True


class ConsoleConfigOut(BaseModel):
    id: int = 1
    nickname: str
    host: str
    kind: str = "ps5"
    target: int
    pin: str
    account_id: str = ""
    default_lease_minutes: int
    enabled: bool = True
    has_regist_key: bool
    has_rp_key: bool
    online: bool = False
    available: bool = False
    updated_at: datetime


class ExtendRequest(BaseModel):
    extra_minutes: int = Field(ge=1, le=24 * 60)


class SetRemainingRequest(BaseModel):
    """Absolute remaining minutes for an active or paused lease."""

    minutes: int = Field(ge=1, le=24 * 60)


class LeaseOut(BaseModel):
    lease_id: str
    device_id: str
    system_username: str
    device_label: str = ""  # PC hostname
    machine_id_short: str = ""
    status: str
    starts_at: datetime
    ends_at: datetime
    assigned_hostname: str
    seconds_remaining: int
    console_id: int | None = None
    console_nickname: str = ""
    console_kind: str = ""
    console_host: str = ""
    console_online: bool | None = None


class AdminLogin(BaseModel):
    password: str


class AuditOut(BaseModel):
    id: str
    action: str
    detail: str
    actor: str
    created_at: datetime


class TailscaleSettingsIn(BaseModel):
    """Blank auth/api key fields keep previously stored values. mock=None keeps previous/env."""

    tailscale_auth_key: str = ""
    tailscale_api_key: str = ""
    tailscale_tailnet: str = ""
    tailscale_tag: str = ""
    tailscale_mock: bool | None = None
    public_base_url: str = ""


class TailscaleSettingsOut(BaseModel):
    has_auth_key: bool
    has_api_key: bool
    tailscale_tailnet: str
    tailscale_tag: str
    tailscale_mock: bool
    public_base_url: str
    source: str  # "database" | "env" | "mixed"
    status: str  # "configured" | "mock" | "missing"
    mode: str = "auth_key"  # auth_key | api_mint | mock | missing
    updated_at: datetime | None = None
