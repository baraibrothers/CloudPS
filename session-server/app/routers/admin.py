from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.deps import get_tailscale, require_admin
from app.models import AuditLog, Device, Lease, LeaseStatus
from app.schemas import (
    AuditOut,
    ConsoleConfigIn,
    ConsoleConfigOut,
    DeviceInfo,
    ExtendRequest,
    LeaseOut,
    TailscaleSettingsIn,
    TailscaleSettingsOut,
)
from app.capture import CaptureError, capture_bundle, capture_health
from app.services import (
    NotFoundError,
    active_lease,
    audit,
    end_lease,
    extend_lease,
    get_or_create_console,
    get_or_create_server_settings,
    resolve_tailscale_config,
    seconds_remaining,
)
from app.tailscale import TailscaleClient


def _tailscale_settings_out(db: Session, settings: Settings) -> TailscaleSettingsOut:
    row = get_or_create_server_settings(db)
    effective = resolve_tailscale_config(db, settings)
    db_has_key = bool((row.tailscale_api_key or "").strip())
    env_has_key = bool((settings.tailscale_api_key or "").strip())
    if db_has_key and (row.tailscale_tailnet or row.tailscale_tag or row.public_base_url or row.tailscale_mock is not None):
        source = "database"
    elif db_has_key or row.tailscale_tailnet or row.tailscale_tag or row.public_base_url or row.tailscale_mock is not None:
        source = "mixed"
    else:
        source = "env"
    if effective.mock:
        status = "mock"
    elif effective.api_key:
        status = "configured"
    else:
        status = "missing"
    return TailscaleSettingsOut(
        has_api_key=bool(effective.api_key),
        tailscale_tailnet=effective.tailnet,
        tailscale_tag=effective.tag,
        tailscale_mock=effective.mock,
        public_base_url=effective.public_base_url,
        source=source,
        status=status,
        updated_at=row.updated_at,
    )


def _apply_tailscale_settings(db: Session, settings: Settings, body: TailscaleSettingsIn) -> TailscaleSettingsOut:
    row = get_or_create_server_settings(db)
    if body.tailscale_api_key.strip():
        row.tailscale_api_key = body.tailscale_api_key.strip()
    if body.tailscale_tailnet.strip():
        row.tailscale_tailnet = body.tailscale_tailnet.strip()
    if body.tailscale_tag.strip():
        row.tailscale_tag = body.tailscale_tag.strip()
    if body.tailscale_mock is not None:
        row.tailscale_mock = body.tailscale_mock
    if body.public_base_url.strip():
        row.public_base_url = body.public_base_url.strip()
    db.commit()
    db.refresh(row)
    audit(db, "tailscale_settings_updated", f"status={_tailscale_settings_out(db, settings).status}", actor="admin")
    db.commit()
    return _tailscale_settings_out(db, settings)

router = APIRouter(tags=["admin"])
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


def _lease_out(db: Session, lease: Lease) -> LeaseOut:
    device = db.get(Device, lease.device_id)
    return LeaseOut(
        lease_id=lease.id,
        device_id=lease.device_id,
        system_username=device.system_username if device else "",
        status=lease.status.value,
        starts_at=lease.starts_at,
        ends_at=lease.ends_at,
        assigned_hostname=lease.assigned_hostname,
        seconds_remaining=seconds_remaining(lease.ends_at) if lease.status == LeaseStatus.active else 0,
    )


@router.post("/v1/admin/login")
def admin_login(body: dict, request: Request, settings: Settings = Depends(get_settings)):
    password = body.get("password", "")
    if password != settings.admin_password:
        raise HTTPException(status_code=401, detail="invalid password")
    request.session["admin"] = True
    return {"ok": True}


