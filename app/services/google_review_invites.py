from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.google_review_invites import (
    DEFAULT_MESSAGE_TEMPLATE,
    STATUS_ERROR,
    STATUS_PENDING,
    STATUS_SENT,
    STATUS_SKIPPED_CANCELLED,
    STATUS_SKIPPED_NO_PHONE,
    STATUS_SKIPPED_WHATSAPP_NOT_READY,
    GoogleReviewInviteLogs,
    GoogleReviewInviteSettings,
)
from app.services.booking_channel import BookingChannelError, list_bookings
from app.services.google_reviews import get_google_reviews

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 3600.0
CANCELLED_STATUSES = {"cancel", "cancelled", "canceled"}


def whatsapp_cloud_ready() -> tuple[bool, str]:
    """True only when Cloud API credentials + template name can be used to send."""
    phone_id = (settings.whatsapp_cloud_phone_number_id or "").strip()
    token = (settings.whatsapp_cloud_access_token or "").strip()
    if not phone_id or not token:
        return False, "Falta configurar WhatsApp Cloud API (phone number id / token) en el servidor"
    return True, ""


def normalize_guest_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits:
        return ""
    chile = re.search(r"56\d{9,11}", digits)
    if chile:
        return chile.group(0)
    if digits.startswith("56") and len(digits) >= 11:
        return digits[:13]
    if digits.startswith("9") and len(digits) == 9:
        return f"56{digits}"
    if len(digits) >= 8:
        return digits
    return ""


