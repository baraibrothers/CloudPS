from __future__ import annotations

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.models import Device
from app.services import AuthError, authenticate_device, resolve_tailscale_config
from app.tailscale import TailscaleClient


def get_tailscale(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TailscaleClient:
    effective = resolve_tailscale_config(db, settings)
    return TailscaleClient(settings, effective=effective)


def get_device_token(
    authorization: str | None = Header(default=None),
    x_device_token: str | None = Header(default=None, alias="X-Device-Token"),
) -> str:
    if x_device_token:
        return x_device_token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    raise HTTPException(status_code=401, detail="device token required")


def get_current_device(
    db: Session = Depends(get_db),
    token: str = Depends(get_device_token),
) -> Device:
    try:
        return authenticate_device(db, token)
    except AuthError as exc:
        code = 403 if "revoked" in str(exc) else 401
        raise HTTPException(status_code=code, detail=str(exc)) from exc


def require_admin(request: Request) -> None:
    if not request.session.get("admin"):
        raise HTTPException(status_code=401, detail="admin login required")


def require_booking_api_key(
    settings: Settings = Depends(get_settings),
    authorization: str | None = Header(default=None),
    x_booking_key: str | None = Header(default=None, alias="X-Booking-Key"),
) -> None:
    from app.booking import BookingUnauthorized

    expected = (settings.booking_api_key or "").strip()
    if not expected:
        raise BookingUnauthorized("booking API key not configured on server")
    provided = ""
    if x_booking_key:
        provided = x_booking_key.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or provided != expected:
        raise BookingUnauthorized("invalid booking API key")