@router.post("/v1/admin/logout")
def admin_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@router.get("/v1/admin/console", response_model=ConsoleConfigOut, dependencies=[Depends(require_admin)])
def get_console(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    console = get_or_create_console(db, settings)
    return ConsoleConfigOut(
        nickname=console.nickname,
        host=console.host,
        target=console.target,
        pin=console.pin,
        account_id=getattr(console, "account_id", "") or "",
        default_lease_minutes=console.default_lease_minutes,
        has_regist_key=bool(console.rp_regist_key),
        has_rp_key=bool(console.rp_key),
        updated_at=console.updated_at,
    )


@router.put("/v1/admin/console", response_model=ConsoleConfigOut, dependencies=[Depends(require_admin)])
def put_console(
    body: ConsoleConfigIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    console = get_or_create_console(db, settings)
    console.nickname = body.nickname
    console.host = body.host
    console.target = body.target
    console.rp_regist_key = body.rp_regist_key
    console.rp_key = body.rp_key
    console.pin = body.pin
    console.default_lease_minutes = body.default_lease_minutes
    db.commit()
    db.refresh(console)
    return ConsoleConfigOut(
        nickname=console.nickname,
        host=console.host,
        target=console.target,
        pin=console.pin,
        account_id=getattr(console, "account_id", "") or "",
        default_lease_minutes=console.default_lease_minutes,
        has_regist_key=bool(console.rp_regist_key),
        has_rp_key=bool(console.rp_key),
        updated_at=console.updated_at,
    )


@router.get("/v1/admin/tailscale", response_model=TailscaleSettingsOut, dependencies=[Depends(require_admin)])
def get_tailscale_settings(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    return _tailscale_settings_out(db, settings)


@router.put("/v1/admin/tailscale", response_model=TailscaleSettingsOut, dependencies=[Depends(require_admin)])
def put_tailscale_settings(
    body: TailscaleSettingsIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    return _apply_tailscale_settings(db, settings, body)


@router.get("/v1/admin/capture/health", dependencies=[Depends(require_admin)])
async def admin_capture_health(settings: Settings = Depends(get_settings)):
    try:
        return await capture_health(settings)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/v1/admin/console/sync-from-capture", dependencies=[Depends(require_admin)])
async def admin_sync_from_capture(
    include_pin: bool = True,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Pull account_id (+ optional PIN) from ps5-capture into console config.

    Does not invent regist/morning keys — keep those from a prior Chiaki registration
    (admin form). Sets host from CAPTURE/PS5_LAN_HOST when empty.
    """
    try:
        bundle = await capture_bundle(settings, include_pin=include_pin)
    except CaptureError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    console = get_or_create_console(db, settings)
    if not console.host:
        console.host = settings.ps5_lan_host or bundle.get("host") or console.host
    else:
        # Prefer configured LAN IP; still refresh from capture host if unset above
        pass
    if settings.ps5_lan_host:
        console.host = settings.ps5_lan_host

    current = bundle.get("current") or {}
    prepare = bundle.get("prepare_pin") or {}
    pin_info = bundle.get("pin") or {}

    account_id = (
        pin_info.get("account_id_base64")
        or prepare.get("account_id_base64")
        or current.get("account_id_base64")
        or ""
    )
    if account_id:
        console.account_id = account_id

    pin_raw = pin_info.get("pin_raw") or ""
    if pin_raw:
        console.pin = pin_raw

    db.commit()
    db.refresh(console)
    audit(
        db,
        "console_sync_capture",
        f"account_id_set={bool(account_id)} pin_set={bool(pin_raw)} host={console.host}",
        actor="admin",
    )
    db.commit()
    return {
        "ok": True,
        "host": console.host,
        "account_id": console.account_id,
        "pin": console.pin,
        "has_regist_key": bool(console.rp_regist_key),
        "has_rp_key": bool(console.rp_key),
        "capture": bundle,
    }


@router.get("/v1/admin/devices", response_model=list[DeviceInfo], dependencies=[Depends(require_admin)])
def list_devices(db: Session = Depends(get_db)):
    devices = db.scalars(select(Device).order_by(Device.created_at.desc())).all()
    return [
        DeviceInfo(
            device_id=d.id,
            system_username=d.system_username,
            label=d.label,
            revoked=d.revoked,
            created_at=d.created_at,
        )
        for d in devices
    ]


@router.post("/v1/admin/devices/{device_id}/revoke", dependencies=[Depends(require_admin)])
async def revoke_device(
    device_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
):
    device = db.get(Device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="device not found")
    device.revoked = True
    lease = active_lease(db)
    if lease and lease.device_id == device.id:
        await end_lease(db, ts, lease, status=LeaseStatus.revoked, actor="admin")
    db.commit()
    return {"ok": True}


@router.get("/v1/admin/leases", response_model=list[LeaseOut], dependencies=[Depends(require_admin)])
def list_leases(db: Session = Depends(get_db)):
    leases = db.scalars(select(Lease).order_by(Lease.created_at.desc()).limit(50)).all()
    return [_lease_out(db, lease) for lease in leases]


@router.post("/v1/admin/leases/{lease_id}/extend", response_model=LeaseOut, dependencies=[Depends(require_admin)])
async def admin_extend(lease_id: str, body: ExtendRequest, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if not lease:
        raise HTTPException(status_code=404, detail="lease not found")
    try:
        lease = await extend_lease(db, lease, body.extra_minutes, actor="admin")
    except NotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _lease_out(db, lease)


@router.post("/v1/admin/leases/{lease_id}/revoke", dependencies=[Depends(require_admin)])
async def admin_revoke_lease(
    lease_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
):
    lease = db.get(Lease, lease_id)
    if not lease:
        raise HTTPException(status_code=404, detail="lease not found")
    await end_lease(db, ts, lease, status=LeaseStatus.revoked, actor="admin")
    return {"ok": True, "status": lease.status.value}


@router.get("/v1/admin/audit", response_model=list[AuditOut], dependencies=[Depends(require_admin)])
def list_audit(db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(100)).all()
    return [
        AuditOut(id=r.id, action=r.action, detail=r.detail, actor=r.actor, created_at=r.created_at)
        for r in rows
    ]


# ---------- HTML admin UI ----------


@router.get("/", response_class=HTMLResponse)
def admin_home(request: Request, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    if not request.session.get("admin"):
        return templates.TemplateResponse("login.html", {"request": request, "error": None})
    console = get_or_create_console(db, settings)
    ts_settings = _tailscale_settings_out(db, settings)
    ss_row = get_or_create_server_settings(db)
    if ss_row.tailscale_mock is True:
        mock_mode = "mock"
    elif ss_row.tailscale_mock is False:
        mock_mode = "real"
    else:
        mock_mode = "inherit"
    lease = active_lease(db)
    lease_view = _lease_out(db, lease) if lease else None
    devices = db.scalars(select(Device).order_by(Device.created_at.desc()).limit(20)).all()
    audits = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(20)).all()
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "console": console,
            "ts": ts_settings,
            "ts_mock_mode": mock_mode,
            "lease": lease_view,
            "devices": devices,
            "audits": audits,
        },
    )


@router.post("/login", response_class=HTMLResponse)
def admin_login_form(
    request: Request,
    password: str = Form(...),
    settings: Settings = Depends(get_settings),
):
    if password != settings.admin_password:
        return templates.TemplateResponse("login.html", {"request": request, "error": "Invalid password"}, status_code=401)
    request.session["admin"] = True
    return RedirectResponse(url="/", status_code=303)


@router.post("/logout")
def admin_logout_form(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)


@router.post("/console", dependencies=[Depends(require_admin)])
async def admin_console_form(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    nickname: str = Form("PS5"),
    host: str = Form(...),
    target: int = Form(1000100),
    rp_regist_key: str = Form(""),
    rp_key: str = Form(""),
    pin: str = Form(""),
    default_lease_minutes: int = Form(60),
):
    console = get_or_create_console(db, settings)
    console.nickname = nickname
    console.host = host
    console.target = target
    if rp_regist_key:
        console.rp_regist_key = rp_regist_key
    if rp_key:
        console.rp_key = rp_key
    console.pin = pin
    console.default_lease_minutes = default_lease_minutes
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@router.post("/tailscale", dependencies=[Depends(require_admin)])
async def admin_tailscale_form(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    tailscale_api_key: str = Form(""),
    tailscale_tailnet: str = Form(""),
    tailscale_tag: str = Form(""),
    public_base_url: str = Form(""),
    tailscale_mock_mode: str = Form("inherit"),
):
    """tailscale_mock_mode: inherit | real | mock"""
    row = get_or_create_server_settings(db)
    if tailscale_api_key.strip():
        row.tailscale_api_key = tailscale_api_key.strip()
    if tailscale_tailnet.strip():
        row.tailscale_tailnet = tailscale_tailnet.strip()
    if tailscale_tag.strip():
        row.tailscale_tag = tailscale_tag.strip()
    if public_base_url.strip():
        row.public_base_url = public_base_url.strip()
    mode = (tailscale_mock_mode or "inherit").strip().lower()
    if mode == "real":
        row.tailscale_mock = False
    elif mode == "mock":
        row.tailscale_mock = True
    else:
        row.tailscale_mock = None
    db.commit()
    audit(db, "tailscale_settings_updated", f"mode={mode}", actor="admin")
    db.commit()
    return RedirectResponse(url="/", status_code=303)


@router.post("/leases/{lease_id}/extend", dependencies=[Depends(require_admin)])
async def admin_extend_form(lease_id: str, db: Session = Depends(get_db), extra_minutes: int = Form(15)):
    lease = db.get(Lease, lease_id)
    if lease:
        try:
            await extend_lease(db, lease, extra_minutes, actor="admin")
        except NotFoundError:
            pass
    return RedirectResponse(url="/", status_code=303)


@router.post("/leases/{lease_id}/revoke", dependencies=[Depends(require_admin)])
async def admin_revoke_form(
    lease_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
):
    lease = db.get(Lease, lease_id)
    if lease:
        await end_lease(db, ts, lease, status=LeaseStatus.revoked, actor="admin")
    return RedirectResponse(url="/", status_code=303)


@router.post("/devices/{device_id}/revoke", dependencies=[Depends(require_admin)])
async def admin_device_revoke_form(
    device_id: str,
    db: Session = Depends(get_db),
    ts: TailscaleClient = Depends(get_tailscale),
):
    device = db.get(Device, device_id)
    if device:
        device.revoked = True
        lease = active_lease(db)
        if lease and lease.device_id == device.id:
            await end_lease(db, ts, lease, status=LeaseStatus.revoked, actor="admin")
        db.commit()
    return RedirectResponse(url="/", status_code=303)
