"""Admin endpoints for WhatsApp CatBot human-handoff alerts."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.core.security import get_current_user
from app.models.users import Users
from app.services import whatsapp_bot

router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])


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
