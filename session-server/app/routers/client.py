from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.deps import get_current_device, get_tailscale
from app.models import Device, Lease, LeaseStatus
from app.schemas import (
    DeviceRegisterResponse,
    HeartbeatResponse,
    Ps5Payload,
    RegistKeysIn,
    SessionBusy,
    SessionGranted,
    SessionPending,
    SessionStatus,
    TailscalePayload,
)
from app.services import (
    BusyError,
    ConfigError,
    NoConsoleAvailableError,
    NotFoundError,
    abandon_pending_lease,
    audit,
    blocking_lease,
    end_lease,
    get_or_create_console,
    heartbeat_lease,
    pause_lease,
    paused_hold_remaining,
    pick_available_console,
    register_device,
    request_session,
    seconds_remaining,
    stash_auth_key,
    take_auth_key,
)
from app.models import ConsoleConfig
from app.tailscale import TailscaleClient

router = APIRouter(prefix="/v1", tags=["client"])


class RegisterBody(BaseModel):
    label: str = ""
    machine_id: str = ""  # stable per-PC id (hashed MAC / machine GUID)


def _granted_payload(lease: Lease, device: Device, console, settings: Settings, auth_key: str) -> SessionGranted:
    # Managed PS5: never reuse stored regist/morning. Those keys go stale after a
    # disconnect and cause session request failures (e.g. 0x80108b13). CloudPS
    # ephemeral-registers each lease with the fresh PIN from capture.
    kind = (getattr(console, "kind", None) or "ps5").lower()
    if kind == "ps5":
        regist_key = ""
        morning = ""
    else:
        regist_key = console.rp_regist_key or ""
        morning = console.rp_key or ""
    return SessionGranted(
        lease_id=lease.id,
        ends_at=lease.ends_at,
        heartbeat_interval_sec=settings.heartbeat_interval_sec,
        system_username=device.system_username,
        ps5=Ps5Payload(
            host=console.host,
            nickname=console.nickname,
            target=console.target,
            regist_key=regist_key,
            morning=morning,
            pin=console.pin or "",
            account_id=getattr(console, "account_id", "") or "",
        ),
        tailscale=TailscalePayload(auth_key=auth_key, hostname=lease.assigned_hostname),
    )


@router.post("/devices/register", response_model=DeviceRegisterResponse)
def devices_register(body: RegisterBody, db: Session = Depends(get_db)) -> DeviceRegisterResponse:
    device, token = register_device(db, label=body.label, machine_id=body.machine_id)
    return DeviceRegisterResponse(
        device_id=device.id,
        token=token,
        system_username=device.system_username,
    )


