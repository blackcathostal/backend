from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.users import Users
from app.schemas.message_templates import (
    MessageTemplateCreate,
    MessageTemplateListOut,
    MessageTemplateOut,
    MessageTemplateUpdate,
)
from app.services import message_templates as templates

router = APIRouter(prefix="/message-templates", tags=["message-templates"])


@router.get("/", response_model=MessageTemplateListOut)
def list_message_templates(
    channel: str | None = Query(None, description="whatsapp | email"),
    active_only: bool = Query(False),
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> MessageTemplateListOut:
    try:
        items = templates.list_templates(db, channel=channel, active_only=active_only)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageTemplateListOut(
        items=[MessageTemplateOut.model_validate(item) for item in items],
        count=len(items),
    )


@router.get("/{template_id}", response_model=MessageTemplateOut)
def get_message_template(
    template_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> MessageTemplateOut:
    try:
        row = templates.get_template(db, template_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return MessageTemplateOut.model_validate(row)


@router.post("/", response_model=MessageTemplateOut)
def create_message_template(
    body: MessageTemplateCreate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> MessageTemplateOut:
    try:
        row = templates.create_template(db, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageTemplateOut.model_validate(row)


@router.put("/{template_id}", response_model=MessageTemplateOut)
def update_message_template(
    template_id: int,
    body: MessageTemplateUpdate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> MessageTemplateOut:
    try:
        row = templates.update_template(db, template_id, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        detail = str(exc)
        status = 404 if "no encontrada" in detail.lower() else 400
        raise HTTPException(status_code=status, detail=detail) from exc
    return MessageTemplateOut.model_validate(row)


@router.delete("/{template_id}")
def delete_message_template(
    template_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict[str, bool]:
    try:
        templates.delete_template(db, template_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}
