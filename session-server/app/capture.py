from __future__ import annotations

from typing import Any

import httpx

from app.config import Settings


class CaptureError(RuntimeError):
    pass


async def capture_health(settings: Settings) -> dict[str, Any]:
    url = settings.capture_url.rstrip("/") + "/health"
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()


async def capture_bundle(settings: Settings, include_pin: bool = True) -> dict[str, Any]:
    """Pull current user (+ optional PIN) from ps5-capture service."""
    if not settings.capture_url:
        raise CaptureError("CAPTURE_URL not configured")
    base = settings.capture_url.rstrip("/")
    async with httpx.AsyncClient(timeout=httpx.Timeout(360.0, connect=10.0)) as client:
        r = await client.post(f"{base}/v1/capture/bundle", params={"include_pin": str(include_pin).lower()})
        if r.status_code >= 400:
            raise CaptureError(r.text)
        return r.json()


async def capture_current(settings: Settings) -> dict[str, Any]:
    if not settings.capture_url:
        raise CaptureError("CAPTURE_URL not configured")
    base = settings.capture_url.rstrip("/")
    async with httpx.AsyncClient(timeout=30.0) as client:
        await client.post(f"{base}/v1/agent/start")
        r = await client.get(f"{base}/v1/ps5/current")
        if r.status_code >= 400:
            raise CaptureError(r.text)
        return r.json()
