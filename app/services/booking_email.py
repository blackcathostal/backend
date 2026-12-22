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

    wa_digits = re.sub(r"\D", "", phone_clean)
    wa_button = (
        f'<a href="https://wa.me/{wa_digits}" '
        'style="display:inline-block;padding:12px 22px;background:#16a34a;color:#ffffff;'
        'text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;">'
        "Responder al huésped por WhatsApp</a>"
        if wa_digits
        else ""
    )

    subject = f"Nueva solicitud de reserva [{booking_id}] - {full_name} ({start} al {end})"
    html_body = f"""
    <div style="margin:0;padding:24px 12px;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#1f2937;">
      <div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e5e7eb;box-shadow:0 8px 24px rgba(17,24,39,0.08);">
        <div style="background:#141414;padding:26px 28px;text-align:center;border-bottom:3px solid #c8a26a;">
          <img src="https://blackcathostal.com/cappa/img/logo.png" alt="Black Cat Hostal Boutique" style="max-height:54px;margin-bottom:10px;" />
          <div style="color:#c8a26a;font-size:12px;letter-spacing:2px;text-transform:uppercase;font-weight:700;">
            Nueva Solicitud de Reserva · {esc(src_channel.upper())}
          </div>
          <div style="color:#ffffff;font-size:20px;font-weight:700;margin-top:6px;">
            Ref. {esc(booking_id)}
          </div>
        </div>

        <div style="padding:24px 28px;">
          <div style="background:#faf7f2;border:1px solid #eadcc6;border-radius:10px;padding:16px 18px;margin-bottom:22px;">
            <div style="font-size:12px;color:#8a6b3e;text-transform:uppercase;letter-spacing:1px;font-weight:700;">
              Total estimado ({nights} {"noche" if nights == 1 else "noches"})
            </div>
            <div style="font-size:24px;font-weight:800;color:#141414;margin-top:4px;">
              {esc(cur)} {esc(total)}
            </div>
          </div>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Detalle de la estadía
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Check-in</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(start)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Check-out</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(end)} ({nights} {"noche" if nights == 1 else "noches"})</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Habitación (código)</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(room_code)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Unidades</td><td style="padding:7px 0;color:#111827;">{esc(units)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Huéspedes</td><td style="padding:7px 0;color:#111827;">{esc(adults)} adultos / {esc(children)} niños</td></tr>
          </table>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Datos del huésped
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Nombre completo</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(full_name)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Documento</td><td style="padding:7px 0;color:#111827;">{esc(doc_type)} {esc(doc)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Correo electrónico</td><td style="padding:7px 0;color:#111827;">{esc(email_clean)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Teléfono</td><td style="padding:7px 0;color:#111827;">{esc(phone_clean)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Observaciones</td><td style="padding:7px 0;color:#111827;">{esc(notes)}</td></tr>
          </table>

          {f'<div style="text-align:center;margin:24px 0 8px;">{wa_button}</div>' if wa_button else ''}
        </div>

        <div style="background:#f9fafb;padding:14px 24px;text-align:center;font-size:12px;color:#6b7280;border-top:1px solid #e5e7eb;">
          Black Cat Hostal Boutique · Compañía de Jesús 1921, Barrio Brasil, Santiago
        </div>
      </div>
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


def send_booking_cancellation_email(
    *,
    booking_id: str,
    start_date: str = "",
    end_date: str = "",
    room_type_code: str = "",
    amount_after_tax: str | float | int = "",
    currency: str = "CLP",
    guest_first_name: str = "",
    guest_last_name: str = "",
    guest_document: str = "",
    guest_document_type: str = "",
    guest_email: str = "",
    guest_phone: str = "",
    reason: str = "",
    channel: str | None = None,
) -> dict[str, Any]:
    """Send a structured booking cancellation email to the configured hostel address."""
    from app.services.booking_channel import BookingChannelError, infer_document_type

    bid = str(booking_id or "").strip()
    if not bid:
        raise BookingChannelError("Falta booking_id para cancelar la reserva.")

    account = _pick_outbound_mail_account()
    if not account:
        raise BookingChannelError(
            "No hay una cuenta de correo saliente activa en Configuraciones · Correos."
        )

    recipient = get_booking_recipient_email()
    full_name = f"{str(guest_first_name or '').strip()} {str(guest_last_name or '').strip()}".strip() or "Huésped"
    doc = str(guest_document or "").strip()
    doc_type = infer_document_type(doc, guest_document_type)
    start = str(start_date or "").strip()
    end = str(end_date or "").strip()
    cur = (str(currency or "CLP").strip().upper() or "CLP")
    total = str(amount_after_tax or "").strip()
    src_channel = str(channel or "whatsapp").strip() or "whatsapp"
    email_clean = str(guest_email or "").strip()
    phone_clean = str(guest_phone or "").strip()
    reason_clean = str(reason or "Cancelación solicitada por el huésped").strip()

    def esc(val: Any) -> str:
        return html.escape(str(val or "-"))

    wa_digits = re.sub(r"\D", "", phone_clean)
    wa_button = (
        f'<a href="https://wa.me/{wa_digits}" '
        'style="display:inline-block;padding:12px 22px;background:#16a34a;color:#ffffff;'
        'text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;">'
        "Responder al huésped por WhatsApp</a>"
        if wa_digits
        else ""
    )

    subject = f"Solicitud de cancelación de reserva [{bid}] - {full_name}"
    html_body = f"""
    <div style="margin:0;padding:24px 12px;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#1f2937;">
      <div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e5e7eb;box-shadow:0 8px 24px rgba(17,24,39,0.08);">
        <div style="background:#141414;padding:26px 28px;text-align:center;border-bottom:3px solid #dc2626;">
          <img src="https://blackcathostal.com/cappa/img/logo.png" alt="Black Cat Hostal Boutique" style="max-height:54px;margin-bottom:10px;" />
          <div style="color:#f87171;font-size:12px;letter-spacing:2px;text-transform:uppercase;font-weight:700;">
            Solicitud de Cancelación · {esc(src_channel.upper())}
          </div>
          <div style="color:#ffffff;font-size:20px;font-weight:700;margin-top:6px;">
            Ref. {esc(bid)}
          </div>
        </div>

        <div style="padding:24px 28px;">
          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Reserva a cancelar
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Código reserva</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(bid)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Check-in</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(start)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Check-out</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(end)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Habitación (código)</td><td style="padding:7px 0;color:#111827;">{esc(room_type_code)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Monto</td><td style="padding:7px 0;color:#111827;">{esc(cur)} {esc(total) if total else '-'}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Motivo</td><td style="padding:7px 0;color:#111827;">{esc(reason_clean)}</td></tr>
          </table>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Datos del huésped
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Nombre completo</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(full_name)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Documento</td><td style="padding:7px 0;color:#111827;">{esc(doc_type)} {esc(doc)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Correo electrónico</td><td style="padding:7px 0;color:#111827;">{esc(email_clean)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Teléfono</td><td style="padding:7px 0;color:#111827;">{esc(phone_clean)}</td></tr>
          </table>

          {f'<div style="text-align:center;margin:24px 0 8px;">{wa_button}</div>' if wa_button else ''}
        </div>

        <div style="background:#f9fafb;padding:14px 24px;text-align:center;font-size:12px;color:#6b7280;border-top:1px solid #e5e7eb;">
          Black Cat Hostal Boutique · Compañía de Jesús 1921, Barrio Brasil, Santiago
        </div>
      </div>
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
            f"No pude enviar el correo de cancelación a {recipient}: {exc}"
        ) from exc

    return {
        "ok": True,
        "booking_id": bid,
        "fns_id": bid,
        "status": "Cancel",
        "start_date": start,
        "end_date": end,
        "guest": full_name,
        "source": "email",
        "recipient_email": recipient,
        "message": f"Solicitud de cancelación de la reserva {bid} enviada ({start} al {end}).",
    }


def send_booking_update_email(
    *,
    old_booking_id: str,
    old_start_date: str = "",
    old_end_date: str = "",
    old_room_type_code: str = "",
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
    channel: str | None = None,
) -> dict[str, Any]:
    """Send a structured booking update/modification email to the configured hostel address."""
    from app.services.booking_channel import (
        BookingChannelError,
        infer_document_type,
        normalize_document,
    )

    old_bid = str(old_booking_id or "").strip()
    start = str(start_date or "").strip()
    end = str(end_date or "").strip()
    room_code = str(room_type_code or "").strip()
    first = str(guest_first_name or "").strip()
    last = str(guest_last_name or "").strip()
    if not all([old_bid, start, end, room_code, first, last]):
        raise BookingChannelError(
            "Faltan datos obligatorios para actualizar la reserva."
        )

    account = _pick_outbound_mail_account()
    if not account:
        raise BookingChannelError(
            "No hay una cuenta de correo saliente activa en Configuraciones · Correos."
        )

    recipient = get_booking_recipient_email()
    new_booking_id = f"BC-MAIL-{uuid.uuid4().hex[:8].upper()}"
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

    wa_digits = re.sub(r"\D", "", phone_clean)
    wa_button = (
        f'<a href="https://wa.me/{wa_digits}" '
        'style="display:inline-block;padding:12px 22px;background:#16a34a;color:#ffffff;'
        'text-decoration:none;border-radius:8px;font-weight:700;font-size:14px;">'
        "Responder al huésped por WhatsApp</a>"
        if wa_digits
        else ""
    )

    subject = f"Solicitud de actualización de reserva [{old_bid} → {new_booking_id}] - {full_name}"
    html_body = f"""
    <div style="margin:0;padding:24px 12px;background:#f3f4f6;font-family:Arial,Helvetica,sans-serif;color:#1f2937;">
      <div style="max-width:640px;margin:0 auto;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #e5e7eb;box-shadow:0 8px 24px rgba(17,24,39,0.08);">
        <div style="background:#141414;padding:26px 28px;text-align:center;border-bottom:3px solid #f59e0b;">
          <img src="https://blackcathostal.com/cappa/img/logo.png" alt="Black Cat Hostal Boutique" style="max-height:54px;margin-bottom:10px;" />
          <div style="color:#fbbf24;font-size:12px;letter-spacing:2px;text-transform:uppercase;font-weight:700;">
            Solicitud de Actualización de Reserva · {esc(src_channel.upper())}
          </div>
          <div style="color:#ffffff;font-size:18px;font-weight:700;margin-top:6px;">
            {esc(old_bid)} → {esc(new_booking_id)}
          </div>
        </div>

        <div style="padding:24px 28px;">
          <div style="background:#faf7f2;border:1px solid #eadcc6;border-radius:10px;padding:16px 18px;margin-bottom:22px;">
            <div style="font-size:12px;color:#8a6b3e;text-transform:uppercase;letter-spacing:1px;font-weight:700;">
              Nuevo total estimado ({nights} {"noche" if nights == 1 else "noches"})
            </div>
            <div style="font-size:24px;font-weight:800;color:#141414;margin-top:4px;">
              {esc(cur)} {esc(total)}
            </div>
          </div>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Reserva anterior (a reemplazar)
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Código anterior</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(old_bid)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Fechas anteriores</td><td style="padding:7px 0;color:#111827;">{esc(old_start_date)} al {esc(old_end_date)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Habitación anterior</td><td style="padding:7px 0;color:#111827;">{esc(old_room_type_code)}</td></tr>
          </table>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Nueva estadía solicitada
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Check-in</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(start)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Check-out</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(end)} ({nights} {"noche" if nights == 1 else "noches"})</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Habitación (código)</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(room_code)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Unidades</td><td style="padding:7px 0;color:#111827;">{esc(units)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Huéspedes</td><td style="padding:7px 0;color:#111827;">{esc(adults)} adultos / {esc(children)} niños</td></tr>
          </table>

          <h3 style="margin:0 0 10px;font-size:15px;color:#141414;border-bottom:1px solid #e5e7eb;padding-bottom:6px;">
            Datos del huésped
          </h3>
          <table style="width:100%;border-collapse:collapse;margin-bottom:22px;font-size:14px;">
            <tr><td style="padding:7px 0;color:#6b7280;width:42%;">Nombre completo</td><td style="padding:7px 0;font-weight:600;color:#111827;">{esc(full_name)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Documento</td><td style="padding:7px 0;color:#111827;">{esc(doc_type)} {esc(doc)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Correo electrónico</td><td style="padding:7px 0;color:#111827;">{esc(email_clean)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Teléfono</td><td style="padding:7px 0;color:#111827;">{esc(phone_clean)}</td></tr>
            <tr><td style="padding:7px 0;color:#6b7280;">Observaciones</td><td style="padding:7px 0;color:#111827;">{esc(notes)}</td></tr>
          </table>

          {f'<div style="text-align:center;margin:24px 0 8px;">{wa_button}</div>' if wa_button else ''}
        </div>

        <div style="background:#f9fafb;padding:14px 24px;text-align:center;font-size:12px;color:#6b7280;border-top:1px solid #e5e7eb;">
          Black Cat Hostal Boutique · Compañía de Jesús 1921, Barrio Brasil, Santiago
        </div>
      </div>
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
            f"No pude enviar el correo de actualización de reserva a {recipient}: {exc}"
        ) from exc

    return {
        "ok": True,
        "booking_id": new_booking_id,
        "fns_id": new_booking_id,
        "old_booking_id": old_bid,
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
        "status": "Updated",
        "source": "email",
        "recipient_email": recipient,
        "channel_id": src_channel,
    }
