"""GameVault S2S booking API: /v1/booking/*"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.booking import (
    BookingError,
    cancel_prepaid_order,
    compute_kind_availability,
    create_prepaid_order,
    get_prepaid_order,
    list_prepaid_orders,
    prepaid_order_out,
)
from app.config import Settings, get_settings
from app.database import get_db
from app.deps import require_booking_api_key
from app.models import ConsoleKind
from app.schemas import BookingAvailabilityOut, PrepaidOrderCreate, PrepaidOrderOut

router = APIRouter(tags=["booking"], dependencies=[Depends(require_booking_api_key)])


@router.get("/v1/booking/availability", response_model=BookingAvailabilityOut)
def booking_availability(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    kinds = [
        compute_kind_availability(db, settings, ConsoleKind.ps5.value),
        compute_kind_availability(db, settings, ConsoleKind.ps4_pro.value),
    ]
    return BookingAvailabilityOut(consoles=kinds, kinds=kinds)


@router.post("/v1/booking/orders", response_model=PrepaidOrderOut)
def booking_create_order(
    body: PrepaidOrderCreate,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    order = create_prepaid_order(
        db,
        settings,
        external_order_id=body.external_order_id,
        console_kind=body.console_kind,
        duration_minutes=body.duration_minutes,
        customer_label=body.customer_label,
        amount=body.amount,
        currency=body.currency,
        require_free_now=body.require_free_now,
        expires_at=body.expires_at,
    )
    return prepaid_order_out(db, settings, order)


@router.get("/v1/booking/orders", response_model=list[PrepaidOrderOut])
def booking_list_orders(
    status: str | None = Query(default=None),
    ids: str | None = Query(
        default=None,
        description="Comma-separated external_order_id values (max 200) for batch status sync.",
    ),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    external_ids = [part.strip() for part in (ids or "").split(",") if part.strip()][:200]
    if ids is not None and not external_ids:
        return []
    orders = list_prepaid_orders(db, status=status, external_ids=external_ids or None)
    return [prepaid_order_out(db, settings, o) for o in orders]


@router.get("/v1/booking/orders/{order_id}", response_model=PrepaidOrderOut)
def booking_get_order(
    order_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    order = get_prepaid_order(db, order_id)
    if not order:
        raise BookingError("order not found", code="BOOKING_ORDER_NOT_FOUND", status_code=404)
    return prepaid_order_out(db, settings, order)


@router.post("/v1/booking/orders/{order_id}/cancel", response_model=PrepaidOrderOut)
def booking_cancel_order(
    order_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    order = get_prepaid_order(db, order_id)
    if not order:
        raise BookingError("order not found", code="BOOKING_ORDER_NOT_FOUND", status_code=404)
    order = cancel_prepaid_order(db, order)
    return prepaid_order_out(db, settings, order)
