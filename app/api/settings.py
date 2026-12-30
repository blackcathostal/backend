"""General admin settings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.security import get_current_user
from app.models.users import Users
from app.services import virtual_assistant

router = APIRouter(prefix="/settings", tags=["settings"])


class VirtualAssistantBody(BaseModel):
    enabled: bool | None = None
    whatsapp: bool | None = None
    instagram: bool | None = None
    facebook: bool | None = None


@router.get("/virtual-assistant")
def get_virtual_assistant(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    return virtual_assistant.snapshot()


@router.put("/virtual-assistant")
def update_virtual_assistant(
    body: VirtualAssistantBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    payload = body.model_dump(exclude_none=True)
    try:
        return virtual_assistant.update(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
