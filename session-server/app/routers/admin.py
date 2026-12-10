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
from app.models import AuditLog, ConsoleConfig, ConsoleKind, Device, Lease, LeaseStatus
from app.schemas import (
    ApproveRequest,
    AuditOut,
    ConsoleConfigIn,
    ConsoleConfigOut,
    ConsoleStatusOut,
    DeviceInfo,
    ExtendRequest,
    LeaseOut,
    SetRemainingRequest,
    TailscaleSettingsIn,
    TailscaleSettingsOut,
)
from app.booking import list_open_prepaid_orders
from app.capture import CaptureError, capture_bundle, capture_health
from app.services import (
    BusyError,
    ConfigError,
    NotFoundError,
    active_lease,
    apply_capture_bundle_to_console,
    approve_lease,
    audit,
    console_busy_lease,
    default_target_for_kind,
    deny_lease,
    end_lease,
    extend_lease,
    get_or_create_console,
    get_or_create_server_settings,
    list_consoles,
    paused_leases,
    pending_leases,
    refresh_all_console_reachability,
    resolve_tailscale_config,
    resume_lease,
    seconds_remaining,
    set_lease_remaining,
)
from app.tailscale import TailscaleClient


def _tailscale_settings_out(db: Session, settings: Settings) -> TailscaleSettingsOut:
    row = get_or_create_server_settings(db)
    effective = resolve_tailscale_config(db, settings)
    db_has_auth = bool((getattr(row, "tailscale_auth_key", "") or "").strip())
    db_has_api = bool((row.tailscale_api_key or "").strip())
    if db_has_auth or db_has_api or row.tailscale_tailnet or row.tailscale_tag or row.public_base_url or row.tailscale_mock is not None:
        source = "database"
    else:
        source = "env"

    auth = (effective.auth_key or "").strip()
    has_auth = auth.startswith("tskey-auth-") and not auth.startswith("tskey-auth-mock-")
    has_api = bool((effective.api_key or "").strip())
    if effective.mock:
        status, mode = "mock", "mock"
    elif has_auth:
        status, mode = "configured", "auth_key"
    else:
        # API token alone cannot join Chiaki — auth key required
        status, mode = "missing", "missing"

    return TailscaleSettingsOut(
        has_auth_key=has_auth,
        has_api_key=has_api,
        tailscale_tailnet=effective.tailnet,
        tailscale_tag=effective.tag,
        tailscale_mock=effective.mock,
        public_base_url=effective.public_base_url,
        source=source,
        status=status,
        mode=mode,
        updated_at=row.updated_at,
    )


def _store_tailscale_secret(row, value: str) -> None:
    """Route pasted secrets into auth-key vs API-token columns."""
    v = value.strip()
    if not v:
        return
    if v.startswith("tskey-auth-"):
        row.tailscale_auth_key = v
    elif v.startswith("tskey-api-"):
        row.tailscale_api_key = v
    else:
        # Unknown prefix — store as auth key (Chiaki join credential)
        row.tailscale_auth_key = v


def _apply_tailscale_settings(db: Session, settings: Settings, body: TailscaleSettingsIn) -> TailscaleSettingsOut:
    row = get_or_create_server_settings(db)
    if body.tailscale_auth_key.strip():
        _store_tailscale_secret(row, body.tailscale_auth_key)
    if body.tailscale_api_key.strip():
        _store_tailscale_secret(row, body.tailscale_api_key)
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


def _format_hms(seconds: int) -> str:
    """Human duration: '1 hr 2 min 3 sec' (omit zero hours; always show min when hours>0)."""
    s = max(0, int(seconds or 0))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts: list[str] = []
    if h:
        parts.append(f"{h} hr")
    if m or h:
        parts.append(f"{m} min")
    parts.append(f"{sec} sec")
    return " ".join(parts)


templates.env.filters["hms"] = _format_hms


def _machine_id_short(device: Device | None) -> str:
    mid = ((getattr(device, "machine_id", "") or "") if device else "").strip().lower()
    return mid[:12] if mid else ""


