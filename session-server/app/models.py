from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class LeaseStatus(str, enum.Enum):
    pending = "pending"
    active = "active"
    paused = "paused"
    ended = "ended"
    revoked = "revoked"
    expired = "expired"


class ConsoleKind(str, enum.Enum):
    ps5 = "ps5"
    ps4_pro = "ps4_pro"


class PrepaidOrderStatus(str, enum.Enum):
    open = "open"
    linked = "linked"
    consumed = "consumed"
    cancelled = "cancelled"
    expired = "expired"


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    system_username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # Stable per-PC fingerprint from client (hashed MAC / machine GUID) — one row per PC
    machine_id: Mapped[str] = mapped_column(String(128), default="", unique=False, index=True)
    label: Mapped[str] = mapped_column(String(128), default="")
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    leases: Mapped[list[Lease]] = relationship(back_populates="device")


class ConsoleConfig(Base):
    """One row per physical console (PS5 today; PS4 Pro later)."""

    __tablename__ = "console_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    nickname: Mapped[str] = mapped_column(String(128), default="PS5")
    host: Mapped[str] = mapped_column(String(255), default="")
    # ps5 | ps4_pro — drives Chiaki target defaults and capture behavior
    kind: Mapped[str] = mapped_column(String(32), default=ConsoleKind.ps5.value)
    target: Mapped[int] = mapped_column(Integer, default=1000100)  # CHIAKI_TARGET_PS5_1
    rp_regist_key: Mapped[str] = mapped_column(Text, default="")
    rp_key: Mapped[str] = mapped_column(Text, default="")  # morning / rp_key base64 or hex
    pin: Mapped[str] = mapped_column(String(16), default="")
    account_id: Mapped[str] = mapped_column(String(64), default="")  # Chiaki PSN account id (base64)
    default_lease_minutes: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Cached reachability (refreshed by background probe)
    last_online: Mapped[bool] = mapped_column(Boolean, default=False)
    last_ping_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_ping_method: Mapped[str] = mapped_column(String(64), default="")
    last_ping_rtt_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    leases: Mapped[list[Lease]] = relationship(back_populates="console")


class ServerSettings(Base):
    """Singleton row for admin-editable runtime settings (overrides .env when set)."""

    __tablename__ = "server_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    # Preferred: reusable/preauth client auth key handed to Chiaki (tskey-auth-…)
    tailscale_auth_key: Mapped[str] = mapped_column(Text, default="")
    # Optional: API token only if you want server-side device cleanup / minting
    tailscale_api_key: Mapped[str] = mapped_column(Text, default="")
    tailscale_tailnet: Mapped[str] = mapped_column(String(255), default="")
    tailscale_tag: Mapped[str] = mapped_column(String(128), default="")
    # None = inherit from env; True/False = force
    tailscale_mock: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    public_base_url: Mapped[str] = mapped_column(String(512), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Lease(Base):
    __tablename__ = "leases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id"), nullable=False)
    console_id: Mapped[int | None] = mapped_column(ForeignKey("console_config.id"), nullable=True)
    status: Mapped[LeaseStatus] = mapped_column(Enum(LeaseStatus), default=LeaseStatus.active)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Banked remaining time while status=paused (timer stops on disconnect).
    remaining_seconds: Mapped[int] = mapped_column(Integer, default=0)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_hostname: Mapped[str] = mapped_column(String(128), default="")
    tailscale_auth_key_id: Mapped[str] = mapped_column(String(128), default="")
    tailscale_node_id: Mapped[str] = mapped_column(String(128), default="")
    # GameVault prepaid order linked on Accept (nullable).
    prepaid_order_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("prepaid_orders.id"), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    device: Mapped[Device] = relationship(back_populates="leases")
    console: Mapped[ConsoleConfig | None] = relationship(back_populates="leases")
    prepaid_order: Mapped[PrepaidOrder | None] = relationship(
        back_populates="leases", foreign_keys=[prepaid_order_id]
    )


class PrepaidOrder(Base):
    """Prepaid CloudPS time purchased via GameVault (external_order_id = GameVault orders.id)."""

    __tablename__ = "prepaid_orders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    external_order_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    console_kind: Mapped[str] = mapped_column(String(32), nullable=False, default=ConsoleKind.ps5.value)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=PrepaidOrderStatus.open.value, index=True
    )
    customer_label: Mapped[str] = mapped_column(String(256), default="")
    redeem_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    lease_id: Mapped[str | None] = mapped_column(String(36), nullable=True, default=None)
    amount: Mapped[str] = mapped_column(String(64), default="")  # display-only
    currency: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    leases: Mapped[list[Lease]] = relationship(
        back_populates="prepaid_order", foreign_keys="Lease.prepaid_order_id"
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="")
    actor: Mapped[str] = mapped_column(String(64), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
