from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class DeviceRegisterResponse(BaseModel):
    device_id: str
    token: str
    system_username: str


class DeviceInfo(BaseModel):
    device_id: str
    system_username: str
    label: str
    revoked: bool
    created_at: datetime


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
    ends_at: datetime
    heartbeat_interval_sec: int
    system_username: str
    ps5: Ps5Payload
    tailscale: TailscalePayload


class SessionBusy(BaseModel):
    busy: bool = True
    active_lease_id: str
    active_lease_ends_at: datetime
    seconds_remaining: int
    holder_username: str


class HeartbeatResponse(BaseModel):
    lease_id: str
    status: str
    ends_at: datetime
    seconds_remaining: int


class SessionStatus(BaseModel):
    busy: bool
    active_lease_id: Optional[str] = None
    active_lease_ends_at: Optional[datetime] = None
    seconds_remaining: int = 0
    holder_username: Optional[str] = None


class ConsoleConfigIn(BaseModel):
    nickname: str = "PS5"
    host: str
    target: int = 1000100
    rp_regist_key: str
    rp_key: str
    pin: str = ""
    default_lease_minutes: int = Field(default=60, ge=1, le=24 * 60)


class ConsoleConfigOut(BaseModel):
    nickname: str
    host: str
    target: int
    pin: str
    account_id: str = ""
    default_lease_minutes: int
    has_regist_key: bool
    has_rp_key: bool
    updated_at: datetime


class ExtendRequest(BaseModel):
    extra_minutes: int = Field(ge=1, le=24 * 60)


class LeaseOut(BaseModel):
    lease_id: str
    device_id: str
    system_username: str
    status: str
    starts_at: datetime
    ends_at: datetime
    assigned_hostname: str
    seconds_remaining: int


class AdminLogin(BaseModel):
    password: str


class AuditOut(BaseModel):
    id: str
    action: str
    detail: str
    actor: str
    created_at: datetime


class TailscaleSettingsIn(BaseModel):
    """Blank api_key keeps the previously stored value. mock=None keeps previous/env."""

    tailscale_api_key: str = ""
    tailscale_tailnet: str = ""
    tailscale_tag: str = ""
    tailscale_mock: bool | None = None
    public_base_url: str = ""


class TailscaleSettingsOut(BaseModel):
    has_api_key: bool
    tailscale_tailnet: str
    tailscale_tag: str
    tailscale_mock: bool
    public_base_url: str
    source: str  # "database" | "env" | "mixed"
    status: str  # "configured" | "mock" | "missing"
    updated_at: datetime | None = None
