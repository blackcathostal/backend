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


class WhatsappReplyPayload(BaseModel):
    message: str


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


@router.get("/handoffs")
def list_whatsapp_handoffs(
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    items = whatsapp_bot.list_pending_handoffs()
    return {"items": items, "count": len(items)}


@router.post("/handoffs/{handoff_id}/resolve")
def resolve_whatsapp_handoff(
    handoff_id: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    resolved = whatsapp_bot.resolve_handoff(handoff_id)
    return {"ok": True, "resolved": resolved}


@router.get("/threads")
def list_whatsapp_threads(
    days: int = 10,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    items = whatsapp_bot.list_threads(days=days)
    return {"items": items, "count": len(items), "days": days}


@router.post("/threads/{phone}/reply")
async def reply_whatsapp_thread(
    phone: str,
    payload: WhatsappReplyPayload,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await whatsapp_bot.send_manual_reply(phone, payload.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/threads/{phone}/resume-bot")
def resume_whatsapp_bot(
    phone: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    resumed = whatsapp_bot.resume_bot(phone)
    return {"ok": True, "resumed": resumed}


@router.delete("/threads/{phone}")
def delete_whatsapp_thread(
    phone: str,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    deleted = whatsapp_bot.delete_thread(phone)
    return {"ok": True, "deleted": deleted}