def get_or_create_settings(db: Session) -> GoogleReviewInviteSettings:
    row = db.get(GoogleReviewInviteSettings, 1)
    if row:
        return row
    row = GoogleReviewInviteSettings(
        id=1,
        enabled=False,
        message_template=DEFAULT_MESSAGE_TEMPLATE,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_settings(db: Session, payload: dict[str, Any]) -> GoogleReviewInviteSettings:
    row = get_or_create_settings(db)
    for key in (
        "enabled",
        "whatsapp_template_name",
        "whatsapp_template_language",
        "message_template",
        "send_after_hours",
        "write_review_url",
    ):
        if key not in payload or payload[key] is None:
            continue
        value = payload[key]
        if key in {"whatsapp_template_name", "whatsapp_template_language", "message_template", "write_review_url"}:
            value = str(value or "").strip()
        if key == "send_after_hours":
            value = max(0, min(168, int(value)))
        if key == "enabled":
            value = bool(value)
        setattr(row, key, value)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def render_message(
    template: str,
    *,
    guest_first_name: str,
    write_review_url: str,
) -> str:
    name = (guest_first_name or "").strip() or "huésped"
    url = (write_review_url or "").strip()
    text = template or DEFAULT_MESSAGE_TEMPLATE
    return (
        text.replace("{guest_first_name}", name)
        .replace("{write_review_url}", url)
        .replace("{guest_name}", name)
        .strip()
    )


async def resolve_write_review_url(override: str = "") -> str:
    custom = str(override or "").strip()
    if custom:
        return custom
    try:
        payload = await get_google_reviews(force=False, locale="es")
        url = str((payload or {}).get("write_review_url") or "").strip()
        if url:
            return url
    except Exception:  # noqa: BLE001
        logger.exception("Could not resolve Google write_review_url")
    place_id = (settings.google_place_id or "").strip()
    if place_id:
        return f"https://search.google.com/local/writereview?placeid={place_id}"
    return (
        "https://www.google.com/maps/search/?api=1&query="
        "Black+Cat+Hostal+Compania+de+Jesus+1921+Santiago"
    )


def settings_public_dict(
    row: GoogleReviewInviteSettings,
    *,
    resolved_write_review_url: str = "",
) -> dict[str, Any]:
    ready, detail = whatsapp_cloud_ready()
    template_name = (row.whatsapp_template_name or "").strip()
    if ready and not template_name:
        ready = False
        detail = "Falta el nombre de la plantilla de WhatsApp en la configuración"
    elif ready and template_name:
        detail = "WhatsApp Cloud API y plantilla listos"
    return {
        "id": row.id,
        "enabled": bool(row.enabled),
        "whatsapp_template_name": row.whatsapp_template_name or "",
        "whatsapp_template_language": row.whatsapp_template_language or "es",
        "message_template": row.message_template or DEFAULT_MESSAGE_TEMPLATE,
        "send_after_hours": int(row.send_after_hours or 0),
        "write_review_url": row.write_review_url or "",
        "whatsapp_ready": ready,
        "whatsapp_ready_detail": detail,
        "resolved_write_review_url": resolved_write_review_url,
        "updated_at": row.updated_at,
    }


async def discover_checkouts(checkout_day: date) -> list[dict[str, Any]]:
    """Return Motor bookings whose end_date (checkout) matches checkout_day."""
    listed = await list_bookings(
        start_date=checkout_day.isoformat(),
        end_date=checkout_day.isoformat(),
    )
    rows: list[dict[str, Any]] = []
    for item in listed.get("bookings") or []:
        end = str(item.get("end_date") or "")[:10]
        if end != checkout_day.isoformat():
            continue
        status = str(item.get("status") or "").strip().lower()
        phone = normalize_guest_phone(str(item.get("guest_phone") or ""))
        rows.append(
            {
                "booking_id": str(item.get("booking_id") or "").strip(),
                "fns_id": str(item.get("fns_id") or "").strip(),
                "status": status,
                "guest_first_name": str(item.get("guest_first_name") or "").strip(),
                "guest_last_name": str(item.get("guest_last_name") or "").strip(),
                "guest_phone": phone,
                "checkout_date": checkout_day,
            }
        )
    return rows


def list_logs(
    db: Session,
    *,
    limit: int = 100,
    status: str | None = None,
) -> tuple[list[GoogleReviewInviteLogs], int]:
    query = db.query(GoogleReviewInviteLogs).order_by(GoogleReviewInviteLogs.id.desc())
    if status:
        query = query.filter(GoogleReviewInviteLogs.status == status)
    total = query.count()
    items = query.limit(max(1, min(500, int(limit)))).all()
    return items, total


async def queue_checkouts(
    db: Session,
    *,
    checkout_day: date,
    force_queue: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    cfg = get_or_create_settings(db)
    ready, ready_detail = whatsapp_cloud_ready()
    template_name = (cfg.whatsapp_template_name or "").strip()
    if ready and not template_name:
        ready = False
        ready_detail = "Falta el nombre de la plantilla de WhatsApp"

    if not cfg.enabled and not force_queue:
        return {
            "checkout_date": checkout_day,
            "enabled": False,
            "whatsapp_ready": ready,
            "discovered": 0,
            "queued": 0,
            "already_queued": 0,
            "skipped_no_phone": 0,
            "skipped_cancelled": 0,
            "send_attempted": 0,
            "send_blocked_reason": "Invitaciones desactivadas (activado=false)",
            "items": [],
        }

    write_url = await resolve_write_review_url(cfg.write_review_url)
    try:
        discovered = await discover_checkouts(checkout_day)
    except BookingChannelError as exc:
        return {
            "checkout_date": checkout_day,
            "enabled": bool(cfg.enabled),
            "whatsapp_ready": ready,
            "discovered": 0,
            "queued": 0,
            "already_queued": 0,
            "skipped_no_phone": 0,
            "skipped_cancelled": 0,
            "send_attempted": 0,
            "send_blocked_reason": str(exc),
            "items": [],
        }

    queued = 0
    already = 0
    skipped_phone = 0
    skipped_cancel = 0
    result_items: list[GoogleReviewInviteLogs] = []

    for guest in discovered:
        booking_id = guest["booking_id"] or f"unknown-{guest['guest_first_name']}-{checkout_day}"
        existing = (
            db.query(GoogleReviewInviteLogs)
            .filter(
                GoogleReviewInviteLogs.booking_id == booking_id,
                GoogleReviewInviteLogs.checkout_date == checkout_day,
            )
            .first()
        )
        if existing:
            already += 1
            result_items.append(existing)
            continue

        if guest["status"] in CANCELLED_STATUSES:
            skipped_cancel += 1
            status = STATUS_SKIPPED_CANCELLED
            error = "Reserva cancelada"
        elif not guest["guest_phone"]:
            skipped_phone += 1
            status = STATUS_SKIPPED_NO_PHONE
            error = "Sin teléfono en la reserva"
        else:
            status = STATUS_PENDING
            error = ""

        preview = render_message(
            cfg.message_template,
            guest_first_name=guest["guest_first_name"],
            write_review_url=write_url,
        )

        if dry_run:
            # Ephemeral preview object (not persisted).
            preview_row = GoogleReviewInviteLogs(
                booking_id=booking_id,
                fns_id=guest["fns_id"],
                checkout_date=checkout_day,
                guest_first_name=guest["guest_first_name"],
                guest_last_name=guest["guest_last_name"],
                guest_phone=guest["guest_phone"],
                write_review_url=write_url,
                message_preview=preview,
                status=status,
                error_message=error or ("dry_run" if status == STATUS_PENDING else ""),
            )
            result_items.append(preview_row)
            if status == STATUS_PENDING:
                queued += 1
            continue

        row = GoogleReviewInviteLogs(
            booking_id=booking_id,
            fns_id=guest["fns_id"],
            checkout_date=checkout_day,
            guest_first_name=guest["guest_first_name"],
            guest_last_name=guest["guest_last_name"],
            guest_phone=guest["guest_phone"],
            write_review_url=write_url,
            message_preview=preview,
            status=status,
            error_message=error,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        result_items.append(row)
        if status == STATUS_PENDING:
            queued += 1

    send_attempted = 0
    send_blocked = ""
    if not dry_run:
        if not ready:
            send_blocked = ready_detail or "WhatsApp aún no está listo"
            # Leave pending rows as pending — do not send.
        elif not cfg.enabled and not force_queue:
            send_blocked = "Invitaciones desactivadas"
        else:
            # Still never send while the feature master switch is off.
            if not cfg.enabled:
                send_blocked = "Activá las invitaciones cuando WhatsApp y la plantilla estén listos"
            else:
                send_attempted, send_blocked = await process_pending_sends(db, cfg)

    return {
        "checkout_date": checkout_day,
        "enabled": bool(cfg.enabled),
        "whatsapp_ready": ready,
        "discovered": len(discovered),
        "queued": queued,
        "already_queued": already,
        "skipped_no_phone": skipped_phone,
        "skipped_cancelled": skipped_cancel,
        "send_attempted": send_attempted,
        "send_blocked_reason": send_blocked,
        "items": result_items,
    }


async def send_whatsapp_template(
    *,
    guest_phone: str,
    template_name: str,
    template_language: str,
    write_review_url: str,
    guest_first_name: str,
) -> dict[str, Any]:
    """
    WhatsApp Cloud API template send.

    Kept isolated so production stays inert until phone id + token + template exist.
    """
    ready, detail = whatsapp_cloud_ready()
    if not ready:
        raise RuntimeError(detail or "WhatsApp Cloud API no configurada")
    name = (template_name or "").strip()
    if not name:
        raise RuntimeError("Falta whatsapp_template_name")

    import httpx

    version = (settings.graph_api_version or "v21.0").strip()
    phone_id = settings.whatsapp_cloud_phone_number_id.strip()
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    # Body uses named/positional components; until the real template is approved,
    # we send the common pattern: body vars [name, url].
    payload = {
        "messaging_product": "whatsapp",
        "to": guest_phone,
        "type": "template",
        "template": {
            "name": name,
            "language": {"code": (template_language or "es").strip() or "es"},
            "components": [
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": (guest_first_name or "huésped")[:60]},
                        {"type": "text", "text": write_review_url[:1024]},
                    ],
                }
            ],
        },
    }
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_cloud_access_token.strip()}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(url, json=payload, headers=headers)
    if response.status_code >= 400:
        raise RuntimeError(f"WhatsApp HTTP {response.status_code}: {response.text[:400]}")
    data = response.json()
    messages = data.get("messages") or []
    message_id = ""
    if messages and isinstance(messages[0], dict):
        message_id = str(messages[0].get("id") or "")
    return {"ok": True, "whatsapp_message_id": message_id, "raw": data}


