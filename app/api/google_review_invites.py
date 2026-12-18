from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.users import Users
from app.schemas.google_review_invites import (
    GoogleReviewInviteLogOut,
    GoogleReviewInviteLogsResult,
    GoogleReviewInviteRunBody,
    GoogleReviewInviteRunResult,
    GoogleReviewInviteSettingsOut,
    GoogleReviewInviteSettingsUpdate,
)
from app.services import google_review_invites as invites

router = APIRouter(prefix="/google-review-invites", tags=["google-review-invites"])


def _log_out(row: Any) -> GoogleReviewInviteLogOut:
    return GoogleReviewInviteLogOut.model_validate(row)


@router.get("/settings", response_model=GoogleReviewInviteSettingsOut)
async def get_settings(
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> GoogleReviewInviteSettingsOut:
    row = invites.get_or_create_settings(db)
    resolved = await invites.resolve_write_review_url(row.write_review_url)
    return GoogleReviewInviteSettingsOut.model_validate(
        invites.settings_public_dict(row, resolved_write_review_url=resolved)
    )


@router.put("/settings", response_model=GoogleReviewInviteSettingsOut)
async def put_settings(
    body: GoogleReviewInviteSettingsUpdate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> GoogleReviewInviteSettingsOut:
    payload = body.model_dump(exclude_unset=True)
    # Safety: refuse enabling when WhatsApp Cloud + template are not ready.
    if payload.get("enabled") is True:
        ready, detail = invites.whatsapp_cloud_ready()
        template = str(
            payload.get("whatsapp_template_name")
            if "whatsapp_template_name" in payload
            else invites.get_or_create_settings(db).whatsapp_template_name
            or ""
        ).strip()
        if not ready or not template:
            raise HTTPException(
                status_code=400,
                detail=(
                    detail
                    or "Configurá WhatsApp Cloud API y el nombre de la plantilla antes de activar"
                ),
            )
    row = invites.update_settings(db, payload)
    resolved = await invites.resolve_write_review_url(row.write_review_url)
    return GoogleReviewInviteSettingsOut.model_validate(
        invites.settings_public_dict(row, resolved_write_review_url=resolved)
    )


@router.get("/logs", response_model=GoogleReviewInviteLogsResult)
def get_logs(
    limit: int = Query(100, ge=1, le=500),
    status: str | None = Query(None),
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> GoogleReviewInviteLogsResult:
    items, total = invites.list_logs(db, limit=limit, status=status)
    return GoogleReviewInviteLogsResult(
        items=[_log_out(item) for item in items],
        total=total,
    )


@router.post("/run", response_model=GoogleReviewInviteRunResult)
async def run_invites(
    body: GoogleReviewInviteRunBody | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> GoogleReviewInviteRunResult:
    """
    Queue checkout invites for a day.

    Does not send WhatsApp until Cloud API credentials + template exist and
    settings.enabled is true.
    """
    payload = body or GoogleReviewInviteRunBody()
    day = payload.checkout_date or date.today()
    result = await invites.queue_checkouts(
        db,
        checkout_day=day,
        force_queue=bool(payload.force_queue),
        dry_run=bool(payload.dry_run),
    )
    return GoogleReviewInviteRunResult(
        checkout_date=result["checkout_date"],
        enabled=result["enabled"],
        whatsapp_ready=result["whatsapp_ready"],
        discovered=result["discovered"],
        queued=result["queued"],
        already_queued=result["already_queued"],
        skipped_no_phone=result["skipped_no_phone"],
        skipped_cancelled=result["skipped_cancelled"],
        send_attempted=result["send_attempted"],
        send_blocked_reason=result["send_blocked_reason"],
        items=[_log_out(item) for item in result["items"]],
    )
