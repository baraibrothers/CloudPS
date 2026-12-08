from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from uuid import uuid4

from app.config import Settings

logger = logging.getLogger(__name__)

STATIC_AUTH_KEY_ID = "static-auth-key"


@dataclass
class AuthKeyResult:
    key: str
    key_id: str


@dataclass
class EffectiveTailscaleConfig:
    auth_key: str
    api_key: str
    tailnet: str
    tag: str
    mock: bool
    public_base_url: str = ""

    @classmethod
    def from_env_settings(cls, settings: Settings) -> EffectiveTailscaleConfig:
        return cls(
            auth_key=getattr(settings, "tailscale_auth_key", "") or "",
            api_key=settings.tailscale_api_key or "",
            tailnet=settings.tailscale_tailnet or "-",
            tag=settings.tailscale_tag or "tag:cloudps-session",
            mock=bool(settings.tailscale_mock),
            public_base_url=settings.public_base_url or "",
        )


def _looks_like_auth_key(value: str) -> bool:
    v = (value or "").strip()
    return v.startswith("tskey-auth-") and not v.startswith("tskey-auth-mock-")


class TailscaleClient:
    """Hands Chiaki a stored Tailscale **auth key** (`tskey-auth-…`).

    Chiaki never uses an API token. Admin pastes one reusable/preauthorized auth key;
    every lease grant returns that same key for `tailscale up --auth-key=…`.
    """

    def __init__(self, settings: Settings, effective: EffectiveTailscaleConfig | None = None):
        self.settings = settings
        self.effective = effective or EffectiveTailscaleConfig.from_env_settings(settings)
        self._mock_keys: dict[str, str] = {}
        self._mock_nodes: dict[str, str] = {}

    @property
    def mock(self) -> bool:
        if self.effective.mock:
            return True
        if _looks_like_auth_key(self.effective.auth_key):
            return False
        return True

    async def create_auth_key(
        self,
        *,
        hostname: str,
        expires_at: datetime,
        description: str = "cloudps-session",
    ) -> AuthKeyResult:
        del expires_at, description  # static auth key has its own Tailscale expiry
        if self.effective.mock:
            key_id = f"mock-{uuid4().hex[:12]}"
            key = f"tskey-auth-mock-{uuid4().hex}"
            self._mock_keys[key_id] = key
            self._mock_nodes[hostname] = key_id
            logger.info("Mock Tailscale auth key created id=%s hostname=%s", key_id, hostname)
            return AuthKeyResult(key=key, key_id=key_id)

        static = (self.effective.auth_key or "").strip()
        if _looks_like_auth_key(static):
            self._mock_nodes[hostname] = STATIC_AUTH_KEY_ID
            logger.info("Handing stored Tailscale auth key to Chiaki hostname=%s", hostname)
            return AuthKeyResult(key=static, key_id=STATIC_AUTH_KEY_ID)

        if static.startswith("tskey-api-") or (self.effective.api_key or "").startswith("tskey-api-"):
            raise RuntimeError(
                "Chiaki joins with an auth key (tskey-auth-…), not an API token (tskey-api-…). "
                "Paste a reusable + preauthorized auth key in the admin dashboard."
            )

        raise RuntimeError(
            "No Tailscale auth key configured. Paste a tskey-auth-… key in the admin dashboard "
            "(reusable + ephemeral + preauthorized recommended)."
        )

    async def revoke_auth_key(self, key_id: str) -> None:
        # Shared auth key is not revoked per lease.
        if not key_id or key_id == STATIC_AUTH_KEY_ID:
            return
        if self.mock or key_id.startswith("mock-"):
            self._mock_keys.pop(key_id, None)
            logger.info("Mock Tailscale auth key revoked id=%s", key_id)

    async def delete_device_by_hostname(self, hostname: str) -> Optional[str]:
        # No API cleanup — Chiaki logout/down handles leaving the tailnet.
        if hostname:
            self._mock_nodes.pop(hostname, None)
        return None
