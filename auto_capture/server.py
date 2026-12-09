#!/usr/bin/env python3
"""HTTP wrapper around ActRemoteLink for the chiaki-ps5 stack.

Talks to PS5 payload loader (:9021) and agent (:31337) on the LAN.
Does NOT expose set-id / fake-signin (account-modification) endpoints.
"""
from __future__ import annotations

import asyncio
import os
import re
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict

from actremotelink_sender import (
    agent_command,
    ensure_agent,
    is_agent_online,
    send_elf_to_loader,
)

ROOT = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ps5_host: str = "192.168.1.21"
    loader_port: int = 9021
    agent_port: int = 31337
    agent_elf: str = str(ROOT / "actremotelink_agent.elf")
    pin_elf: str = str(ROOT / "actremotelink_pin_notify.elf")
    agent_wait_sec: float = 2.0
    listen_host: str = "0.0.0.0"
    listen_port: int = 18082


settings = Settings(
    ps5_host=os.getenv("PS5_HOST", "192.168.1.21"),
    loader_port=int(os.getenv("LOADER_PORT", "9021")),
    agent_port=int(os.getenv("AGENT_PORT", "31337")),
    listen_port=int(os.getenv("CAPTURE_PORT", "18082")),
)

app = FastAPI(title="chiaki-ps5-capture", version="1.0.0")

_pin_lock = threading.Lock()
_pin_job: dict[str, Any] = {
    "status": "idle",  # idle | running | ok | error
    "result": None,
    "error": None,
    "holding": False,  # True while pin_notify ELF keeps pairing window open
    "pairing": None,  # success | failed | expired | None
}


