"""General admin settings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.security import get_current_user
from app.models.users import Users
from app.services import virtual_assistant

router = APIRouter(prefix="/settings", tags=["settings"])


class VirtualAssistantBody(BaseModel):
    enabled: bool


@router.get("/virtual-assistant")
def get_virtual_assistant(_: Users = Depends(get_current_user)) -> dict[str, Any]:
    return {"enabled": virtual_assistant.is_enabled()}


@router.put("/virtual-assistant")
def update_virtual_assistant(
    body: VirtualAssistantBody,
    _: Users = Depends(get_current_user),
) -> dict[str, Any]:
    return {"enabled": virtual_assistant.set_enabled(body.enabled)}