async def process_pending_sends(
    db: Session,
    cfg: GoogleReviewInviteSettings | None = None,
) -> tuple[int, str]:
    cfg = cfg or get_or_create_settings(db)
    if not cfg.enabled:
        return 0, "Invitaciones desactivadas"
    ready, detail = whatsapp_cloud_ready()
    template_name = (cfg.whatsapp_template_name or "").strip()
    if not ready:
        return 0, detail or "WhatsApp no listo"
    if not template_name:
        return 0, "Falta el nombre de la plantilla de WhatsApp"

    pending = (
        db.query(GoogleReviewInviteLogs)
        .filter(GoogleReviewInviteLogs.status == STATUS_PENDING)
        .order_by(GoogleReviewInviteLogs.id.asc())
        .limit(50)
        .all()
    )
    attempted = 0
    for row in pending:
        phone = normalize_guest_phone(row.guest_phone)
        if not phone:
            row.status = STATUS_SKIPPED_NO_PHONE
            row.error_message = "Sin teléfono"
            db.add(row)
            db.commit()
            continue
        attempted += 1
        try:
            result = await send_whatsapp_template(
                guest_phone=phone,
                template_name=template_name,
                template_language=cfg.whatsapp_template_language or "es",
                write_review_url=row.write_review_url,
                guest_first_name=row.guest_first_name,
            )
            row.status = STATUS_SENT
            row.whatsapp_message_id = str(result.get("whatsapp_message_id") or "")
            row.sent_at = datetime.now(timezone.utc)
            row.error_message = ""
        except Exception as exc:  # noqa: BLE001
            row.status = STATUS_ERROR
            row.error_message = str(exc)[:500]
            logger.exception("WhatsApp review invite failed for log %s", row.id)
        db.add(row)
        db.commit()
    return attempted, ""