def _parse_kv_block(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line in ("OK", "END") or line.startswith("OK "):
            if line.startswith("OK "):
                out["ok"] = line[3:].strip()
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def _parse_user_line(line: str) -> dict[str, str]:
    # USER slot=3 current=1 user_id=... name="Soul_Reaper" ... b64=... id=0x...
    data: dict[str, str] = {}
    for m in re.finditer(r'(\w+)=("([^"]*)"|[^\s]+)', line):
        key = m.group(1)
        val = m.group(3) if m.group(3) is not None else m.group(2)
        data[key] = val
    return data


class HealthOut(BaseModel):
    ok: bool
    ps5_host: str
    loader_port: int
    agent_port: int
    agent_online: bool
    loader_reachable: bool | None = None


class CurrentOut(BaseModel):
    raw: str
    slot: int | None = None
    name: str = ""
    account_id_hex: str = ""
    account_id_base64: str = ""
    online_id: str = ""


class PreparePinOut(BaseModel):
    raw: str
    slot: int | None = None
    remoteplay_enable: int | None = None
    account_id_hex: str = ""
    account_id_base64: str = ""
    next_step: str = ""


class PinOut(BaseModel):
    status: str
    pin: str = ""
    pin_raw: str = ""
    slot: int | None = None
    account_id_hex: str = ""
    account_id_base64: str = ""
    timeout: int | None = None
    raw: str = ""
    error: str | None = None


class CaptureBundle(BaseModel):
    """Everything session-server needs from PS5 for Chiaki (except regist/morning keys)."""

    host: str
    agent_online: bool
    current: CurrentOut | None = None
    prepare_pin: PreparePinOut | None = None
    pin: PinOut | None = None


def _tcp_ok(host: str, port: int, timeout: float = 2.0) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@app.get("/health", response_model=HealthOut)
def health() -> HealthOut:
    agent = is_agent_online(settings.ps5_host, settings.agent_port)
    return HealthOut(
        ok=True,
        ps5_host=settings.ps5_host,
        loader_port=settings.loader_port,
        agent_port=settings.agent_port,
        agent_online=agent,
        loader_reachable=_tcp_ok(settings.ps5_host, settings.loader_port),
    )


@app.get("/reachability")
def reachability(host: str = Query(default="")) -> dict[str, Any]:
    """LAN reachability probe for session-server (host networking required)."""
    import time

    target = (host or settings.ps5_host or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="host required")
    ports = (9295, 987, 9302, settings.loader_port, settings.agent_port)
    for port in ports:
        start = time.perf_counter()
        if _tcp_ok(target, int(port), timeout=0.8):
            return {
                "ok": True,
                "host": target,
                "method": f"tcp:{port}",
                "rtt_ms": round((time.perf_counter() - start) * 1000.0, 1),
                "detail": "",
            }
    return {
        "ok": False,
        "host": target,
        "method": "tcp",
        "rtt_ms": None,
        "detail": "no probe ports open",
    }


@app.post("/v1/agent/start")
def agent_start() -> dict[str, Any]:
    try:
        if is_agent_online(settings.ps5_host, settings.agent_port):
            return {"ok": True, "message": "Agent is already online."}
        ensure_agent(
            settings.ps5_host,
            settings.loader_port,
            settings.agent_port,
            settings.agent_elf,
            settings.agent_wait_sec,
        )
        return {"ok": True, "message": "Agent online."}
    except SystemExit as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/v1/ps5/current", response_model=CurrentOut)
def ps5_current() -> CurrentOut:
    try:
        ensure_agent(
            settings.ps5_host,
            settings.loader_port,
            settings.agent_port,
            settings.agent_elf,
            settings.agent_wait_sec,
        )
        raw = agent_command(settings.ps5_host, settings.agent_port, "CURRENT")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    user = {}
    for line in raw.splitlines():
        if line.startswith("USER "):
            user = _parse_user_line(line)
            break
    return CurrentOut(
        raw=raw,
        slot=int(user["slot"]) if user.get("slot", "").isdigit() else None,
        name=user.get("name", ""),
        account_id_hex=user.get("id", ""),
        account_id_base64=user.get("b64", ""),
        online_id=user.get("online_id", ""),
    )


@app.get("/v1/ps5/users")
def ps5_users() -> dict[str, Any]:
    try:
        ensure_agent(
            settings.ps5_host,
            settings.loader_port,
            settings.agent_port,
            settings.agent_elf,
            settings.agent_wait_sec,
        )
        raw = agent_command(settings.ps5_host, settings.agent_port, "LIST")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    users = [_parse_user_line(line) for line in raw.splitlines() if line.startswith("USER ")]
    return {"raw": raw, "users": users}


@app.post("/v1/ps5/prepare-pin", response_model=PreparePinOut)
def ps5_prepare_pin() -> PreparePinOut:
    try:
        ensure_agent(
            settings.ps5_host,
            settings.loader_port,
            settings.agent_port,
            settings.agent_elf,
            settings.agent_wait_sec,
        )
        raw = agent_command(settings.ps5_host, settings.agent_port, "PREPARE_PIN")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    kv = _parse_kv_block(raw)
    return PreparePinOut(
        raw=raw,
        slot=int(kv["slot"]) if kv.get("slot", "").isdigit() else None,
        remoteplay_enable=int(kv["remoteplay_enable"]) if kv.get("remoteplay_enable", "").isdigit() else None,
        account_id_hex=kv.get("account_id_hex", ""),
        account_id_base64=kv.get("account_id_base64", ""),
        next_step=kv.get("next_step", ""),
    )


def _pin_out_from_raw(raw: str, *, holding: bool = False) -> PinOut:
    kv = _parse_kv_block(raw)
    pin_raw = kv.get("pin_raw") or re.sub(r"\s+", "", kv.get("pin", ""))
    ok = bool("OK PIN" in raw or kv.get("pin") or pin_raw)
    status = "ok"
    if holding and ok:
        status = "ok"  # PIN usable; pairing window still held open on PS5
    elif not ok:
        status = "error"
    return PinOut(
        status=status,
        pin=kv.get("pin", ""),
        pin_raw=pin_raw,
        slot=int(kv["slot"]) if kv.get("slot", "").isdigit() else None,
        account_id_hex=kv.get("account_id_hex", ""),
        account_id_base64=kv.get("account_id_base64", ""),
        timeout=int(kv["timeout"]) if kv.get("timeout", "").isdigit() else None,
        raw=raw,
        error=None if ok else "PIN payload did not return OK PIN",
    )


def _run_pin_job() -> None:
    """Load pin_notify.elf, publish PIN as soon as ready, keep window until pair/timeout."""
    global _pin_job
    with _pin_lock:
        if _pin_job["status"] == "running":
            return
        _pin_job = {
            "status": "running",
            "result": None,
            "error": None,
            "holding": False,
            "pairing": None,
        }
    try:
        # Optional prepare for consistent account fields
        try:
            ensure_agent(
                settings.ps5_host,
                settings.loader_port,
                settings.agent_port,
                settings.agent_elf,
                settings.agent_wait_sec,
            )
            agent_command(settings.ps5_host, settings.agent_port, "PREPARE_PIN")
        except Exception:
            pass

        def _on_pin_ready(partial_raw: str) -> None:
            result = _pin_out_from_raw(partial_raw, holding=True)
            with _pin_lock:
                _pin_job["result"] = result.model_dump()
                _pin_job["error"] = result.error
                _pin_job["holding"] = True
                # Surface PIN to waiters immediately; loader socket stays open.
                _pin_job["status"] = "ok" if result.status == "ok" else "error"

        raw = send_elf_to_loader(
            settings.ps5_host,
            settings.loader_port,
            settings.pin_elf,
            max_seconds=330,
            wait_for_pairing=True,
            on_pin_ready=_on_pin_ready,
        )
        result = _pin_out_from_raw(raw, holding=False)
        pairing = None
        if "PAIRING SUCCESS" in raw:
            pairing = "success"
        elif "PAIRING FAILED" in raw:
            pairing = "failed"
        elif "Pairing expired" in raw:
            pairing = "expired"
        with _pin_lock:
            _pin_job = {
                "status": "ok" if result.status == "ok" else "error",
                "result": result.model_dump(),
                "error": result.error,
                "holding": False,
                "pairing": pairing,
            }
    except Exception as exc:
        with _pin_lock:
            _pin_job = {
                "status": "error",
                "result": None,
                "error": str(exc),
                "holding": False,
                "pairing": None,
            }


@app.post("/v1/ps5/pin", response_model=PinOut)
def ps5_pin_start() -> PinOut:
    """Start PIN capture (async). Poll GET /v1/ps5/pin until status is ok|error."""
    with _pin_lock:
        if _pin_job["status"] == "running":
            return PinOut(status="running", raw="", error=None)
    t = threading.Thread(target=_run_pin_job, daemon=True)
    t.start()
    return PinOut(status="running")


@app.get("/v1/ps5/pin", response_model=PinOut)
def ps5_pin_status() -> PinOut:
    with _pin_lock:
        status = _pin_job["status"]
        result = _pin_job.get("result")
        error = _pin_job.get("error")
    if result:
        return PinOut(**result)
    return PinOut(status=status, error=error)


@app.post("/v1/ps5/pin/wait", response_model=PinOut)
async def ps5_pin_wait(
    timeout_sec: int = Query(default=340, ge=5, le=400),
    reuse_ok: bool = Query(default=False),
) -> PinOut:
    """Start PIN job if idle and wait until PIN is available (or timeout).

    The pin_notify ELF keeps the PS5 pairing window open after PIN is published
    so Chiaki ephemeral regist (UDP SRC3) can succeed.

    reuse_ok=true only reuses a PIN while the pairing window is still held
    (``holding``); otherwise a fresh ELF is started. Default is false so Accept
    always opens a live window.
    """
    try:
        if reuse_ok:
            with _pin_lock:
                holding = bool(_pin_job.get("holding"))
                status = _pin_job.get("status")
                result = _pin_job.get("result")
            if holding and status == "ok" and result and (result.get("pin_raw") or result.get("pin")):
                return PinOut(**result)

        with _pin_lock:
            already_running = _pin_job.get("status") == "running" or bool(_pin_job.get("holding"))
        if not already_running:
            # Force a fresh job even if previous status was ok/error.
            with _pin_lock:
                _pin_job.clear()
                _pin_job.update(
                    {
                        "status": "idle",
                        "result": None,
                        "error": None,
                        "holding": False,
                        "pairing": None,
                    }
                )
            ps5_pin_start()
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout_sec
        while loop.time() < deadline:
            out = ps5_pin_status()
            if out.status in ("ok", "error"):
                return out
            await asyncio.sleep(0.5)
        raise HTTPException(status_code=504, detail="PIN capture timed out")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"pin wait failed: {exc}") from exc


@app.post("/v1/capture/bundle", response_model=CaptureBundle)
async def capture_bundle(include_pin: bool = True) -> CaptureBundle:
    """Operator/session-server helper: start agent, read current user, optionally generate PIN."""
    try:
        agent_start()
        current = ps5_current()
        prepare = ps5_prepare_pin()
        pin = None
        if include_pin:
            # Fresh PIN with live pairing hold (do not reuse a closed window).
            pin = await ps5_pin_wait(reuse_ok=False)
            if pin.status == "error":
                raise HTTPException(status_code=502, detail=pin.error or "PIN capture failed")
        return CaptureBundle(
            host=settings.ps5_host,
            agent_online=True,
            current=current,
            prepare_pin=prepare,
            pin=pin,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
