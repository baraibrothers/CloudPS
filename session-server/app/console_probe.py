"""Reachability checks for PlayStation consoles on the LAN."""
from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

# Ports commonly open when a PS console is awake / Remote Play capable.
_PROBE_PORTS = (9295, 987, 9302, 9021)


@dataclass
class ProbeResult:
    online: bool
    method: str = ""
    rtt_ms: float | None = None
    detail: str = ""


def _tcp_probe(host: str, port: int, timeout: float = 0.8) -> ProbeResult:
    start = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            rtt = (time.perf_counter() - start) * 1000.0
            return ProbeResult(online=True, method=f"tcp:{port}", rtt_ms=round(rtt, 1))
    except OSError as exc:
        return ProbeResult(online=False, method=f"tcp:{port}", detail=str(exc))


def probe_host_direct(host: str) -> ProbeResult:
    host = (host or "").strip()
    if not host:
        return ProbeResult(online=False, method="none", detail="empty host")
    last = ProbeResult(online=False, method="tcp", detail="no ports open")
    for port in _PROBE_PORTS:
        result = _tcp_probe(host, port)
        if result.online:
            return result
        last = result
    return last


def probe_host_via_capture(capture_base: str, host: str, timeout: float = 3.0) -> ProbeResult | None:
    """Ask host-networked ps5-capture to probe (works when session-server is bridged)."""
    base = (capture_base or "").rstrip("/")
    if not base or not host:
        return None
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{base}/reachability", params={"host": host})
            if resp.status_code >= 400:
                return None
            data = resp.json()
            return ProbeResult(
                online=bool(data.get("ok")),
                method=str(data.get("method") or "capture"),
                rtt_ms=data.get("rtt_ms"),
                detail=str(data.get("detail") or ""),
            )
    except Exception as exc:
        logger.debug("capture reachability failed: %s", exc)
        return None


def probe_console_host(host: str, capture_url: str = "") -> ProbeResult:
    via = probe_host_via_capture(capture_url, host)
    if via is not None:
        return via
    return probe_host_direct(host)
