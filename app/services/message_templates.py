from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.models.message_templates import CHANNEL_EMAIL, CHANNEL_WHATSAPP, MessageTemplates

VALID_CHANNELS = {CHANNEL_WHATSAPP, CHANNEL_EMAIL}

CODE_RE = re.compile(r"^[a-z][a-z0-9_]{1,79}$")

DEFAULT_SEEDS: list[dict[str, Any]] = [
    {
        "channel": CHANNEL_WHATSAPP,
        "code": "google_review_invite",
        "name": "Invitación Google Review (checkout)",
        "trigger_event": "checkout_google_review",
        "body_text": (
            "Hola {guest_first_name}, gracias por hospedarte en Black Cat Hostal. "
            "Si te gustó tu estadía, ¿nos dejas una reseña en Google? {write_review_url}"
        ),
        "whatsapp_meta_template_name": "",
        "whatsapp_template_language": "es",
        "variables_hint": "{guest_first_name}, {write_review_url}",
        "sort_order": 10,
    },
    {
        "channel": CHANNEL_EMAIL,
        "code": "google_review_invite",
        "name": "Invitación Google Review (checkout)",
        "trigger_event": "checkout_google_review",
        "subject": "Gracias por tu estadía en Black Cat Hostal",
        "body_text": (
            "Hola {guest_first_name},\n\n"
            "Gracias por hospedarte en Black Cat Hostal. "
            "Si te gustó tu estadía, nos ayuda mucho una reseña en Google:\n"
            "{write_review_url}\n\n"
            "¡Hasta pronto!\nBlack Cat Hostal"
        ),
        "body_html": (
            "<p>Hola {guest_first_name},</p>"
            "<p>Gracias por hospedarte en Black Cat Hostal. "
            "Si te gustó tu estadía, nos ayuda mucho una "
            '<a href="{write_review_url}">reseña en Google</a>.</p>'
            "<p>¡Hasta pronto!<br/>Black Cat Hostal</p>"
        ),
        "variables_hint": "{guest_first_name}, {write_review_url}",
        "sort_order": 10,
    },
]


def normalize_code(value: str) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    text = re.sub(r"[^a-z0-9_]", "", text)
    return text


def validate_channel(channel: str) -> str:
    value = str(channel or "").strip().lower()
    if value not in VALID_CHANNELS:
        raise ValueError("Canal inválido (whatsapp | email)")
    return value


def validate_code(code: str) -> str:
    value = normalize_code(code)
    if not CODE_RE.match(value):
        raise ValueError(
            "El código debe ser snake_case en inglés (ej. google_review_invite)"
        )
    return value


def ensure_default_templates(db: Session) -> None:
    for seed in DEFAULT_SEEDS:
        exists = (
            db.query(MessageTemplates)
            .filter(
                MessageTemplates.channel == seed["channel"],
                MessageTemplates.code == seed["code"],
            )
            .first()
        )
        if exists:
            continue
        db.add(MessageTemplates(**seed))
    db.commit()


def list_templates(
    db: Session,
    *,
    channel: str | None = None,
    active_only: bool = False,
) -> list[MessageTemplates]:
    ensure_default_templates(db)
    query = db.query(MessageTemplates)
    if channel:
        query = query.filter(MessageTemplates.channel == validate_channel(channel))
    if active_only:
        query = query.filter(MessageTemplates.is_active.is_(True))
    return query.order_by(
        MessageTemplates.channel.asc(),
        MessageTemplates.sort_order.asc(),
        MessageTemplates.id.asc(),
    ).all()


def get_template(db: Session, template_id: int) -> MessageTemplates:
    row = db.get(MessageTemplates, int(template_id))
    if not row:
        raise ValueError("Plantilla no encontrada")
    return row


def get_template_by_code(
    db: Session,
    *,
    channel: str,
    code: str,
    active_only: bool = True,
) -> MessageTemplates | None:
    query = db.query(MessageTemplates).filter(
        MessageTemplates.channel == validate_channel(channel),
        MessageTemplates.code == normalize_code(code),
    )
    if active_only:
        query = query.filter(MessageTemplates.is_active.is_(True))
    return query.first()


def create_template(db: Session, payload: dict[str, Any]) -> MessageTemplates:
    channel = validate_channel(str(payload.get("channel") or ""))
    code = validate_code(str(payload.get("code") or ""))
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("El nombre es obligatorio")

    exists = (
        db.query(MessageTemplates)
        .filter(MessageTemplates.channel == channel, MessageTemplates.code == code)
        .first()
    )
    if exists:
        raise ValueError("Ya existe una plantilla con ese código en este canal")

    row = MessageTemplates(
        channel=channel,
        code=code,
        name=name,
        trigger_event=str(payload.get("trigger_event") or "").strip() or code,
        subject=str(payload.get("subject") or "").strip(),
        body_text=str(payload.get("body_text") or "").strip(),
        body_html=str(payload.get("body_html") or "").strip(),
        whatsapp_meta_template_name=str(payload.get("whatsapp_meta_template_name") or "").strip(),
        whatsapp_template_language=str(payload.get("whatsapp_template_language") or "es").strip()
        or "es",
        variables_hint=str(payload.get("variables_hint") or "").strip(),
        sort_order=int(payload.get("sort_order") or 0),
        is_active=bool(payload.get("is_active", True)),
    )
    if channel == CHANNEL_EMAIL and not row.subject:
        raise ValueError("El asunto es obligatorio para plantillas de correo")
    if channel == CHANNEL_WHATSAPP and not row.body_text and not row.whatsapp_meta_template_name:
        raise ValueError("Indicá el texto o el nombre de plantilla Meta de WhatsApp")

    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def update_template(
    db: Session,
    template_id: int,
    payload: dict[str, Any],
) -> MessageTemplates:
    row = get_template(db, template_id)
    data = {k: v for k, v in payload.items() if v is not None}

    if "code" in data:
        new_code = validate_code(str(data["code"]))
        clash = (
            db.query(MessageTemplates)
            .filter(
                MessageTemplates.channel == row.channel,
                MessageTemplates.code == new_code,
                MessageTemplates.id != row.id,
            )
            .first()
        )
        if clash:
            raise ValueError("Ya existe una plantilla con ese código en este canal")
        row.code = new_code

    if "name" in data:
        name = str(data["name"] or "").strip()
        if not name:
            raise ValueError("El nombre es obligatorio")
        row.name = name

    for key in (
        "trigger_event",
        "subject",
        "body_text",
        "body_html",
        "whatsapp_meta_template_name",
        "whatsapp_template_language",
        "variables_hint",
    ):
        if key in data:
            value = str(data[key] or "").strip()
            if key == "whatsapp_template_language" and not value:
                value = "es"
            setattr(row, key, value)

    if "sort_order" in data:
        row.sort_order = int(data["sort_order"] or 0)
    if "is_active" in data:
        row.is_active = bool(data["is_active"])

    if row.channel == CHANNEL_EMAIL and not (row.subject or "").strip():
        raise ValueError("El asunto es obligatorio para plantillas de correo")

    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def delete_template(db: Session, template_id: int) -> None:
    row = get_template(db, template_id)
    db.delete(row)
    db.commit()
