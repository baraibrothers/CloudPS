from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.deps import get_current_device, get_tailscale
from app.models import Device, Lease
from app.schemas import (
    DeviceRegisterResponse,
    HeartbeatResponse,
    Ps5Payload,
    SessionBusy,
    SessionGranted,
    SessionStatus,
    TailscalePayload,
)
from app.services import (
    BusyError,
    ConfigError,
    NotFoundError,
    active_lease,
    end_lease,
    get_or_create_console,
    heartbeat_lease,
    register_device,
    request_session,
    seconds_remaining,
)
from app.tailscale import TailscaleClient

router = APIRouter(prefix="/v1", tags=["client"])


class RegisterBody(BaseModel):
    label: str = ""


def _granted_payload(lease: Lease, device: Device, console, settings: Settings, auth_key: str) -> SessionGranted:
    return SessionGranted(
        lease_id=lease.id,
        ends_at=lease.ends_at,
        heartbeat_interval_sec=settings.heartbeat_interval_sec,
        system_username=device.system_username,
        ps5=Ps5Payload(
            host=console.host,
            nickname=console.nickname,
            target=console.target,
            regist_key=console.rp_regist_key,
            morning=console.rp_key,
            pin=console.pin or "",
            account_id=getattr(console, "account_id", "") or "",
        ),
        tailscale=TailscalePayload(auth_key=auth_key, hostname=lease.assigned_hostname),
    )


@router.post("/devices/register", response_model=DeviceRegisterResponse)
def devices_register(body: RegisterBody, db: Session = Depends(get_db)) -> DeviceRegisterResponse:
    device, token = register_device(db, label=body.label)
    return DeviceRegisterResponse(
        device_id=device.id,
        token=token,
        system_username=device.system_username,
    )


@router.get("/sessions/status", response_model=SessionStatus)
def sessions_status(db: Session = Depends(get_db)) -> SessionStatus:
    lease = active_lease(db)
    if not lease:
        return SessionStatus(busy=False)
    holder = db.get(Device, lease.device_id)
    return SessionStatus(
        busy=True,
        active_lease_id=lease.id,
        active_lease_ends_at=lease.ends_at,
        seconds_remaining=seconds_remaining(lease.ends_at),
        holder_username=holder.system_username if holder else None,
    )


@router.post("/sessions/request")
async def sessions_request(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ts: TailscaleClient = Depends(get_tailscale),
    device: Device = Depends(get_current_device),
):
    console = get_or_create_console(db, settings)
    try:
        lease = await request_session(db, settings, ts, device)
    except BusyError as exc:
        body = SessionBusy(
            active_lease_id=exc.lease.id,
            active_lease_ends_at=exc.lease.ends_at,
            seconds_remaining=seconds_remaining(exc.lease.ends_at),
            holder_username=exc.holder_username,
        )
        return JSONResponse(status_code=409, content=body.model_dump(mode="json"))
    except ConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    auth_key = getattr(lease, "_auth_key_plaintext", None)
    if not auth_key:
        # Reclaiming existing lease for same device — do not re-issue secrets without new key.
        # Create a fresh key for reconnect.
        auth = await ts.create_auth_key(
            hostname=lease.assigned_hostname,
            expires_at=lease.ends_at,
            description=f"reclaim-{device.system_username}",
        )
        lease.tailscale_auth_key_id = auth.key_id
        db.commit()
        auth_key = auth.key

    return _granted_payload(lease, device, console, settings, auth_key)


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


@router.post("/sessions/{lease_id}/end")
async def sessions_end(
    lease_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
    device: Device = Depends(get_current_device),
):
    lease = db.get(Lease, lease_id)
    if not lease or lease.device_id != device.id:
        raise HTTPException(status_code=404, detail="lease not found")
    await end_lease(db, ts, lease, actor=device.system_username)
    return {"ok": True, "lease_id": lease_id, "status": lease.status.value}
