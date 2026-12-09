from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.config import Settings


class CaptureError(RuntimeError):
    pass


async def capture_health(settings: Settings) -> dict[str, Any]:
    if not settings.capture_url:
        raise CaptureError("CAPTURE_URL not configured")
    url = settings.capture_url.rstrip("/") + "/health"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(url)
            r.raise_for_status()
            return r.json()
    except httpx.HTTPError as exc:
        raise CaptureError(str(exc)) from exc


async def _stepwise_bundle(client: httpx.AsyncClient, base: str, include_pin: bool) -> dict[str, Any]:
    """Fallback when /v1/capture/bundle fails (proxy timeout / older capture build)."""
    start = await client.post(f"{base}/v1/agent/start")
    if start.status_code >= 400:
        raise CaptureError(start.text)

    current = await client.get(f"{base}/v1/ps5/current")
    if current.status_code >= 400:
        raise CaptureError(current.text)

    prepare = await client.post(f"{base}/v1/ps5/prepare-pin")
    if prepare.status_code >= 400:
        raise CaptureError(prepare.text)

    pin: dict[str, Any] | None = None
    if include_pin:
        # Prefer wait endpoint; fall back to start + poll GET.
        wait = await client.post(
            f"{base}/v1/ps5/pin/wait",
            # Fresh PIN + keep pairing window open for Chiaki UDP regist.
            params={"timeout_sec": 120, "reuse_ok": "false"},
            timeout=httpx.Timeout(130.0, connect=10.0),
        )
        if wait.status_code < 400:
            pin = wait.json()
        else:
            await client.post(f"{base}/v1/ps5/pin")
            deadline = asyncio.get_event_loop().time() + 120
            while asyncio.get_event_loop().time() < deadline:
                st = await client.get(f"{base}/v1/ps5/pin")
                if st.status_code >= 400:
                    raise CaptureError(st.text)
                body = st.json()
                if body.get("status") in ("ok", "error"):
                    pin = body
                    break
                await asyncio.sleep(1.0)
            if pin is None:
                raise CaptureError("PIN capture timed out (stepwise)")

        if not pin or pin.get("status") == "error":
            raise CaptureError((pin or {}).get("error") or "PIN capture failed")

    host = ""
    # Prefer host from health if present later; caller merges settings.ps5_lan_host.
    return {
        "host": host,
        "agent_online": True,
        "current": current.json(),
        "prepare_pin": prepare.json(),
        "pin": pin,
    }


async def capture_bundle(settings: Settings, include_pin: bool = True) -> dict[str, Any]:
    """Pull current user (+ optional PIN) from ps5-capture service."""
    if not settings.capture_url:
        raise CaptureError("CAPTURE_URL not configured")
    base = settings.capture_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(360.0, connect=10.0)) as client:
            r = await client.post(
                f"{base}/v1/capture/bundle",
                params={"include_pin": str(include_pin).lower()},
            )
            if r.status_code < 400:
                data = r.json()
                if not data.get("host") and settings.ps5_lan_host:
                    data["host"] = settings.ps5_lan_host
                return data

            # Bundle endpoint failed — try stepwise (works even when proxy kills long PIN waits).
            try:
                data = await _stepwise_bundle(client, base, include_pin)
            except CaptureError:
                raise CaptureError(r.text or f"capture bundle HTTP {r.status_code}") from None
            if not data.get("host"):
                data["host"] = settings.ps5_lan_host or ""
            return data
    except CaptureError:
        raise
    except httpx.HTTPError as exc:
        # Last chance: stepwise with a fresh client
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=10.0)) as client:
                data = await _stepwise_bundle(client, base, include_pin)
                if not data.get("host"):
                    data["host"] = settings.ps5_lan_host or ""
                return data
        except Exception:
            raise CaptureError(str(exc)) from exc
