"""Admin endpoints for WhatsApp CatBot human-handoff alerts."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.security import get_current_user
from app.models.users import Users
from app.services import booking_email, whatsapp_bot

router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])


class BookingEmailUpdate(BaseModel):
    email: str


@router.get("/booking-email")
def get_booking_email(
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    return {
        "email": booking_email.get_booking_recipient_email(),
        "default_email": booking_email.DEFAULT_BOOKING_RECIPIENT_EMAIL,
    }


@router.put("/booking-email")
def update_booking_email(
    payload: BookingEmailUpdate,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        saved = booking_email.set_booking_recipient_email(payload.email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "email": saved}


@router.post("/history/clear")
def clear_whatsapp_history_endpoint(
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    return whatsapp_bot.clear_whatsapp_history()


@router.get("/handoffs")
def list_whatsapp_handoffs(
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    items = whatsapp_bot.list_pending_handoffs()
    return {"items": items, "count": len(items)}


@router.post("/handoffs/{phone}/resolve")
def resolve_whatsapp_handoff(
    phone: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    resolved = whatsapp_bot.resolve_handoff(phone)
    return {"ok": True, "resolved": resolved}