async def run_daily_pass(*, force_queue: bool = False) -> dict[str, Any]:
    db = SessionLocal()
    try:
        cfg = get_or_create_settings(db)
        today = date.today()
        # Respect send_after_hours: if > 0 and before that hour locally, still queue
        # for yesterday's late checkouts when the job runs later.
        days = [today]
        if int(cfg.send_after_hours or 0) > 0:
            days.append(today - timedelta(days=1))
        summary: dict[str, Any] = {"runs": []}
        for day in days:
            result = await queue_checkouts(
                db,
                checkout_day=day,
                force_queue=force_queue,
                dry_run=False,
            )
            summary["runs"].append(
                {
                    "checkout_date": str(result["checkout_date"]),
                    "discovered": result["discovered"],
                    "queued": result["queued"],
                    "send_attempted": result["send_attempted"],
                    "send_blocked_reason": result["send_blocked_reason"],
                }
            )
        return summary
    finally:
        db.close()


async def poll_google_review_invites_loop() -> None:
    """Hourly cron. No-ops while enabled=false (default)."""
    logger.info("Google review invite poller started (disabled until settings.enabled)")
    while True:
        try:
            db = SessionLocal()
            try:
                cfg = get_or_create_settings(db)
                enabled = bool(cfg.enabled)
            finally:
                db.close()
            if enabled:
                await run_daily_pass(force_queue=False)
            else:
                logger.debug("Google review invites disabled; skipping pass")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Google review invite poller error")
        await asyncio.sleep(POLL_INTERVAL_SECONDS)