def _lease_out(db: Session, lease: Lease) -> LeaseOut:
    device = db.get(Device, lease.device_id)
    cons = db.get(ConsoleConfig, lease.console_id) if lease.console_id else None
    if lease.status == LeaseStatus.active:
        rem = seconds_remaining(lease.ends_at)
    elif lease.status in (LeaseStatus.paused, LeaseStatus.pending):
        rem = int(lease.remaining_seconds or 0)
    else:
        rem = 0
    return LeaseOut(
        lease_id=lease.id,
        device_id=lease.device_id,
        system_username=device.system_username if device else "",
        device_label=(device.label if device else "") or "",
        machine_id_short=_machine_id_short(device),
        status=lease.status.value,
        starts_at=lease.starts_at,
        ends_at=lease.ends_at,
        assigned_hostname=lease.assigned_hostname,
        seconds_remaining=rem,
        console_id=lease.console_id,
        console_nickname=cons.nickname if cons else "",
        console_kind=(cons.kind if cons else "") or "",
        console_host=(cons.host if cons else "") or "",
        console_online=bool(cons.last_online) if cons else None,
    )


def _console_status(db: Session, console: ConsoleConfig) -> ConsoleStatusOut:
    busy = console_busy_lease(db, console.id)
    holder = db.get(Device, busy.device_id) if busy else None
    online = bool(console.enabled and console.last_online)
    available = online and busy is None
    return ConsoleStatusOut(
        id=console.id,
        nickname=console.nickname,
        host=console.host,
        kind=console.kind or ConsoleKind.ps5.value,
        target=console.target,
        enabled=bool(console.enabled),
        online=online,
        available=available,
        lease_status=busy.status.value if busy else None,
        holder_username=holder.system_username if holder else None,
        last_ping_at=console.last_ping_at,
        last_ping_method=console.last_ping_method or "",
        last_ping_rtt_ms=console.last_ping_rtt_ms,
        has_regist_key=bool(console.rp_regist_key),
        has_rp_key=bool(console.rp_key),
        pin=console.pin or "",
        account_id=getattr(console, "account_id", "") or "",
        default_lease_minutes=console.default_lease_minutes,
    )


