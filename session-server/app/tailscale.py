from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import uuid4

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass
class AuthKeyResult:
    key: str
    key_id: str


@dataclass
class EffectiveTailscaleConfig:
    api_key: str
    tailnet: str
    tag: str
    mock: bool
    public_base_url: str = ""

    @classmethod
    def from_env_settings(cls, settings: Settings) -> EffectiveTailscaleConfig:
        return cls(
            api_key=settings.tailscale_api_key or "",
            tailnet=settings.tailscale_tailnet or "-",
            tag=settings.tailscale_tag or "tag:chiaki-session",
            mock=bool(settings.tailscale_mock),
            public_base_url=settings.public_base_url or "",
        )


class TailscaleClient:
    """Tailscale control-plane client. Mock mode used in tests / when no API key."""

    def __init__(self, settings: Settings, effective: EffectiveTailscaleConfig | None = None):
        self.settings = settings
        self.effective = effective or EffectiveTailscaleConfig.from_env_settings(settings)
        self._mock_keys: dict[str, str] = {}
        self._mock_nodes: dict[str, str] = {}

    @property
    def mock(self) -> bool:
        return self.effective.mock or not self.effective.api_key

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.effective.api_key}",
            "Content-Type": "application/json",
        }

    def _base(self) -> str:
        tailnet = self.effective.tailnet
        return f"https://api.tailscale.com/api/v2/tailnet/{tailnet}"

    async def create_auth_key(
        self,
        *,
        hostname: str,
        expires_at: datetime,
        description: str = "chiaki-session",
    ) -> AuthKeyResult:
        if self.mock:
            key_id = f"mock-{uuid4().hex[:12]}"
            key = f"tskey-auth-mock-{uuid4().hex}"
            self._mock_keys[key_id] = key
            self._mock_nodes[hostname] = key_id
            logger.info("Mock Tailscale auth key created id=%s hostname=%s", key_id, hostname)
            return AuthKeyResult(key=key, key_id=key_id)

        # Expiry as RFC3339; capabilities for reusable=false, ephemeral=true, tags
        expiry = expires_at.astimezone(timezone.utc) + timedelta(minutes=5)
        payload = {
            "capabilities": {
                "devices": {
                    "create": {
                        "reusable": False,
                        "ephemeral": True,
                        "preauthorized": True,
                        "tags": [self.effective.tag],
                    }
                }
            },
            "expirySeconds": max(60, int((expiry - datetime.now(timezone.utc)).total_seconds())),
            "description": description[:100],
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{self._base()}/keys", headers=self._headers(), json=payload)
            resp.raise_for_status()
            data = resp.json()
            return AuthKeyResult(key=data["key"], key_id=data.get("id", ""))

    async def revoke_auth_key(self, key_id: str) -> None:
        if not key_id:
            return
        if self.mock:
            self._mock_keys.pop(key_id, None)
            logger.info("Mock Tailscale auth key revoked id=%s", key_id)
            return
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.delete(f"{self._base()}/keys/{key_id}", headers=self._headers())
            if resp.status_code not in (200, 204, 404):
                resp.raise_for_status()

    async def delete_device_by_hostname(self, hostname: str) -> Optional[str]:
        if not hostname:
            return None
        if self.mock:
            key_id = self._mock_nodes.pop(hostname, None)
            logger.info("Mock Tailscale node deleted hostname=%s", hostname)
            return key_id

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{self._base()}/devices", headers=self._headers())
            resp.raise_for_status()
            devices = resp.json().get("devices", [])
            for device in devices:
                name = device.get("hostname") or device.get("name") or ""
                if name == hostname or name.startswith(hostname + "."):
                    device_id = device.get("id") or device.get("nodeId")
                    if device_id:
                        del_resp = await client.delete(
                            f"https://api.tailscale.com/api/v2/device/{device_id}",
                            headers=self._headers(),
                        )
                        if del_resp.status_code not in (200, 204, 404):
                            del_resp.raise_for_status()
                        return device_id
        return None