@router.get("/sessions/status", response_model=SessionStatus)
def sessions_status(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> SessionStatus:
    # Not busy if at least one console could take a new session.
    try:
        pick_available_console(db, settings, refresh=False)
        return SessionStatus(busy=False)
    except NoConsoleAvailableError:
        pass
    lease = blocking_lease(db)
    if not lease:
        return SessionStatus(busy=False)
    holder = db.get(Device, lease.device_id)
    if lease.status == LeaseStatus.active:
        remaining = seconds_remaining(lease.ends_at)
    else:
        # Paused-but-held: report how long the console stays reserved for the pausing customer.
        remaining = paused_hold_remaining(lease)
    return SessionStatus(
        busy=True,
        active_lease_id=lease.id,
        active_lease_ends_at=lease.ends_at,
        seconds_remaining=remaining,
        holder_username=holder.system_username if holder else None,
    )


@router.post("/sessions/request")
async def sessions_request(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ts: TailscaleClient = Depends(get_tailscale),
    device: Device = Depends(get_current_device),
):
    """Request a session. Creates a *pending* lease until admin approves.

    On approve the server captures PIN and mints a Tailscale auth key; the client
    polls this endpoint and receives the full grant (200) once approved.
    """
    try:
        lease = await request_session(db, settings, ts, device)
    except BusyError as exc:
        remaining = (
            seconds_remaining(exc.lease.ends_at)
            if exc.lease.status == LeaseStatus.active
            else paused_hold_remaining(exc.lease)
        )
        body = SessionBusy(
            active_lease_id=exc.lease.id,
            active_lease_ends_at=exc.lease.ends_at,
            seconds_remaining=remaining,
            holder_username=exc.holder_username,
        )
        return JSONResponse(status_code=409, content=body.model_dump(mode="json"))
    except NoConsoleAvailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    if lease.status == LeaseStatus.pending:
        cons = db.get(ConsoleConfig, lease.console_id) if lease.console_id else None
        nick = cons.nickname if cons else ""
        banked = int(lease.remaining_seconds or 0)
        is_resume = banked > 0
        if is_resume:
            h, rem = divmod(banked, 3600)
            m, sec = divmod(rem, 60)
            hms_parts = []
            if h:
                hms_parts.append(f"{h} hr")
            if m or h:
                hms_parts.append(f"{m} min")
            hms_parts.append(f"{sec} sec")
            hms = " ".join(hms_parts)
            msg = (
                f"Resume requested — {hms} left. Waiting for admin to Accept "
                f"(console {nick})"
                if nick
                else f"Resume requested — {hms} left. Waiting for admin to Accept"
            )
        elif nick:
            msg = f"Console {nick} reserved — waiting for admin to set minutes and Accept"
        else:
            msg = "Waiting for admin approval — open the dashboard to accept and set minutes"
        pending = SessionPending(
            lease_id=lease.id,
            requested_at=lease.created_at or lease.starts_at,
            system_username=device.system_username,
            device_label=(device.label or "").strip(),
            message=msg,
            console_id=lease.console_id,
            console_nickname=nick,
            console_kind=(cons.kind if cons else "") or "",
            console_host=(cons.host if cons else "") or "",
            seconds_remaining=banked,
            resume=is_resume,
        )
        return JSONResponse(status_code=202, content=pending.model_dump(mode="json"))

    # Active lease for this device — deliver grant (auth key from stash or stored key).
    console = db.get(ConsoleConfig, lease.console_id) if lease.console_id else None
    if not console:
        console = get_or_create_console(db, settings)
    kind = (getattr(console, "kind", None) or "ps5").lower()
    has_regist_inputs = bool(console.host and console.account_id and console.pin)
    has_stream_keys = bool(console.host and console.rp_regist_key and console.rp_key)
    # PS5 managed path always ephemeral-regists — require PIN inputs, not stale keys.
    if kind == "ps5":
        if not has_regist_inputs:
            raise HTTPException(
                status_code=503,
                detail="console not configured — need Host + PSN Account-ID + Remote Play PIN",
            )
    elif not (has_stream_keys or has_regist_inputs):
        raise HTTPException(
            status_code=503,
            detail=(
                "console not configured — need Host + PSN Account-ID + Remote Play PIN "
                "or saved regist/morning"
            ),
        )

    auth_key = getattr(lease, "_auth_key_plaintext", None) or take_auth_key(lease.id)
    if not auth_key:
        auth = await ts.create_auth_key(
            hostname=lease.assigned_hostname,
            expires_at=lease.ends_at,
            description=f"reclaim-{device.system_username}",
        )
        lease.tailscale_auth_key_id = auth.key_id
        db.commit()
        auth_key = auth.key
        stash_auth_key(lease.id, auth_key)
        # Deliver once — pop so we do not keep plaintext longer than needed.
        take_auth_key(lease.id)

    return _granted_payload(lease, device, console, settings, auth_key)


@router.post("/sessions/{lease_id}/regist-keys")
def sessions_regist_keys(
    lease_id: str,
    body: RegistKeysIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    device: Device = Depends(get_current_device),
):
    """Client finished ephemeral PS5 regist — store keys for this lease (diagnostics).

    Keys are cleared when the lease ends and are never reused on the next grant.
    """
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    if lease.status != LeaseStatus.active:
        raise HTTPException(status_code=409, detail="lease not active")

    console = get_or_create_console(db, settings)
    regist = (body.regist_key or "").strip()
    morning = (body.morning or "").strip()
    if not regist or not morning:
        raise HTTPException(status_code=400, detail="regist_key and morning required")

    console.rp_regist_key = regist
    console.rp_key = morning
    audit(
        db,
        "console_regist_from_client",
        f"lease={lease_id} device={device.system_username}",
        actor=device.system_username,
    )
    db.commit()
    return {"ok": True, "stored": True}


@router.post("/sessions/{lease_id}/heartbeat", response_model=HeartbeatResponse)
def sessions_heartbeat(
    lease_id: str,
    db: Session = Depends(get_db),
    device: Device = Depends(get_current_device),
):
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    try:
        lease = heartbeat_lease(db, lease)
    except NotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return HeartbeatResponse(
        lease_id=lease.id,
        status=lease.status.value,
        ends_at=lease.ends_at,
        seconds_remaining=seconds_remaining(lease.ends_at),
    )


@router.post("/sessions/{lease_id}/pause")
async def sessions_pause(
    lease_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
    device: Device = Depends(get_current_device),
):
    """Client disconnect with time left — bank remaining seconds for later resume."""
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    if lease.status == LeaseStatus.paused:
        return {
            "ok": True,
            "lease_id": lease_id,
            "status": lease.status.value,
            "remaining_seconds": int(lease.remaining_seconds or 0),
        }
    # Waiting for Accept then closed CloudPS — drop Needs attention; keep banked time.
    if lease.status == LeaseStatus.pending:
        await abandon_pending_lease(db, lease, actor=device.system_username)
        return {
            "ok": True,
            "lease_id": lease_id,
            "status": lease.status.value,
            "remaining_seconds": int(lease.remaining_seconds or 0),
        }
    if lease.status != LeaseStatus.active:
        raise HTTPException(status_code=409, detail="lease not active")
    await pause_lease(db, ts, lease, actor=device.system_username)
    return {
        "ok": True,
        "lease_id": lease_id,
        "status": lease.status.value,
        "remaining_seconds": int(lease.remaining_seconds or 0),
    }


@router.post("/sessions/{lease_id}/abandon")
async def sessions_abandon(
    lease_id: str,
    db: Session = Depends(get_db),
    device: Device = Depends(get_current_device),
):
    """Explicit: leave the Accept queue (CloudPS closed). Banked time stays paused."""
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    if lease.status == LeaseStatus.paused:
        return {
            "ok": True,
            "lease_id": lease_id,
            "status": lease.status.value,
            "remaining_seconds": int(lease.remaining_seconds or 0),
        }
    if lease.status != LeaseStatus.pending:
        raise HTTPException(status_code=409, detail="lease is not pending")
    await abandon_pending_lease(db, lease, actor=device.system_username)
    return {
        "ok": True,
        "lease_id": lease_id,
        "status": lease.status.value,
        "remaining_seconds": int(lease.remaining_seconds or 0),
    }


@router.post("/sessions/{lease_id}/end")
async def sessions_end(
    lease_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
    device: Device = Depends(get_current_device),
):
    """Fully end the lease (time used up or explicit end). Does not bank remaining time."""
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    await end_lease(db, ts, lease, actor=device.system_username)
    return {"ok": True, "lease_id": lease_id, "status": lease.status.value}