def _console_out(db: Session, console: ConsoleConfig) -> ConsoleConfigOut:
    st = _console_status(db, console)
    return ConsoleConfigOut(
        id=console.id,
        nickname=console.nickname,
        host=console.host,
        kind=console.kind or ConsoleKind.ps5.value,
        target=console.target,
        pin=console.pin,
        account_id=getattr(console, "account_id", "") or "",
        default_lease_minutes=console.default_lease_minutes,
        enabled=bool(console.enabled),
        has_regist_key=bool(console.rp_regist_key),
        has_rp_key=bool(console.rp_key),
        online=st.online,
        available=st.available,
        updated_at=console.updated_at,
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
    return _console_out(db, console)


@router.get("/v1/admin/consoles", response_model=list[ConsoleStatusOut], dependencies=[Depends(require_admin)])
def get_consoles(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    refresh: bool = False,
):
    get_or_create_console(db, settings)
    if refresh:
        refresh_all_console_reachability(db, settings)
    return [_console_status(db, c) for c in list_consoles(db)]


@router.post("/v1/admin/consoles/ping", response_model=list[ConsoleStatusOut], dependencies=[Depends(require_admin)])
def ping_consoles(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    rows = refresh_all_console_reachability(db, settings)
    return [_console_status(db, c) for c in rows]


@router.put("/v1/admin/console", response_model=ConsoleConfigOut, dependencies=[Depends(require_admin)])
def put_console(
    body: ConsoleConfigIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    console = get_or_create_console(db, settings)
    kind = (body.kind or ConsoleKind.ps5.value).strip().lower()
    if kind not in {ConsoleKind.ps5.value, ConsoleKind.ps4_pro.value}:
        kind = ConsoleKind.ps5.value
    console.nickname = body.nickname
    console.host = body.host
    console.kind = kind
    console.target = body.target or default_target_for_kind(kind)
    if body.rp_regist_key.strip():
        console.rp_regist_key = body.rp_regist_key
    if body.rp_key.strip():
        console.rp_key = body.rp_key
    console.pin = body.pin
    if body.account_id.strip():
        console.account_id = body.account_id.strip()
    console.default_lease_minutes = body.default_lease_minutes
    console.enabled = bool(body.enabled)
    db.commit()
    db.refresh(console)
    return _console_out(db, console)


@router.post("/v1/admin/consoles", response_model=ConsoleConfigOut, dependencies=[Depends(require_admin)])
def add_console(
    body: ConsoleConfigIn,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    """Add another console (e.g. future PS4 Pro)."""
    del settings
    kind = (body.kind or ConsoleKind.ps5.value).strip().lower()
    if kind not in {ConsoleKind.ps5.value, ConsoleKind.ps4_pro.value}:
        kind = ConsoleKind.ps5.value
    console = ConsoleConfig(
        nickname=body.nickname or ("PS4 Pro" if kind == ConsoleKind.ps4_pro.value else "PS5"),
        host=body.host,
        kind=kind,
        target=body.target or default_target_for_kind(kind),
        rp_regist_key=body.rp_regist_key or "",
        rp_key=body.rp_key or "",
        pin=body.pin or "",
        account_id=body.account_id or "",
        default_lease_minutes=body.default_lease_minutes,
        enabled=bool(body.enabled),
    )
    db.add(console)
    db.commit()
    db.refresh(console)
    audit(db, "console_added", f"id={console.id} kind={console.kind} host={console.host}", actor="admin")
    db.commit()
    return _console_out(db, console)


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
        console = apply_capture_bundle_to_console(db, settings, bundle, actor="admin")
    except CaptureError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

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
            has_machine_id=bool((getattr(d, "machine_id", "") or "").strip()),
            machine_id_short=_machine_id_short(d),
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


@router.post("/v1/admin/purge-session-data", dependencies=[Depends(require_admin)])
def purge_session_data(db: Session = Depends(get_db)):
    """Delete devices, leases, and audit rows only.

    Never deletes prepaid_orders (GameVault booking queue), console configs,
    or server_settings. Deploy updates must also leave that durable state alone.
    """
    n_leases = db.query(Lease).delete()
    n_devices = db.query(Device).delete()
    n_audit = db.query(AuditLog).delete()
    db.commit()
    audit(db, "purge_session_data", f"leases={n_leases} devices={n_devices} audit={n_audit}", actor="admin")
    db.commit()
    return {"ok": True, "deleted_leases": n_leases, "deleted_devices": n_devices, "deleted_audit": n_audit}


@router.post("/purge-session-data", dependencies=[Depends(require_admin)])
def purge_session_data_form(db: Session = Depends(get_db)):
    purge_session_data(db)
    return RedirectResponse(url="/", status_code=303)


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


@router.post(
    "/v1/admin/leases/{lease_id}/set-remaining",
    response_model=LeaseOut,
    dependencies=[Depends(require_admin)],
)
async def admin_set_remaining(lease_id: str, body: SetRemainingRequest, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if not lease:
        raise HTTPException(status_code=404, detail="lease not found")
    try:
        lease = await set_lease_remaining(db, lease, body.minutes, actor="admin")
    except NotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _lease_out(db, lease)


@router.post("/v1/admin/leases/{lease_id}/approve", response_model=LeaseOut, dependencies=[Depends(require_admin)])
async def admin_approve_lease(
    lease_id: str,
    body: ApproveRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ts: TailscaleClient = Depends(get_tailscale),
):
    lease = db.get(Lease, lease_id)
    if not lease:
        raise HTTPException(status_code=404, detail="lease not found")
    try:
        lease = await approve_lease(
            db,
            settings,
            ts,
            lease,
            minutes=body.minutes,
            prepaid_order_id=body.prepaid_order_id,
            actor="admin",
        )
    except BusyError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"PS5 busy ({exc.holder_username})",
        ) from exc
    except ConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CaptureError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return _lease_out(db, lease)


@router.post("/v1/admin/leases/{lease_id}/deny", dependencies=[Depends(require_admin)])
async def admin_deny_lease(lease_id: str, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if not lease:
        raise HTTPException(status_code=404, detail="lease not found")
    try:
        await deny_lease(db, lease, actor="admin")
    except NotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "status": lease.status.value}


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
    refresh_all_console_reachability(db, settings)
    console_statuses = [_console_status(db, c) for c in list_consoles(db)]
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
    pending_views = [_lease_out(db, p) for p in pending_leases(db)]
    paused_views = [_lease_out(db, p) for p in paused_leases(db)]
    open_prepaid_orders = list_open_prepaid_orders(db)
    devices = db.scalars(select(Device).order_by(Device.created_at.desc()).limit(20)).all()
    audits = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(20)).all()
    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "console": console,
            "consoles": console_statuses,
            "ts": ts_settings,
            "ts_mock_mode": mock_mode,
            "lease": lease_view,
            "pending_leases": pending_views,
            "paused_leases": paused_views,
            "open_prepaid_orders": open_prepaid_orders,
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
    kind: str = Form("ps5"),
    target: int = Form(1000100),
    account_id: str = Form(""),
    rp_regist_key: str = Form(""),
    rp_key: str = Form(""),
    pin: str = Form(""),
    default_lease_minutes: int = Form(60),
    enabled: str = Form("1"),
):
    console = get_or_create_console(db, settings)
    k = (kind or "ps5").strip().lower()
    if k not in {ConsoleKind.ps5.value, ConsoleKind.ps4_pro.value}:
        k = ConsoleKind.ps5.value
    console.nickname = nickname
    console.host = host
    console.kind = k
    console.target = target or default_target_for_kind(k)
    console.enabled = enabled not in ("0", "false", "off", "")
    if account_id.strip():
        console.account_id = account_id.strip()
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
    tailscale_auth_key: str = Form(""),
    tailscale_api_key: str = Form(""),
    tailscale_tailnet: str = Form(""),
    tailscale_tag: str = Form(""),
    public_base_url: str = Form(""),
    tailscale_mock_mode: str = Form("inherit"),
):
    """tailscale_mock_mode: inherit | real | mock"""
    del settings  # form uses DB row; settings reserved for future env merge
    row = get_or_create_server_settings(db)
    if tailscale_auth_key.strip():
        _store_tailscale_secret(row, tailscale_auth_key)
    if tailscale_api_key.strip():
        _store_tailscale_secret(row, tailscale_api_key)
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


@router.post("/leases/{lease_id}/set-remaining", dependencies=[Depends(require_admin)])
async def admin_set_remaining_form(
    lease_id: str,
    db: Session = Depends(get_db),
    minutes: int = Form(60),
):
    lease = db.get(Lease, lease_id)
    if lease:
        try:
            await set_lease_remaining(db, lease, minutes, actor="admin")
        except NotFoundError:
            pass
    return RedirectResponse(url="/", status_code=303)


@router.post("/leases/{lease_id}/resume", dependencies=[Depends(require_admin)])
async def admin_resume_form(
    lease_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ts: TailscaleClient = Depends(get_tailscale),
):
    lease = db.get(Lease, lease_id)
    if lease:
        try:
            await resume_lease(db, settings, ts, lease, actor="admin")
        except (BusyError, ConfigError, NotFoundError, CaptureError):
            pass
    return RedirectResponse(url="/", status_code=303)


@router.post("/leases/{lease_id}/approve", dependencies=[Depends(require_admin)])
async def admin_approve_form(
    lease_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ts: TailscaleClient = Depends(get_tailscale),
    minutes: int = Form(60),
    prepaid_order_id: str = Form(""),
):
    lease = db.get(Lease, lease_id)
    if lease:
        try:
            await approve_lease(
                db,
                settings,
                ts,
                lease,
                minutes=minutes,
                prepaid_order_id=(prepaid_order_id or "").strip() or None,
                actor="admin",
            )
        except (BusyError, ConfigError, NotFoundError, CaptureError):
            pass
    return RedirectResponse(url="/", status_code=303)


@router.post("/leases/{lease_id}/deny", dependencies=[Depends(require_admin)])
async def admin_deny_form(lease_id: str, db: Session = Depends(get_db)):
    lease = db.get(Lease, lease_id)
    if lease:
        try:
            await deny_lease(db, lease, actor="admin")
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
