"""Email-based room booking dispatch (replaces broken FNS web scraper create)."""

from __future__ import annotations

import html
import json
import re
import uuid
from datetime import datetime
from typing import Any

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.mail_accounts import MailAccounts
from app.services.mailer import MailSendError, send_html_email

DEFAULT_BOOKING_RECIPIENT_EMAIL = "reservas@blackcathostal.com"
SETTINGS_FILE = settings.uploads_dir / "cache" / "booking_email_settings.json"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def get_booking_recipient_email() -> str:
    try:
        if SETTINGS_FILE.exists():
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                saved = str(data.get("recipient_email") or "").strip()
                if saved and _EMAIL_RE.match(saved):
                    return saved
    except (OSError, json.JSONDecodeError):
        pass
    return DEFAULT_BOOKING_RECIPIENT_EMAIL


def set_booking_recipient_email(email: str) -> str:
    cleaned = str(email or "").strip()
    if not cleaned or not _EMAIL_RE.match(cleaned):
        raise ValueError("Ingresa un correo electrónico válido.")
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(
        json.dumps({"recipient_email": cleaned}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cleaned


def _pick_outbound_mail_account() -> MailAccounts | None:
    db = SessionLocal()
    try:
        accounts = (
            db.query(MailAccounts)
            .filter(MailAccounts.is_active.is_(True))
            .order_by(MailAccounts.is_default.desc(), MailAccounts.id.asc())
            .all()
        )
        if not accounts:
            return None
        for account in accounts:
            email = (account.email or "").lower()
            if "reservas" in email or "blackcathostal" in email:
                return account
        return accounts[0]
    finally:
        db.close()


def _nights_between(start_date: str, end_date: str) -> int:
    try:
        d1 = datetime.strptime(start_date[:10], "%Y-%m-%d").date()
        d2 = datetime.strptime(end_date[:10], "%Y-%m-%d").date()
        return max(1, (d2 - d1).days)
    except ValueError:
        return 1


def send_booking_request_email(
    *,
    start_date: str,
    end_date: str,
    room_type_code: str,
    rate_plan_code: str = "0",
    amount_after_tax: str | float | int,
    currency: str = "CLP",
    units: int = 1,
    adults: int = 2,
    children: int = 0,
    guest_first_name: str,
    guest_last_name: str,
    guest_document: str = "",
    guest_document_type: str = "",
    guest_email: str = "",
    guest_phone: str = "",
    remarks: str = "",
    day_rates: list[dict[str, str]] | None = None,
    external_id: str | None = None,
    channel: str | None = None,
) -> dict[str, Any]:
    """Send a structured reservation email to the configured hostel booking address."""
    del day_rates
    from app.services.booking_channel import (
        BookingChannelError,
        infer_document_type,
        normalize_document,
    )

    start = str(start_date or "").strip()
    end = str(end_date or "").strip()
    room_code = str(room_type_code or "").strip()
    first = str(guest_first_name or "").strip()
    last = str(guest_last_name or "").strip()
    if not all([start, end, room_code, first, last]):
        raise BookingChannelError(
            "Faltan datos obligatorios: fechas, habitación, nombre y apellido."
        )

    account = _pick_outbound_mail_account()
    if not account:
        raise BookingChannelError(
            "No hay una cuenta de correo saliente activa en Configuraciones · Correos."
        )

    recipient = get_booking_recipient_email()
    booking_id = str(external_id or f"BC-MAIL-{uuid.uuid4().hex[:8].upper()}").strip()
    full_name = f"{first} {last}".strip()
    doc = str(guest_document or "").strip()
    doc_type = infer_document_type(doc, guest_document_type)
    nights = _nights_between(start, end)
    cur = (str(currency or "CLP").strip().upper() or "CLP")
    total = str(amount_after_tax).strip()
    src_channel = str(channel or "whatsapp").strip() or "whatsapp"
    email_clean = str(guest_email or "").strip()
    phone_clean = str(guest_phone or "").strip()
    notes = str(remarks or "").strip()

    def esc(val: Any) -> str:
        return html.escape(str(val or "-"))

    subject = f"Nueva solicitud de reserva [{booking_id}] - {full_name} ({start} al {end})"
    html_body = f"""
    <div style="font-family: Arial, sans-serif; color: #1f2937; max-width: 640px;">
      <h2 style="color: #111827; margin-bottom: 4px;">Nueva solicitud de reserva ({esc(src_channel.upper())})</h2>
      <p style="color: #6b7280; margin-top: 0;">Código de referencia: <strong>{esc(booking_id)}</strong></p>

      <h3 style="margin-top: 20px; border-bottom: 1px solid #e5e7eb; padding-bottom: 4px;">Detalle de la estadía</h3>
      <table style="width: 100%; border-collapse: collapse;">
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Check-in:</strong></td><td style="padding: 6px 0;">{esc(start)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Check-out:</strong></td><td style="padding: 6px 0;">{esc(end)} ({nights} noches)</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Tipo habitación (código):</strong></td><td style="padding: 6px 0;">{esc(room_code)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Unidades:</strong></td><td style="padding: 6px 0;">{esc(units)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Huéspedes:</strong></td><td style="padding: 6px 0;">{esc(adults)} adultos / {esc(children)} niños</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Total estimado:</strong></td><td style="padding: 6px 0;"><strong>{esc(cur)} {esc(total)}</strong></td></tr>
      </table>

      <h3 style="margin-top: 20px; border-bottom: 1px solid #e5e7eb; padding-bottom: 4px;">Datos del huésped</h3>
      <table style="width: 100%; border-collapse: collapse;">
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Nombre:</strong></td><td style="padding: 6px 0;">{esc(full_name)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Documento:</strong></td><td style="padding: 6px 0;">{esc(doc_type)} {esc(doc)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Correo:</strong></td><td style="padding: 6px 0;">{esc(email_clean)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Teléfono:</strong></td><td style="padding: 6px 0;">{esc(phone_clean)}</td></tr>
        <tr><td style="padding: 6px 0; color: #4b5563;"><strong>Observaciones:</strong></td><td style="padding: 6px 0;">{esc(notes)}</td></tr>
      </table>
    </div>
    """

    try:
        send_html_email(
            account,
            to_email=recipient,
            subject=subject,
            html_body=html_body,
            reply_to=email_clean,
        )
    except MailSendError as exc:
        raise BookingChannelError(
            f"No pude enviar el correo de reserva a {recipient}: {exc}"
        ) from exc

    return {
        "ok": True,
        "booking_id": booking_id,
        "fns_id": booking_id,
        "start_date": start,
        "end_date": end,
        "room_type_code": room_code,
        "rate_plan_code": str(rate_plan_code or "0"),
        "amount_after_tax": total,
        "currency": cur,
        "guest_first_name": first,
        "guest_last_name": last,
        "guest_document": doc,
        "guest_document_type": doc_type,
        "guest_document_normalized": normalize_document(doc),
        "guest_email": email_clean,
        "guest_phone": phone_clean,
        "guest": full_name,
        "status": "Requested",
        "source": "email",
        "recipient_email": recipient,
        "channel_id": src_channel,
    }
