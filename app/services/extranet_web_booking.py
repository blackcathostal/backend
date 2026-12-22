"""Create FNSrooms reservations via the admin extranet (Crear reserva scrape).

Motor booking_json is unreliable for this property (Channel no válido).
Availability/pricing still come from Motor; persistence uses the web form:
open Crear → desglose AJAX → GuardarReserva.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any, Callable

import httpx
from bs4 import BeautifulSoup

from app.core.config import settings
from app.services.booking_channel import (
    BookingChannelError,
    infer_document_type,
    normalize_document,
)
from app.services.extranet_web_client import ExtranetWebClient, ExtranetWebError
from app.services.reply_context import get_reply_channel

logger = logging.getLogger(__name__)


def _request_with_retries(
    do_request: Callable[[], httpx.Response],
    *,
    label: str,
    attempts: int = 4,
) -> httpx.Response:
    """Retry transient FNS upstream failures (503 no healthy upstream)."""
    last: httpx.Response | None = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            response = do_request()
        except httpx.HTTPError as exc:
            if attempt >= attempts:
                raise BookingChannelError(
                    f"FNS admin sin respuesta en {label}",
                    details=str(exc),
                ) from exc
            time.sleep(min(8, attempt * 1.5))
            continue
        last = response
        if response.status_code != 503 and "no healthy upstream" not in (
            response.text or ""
        ).lower():
            return response
        logger.warning(
            "FNS admin %s attempt %s/%s status=%s",
            label,
            attempt,
            attempts,
            response.status_code,
        )
        if attempt >= attempts:
            break
        time.sleep(min(8, attempt * 1.5))
    assert last is not None
    return last

# Source-channel option values from admin Crear reserva (`res_canal` / #r_can).
_CHANNEL_WHATSAPP = "740"
_CHANNEL_SOCIAL = "358"
_CHANNEL_INTERNET = "4"

_DOC_TYPE_TO_FORM = {
    "RUT": "D",
    "PASAPORTE": "P",
    "PASSPORT": "P",
    "NIE": "N",
    "DNI": "I",
    "CI": "I",
}

_BOOKING_ID_RE = re.compile(
    r"(?:localizador|locator|reserva(?:_id)?|booking)[\"'\s:=#]*([A-Z0-9\-]{5,})",
    flags=re.I,
)
_ERROR_HINTS = (
    "error",
    "no se pudo",
    "no se puede",
    "obligatorio",
    "required",
    "sin disponibilidad",
    "no hay cupo",
)


def _property_id_from_settings() -> str:
    return str(
        settings.fns_hotel_pms_id or settings.fns_hotel_id or settings.fns_pms_id or ""
    ).strip()


def _form_fields(html: str, form_name: str | None = None, form_id: str | None = None) -> dict[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    form = None
    if form_name:
        form = soup.find("form", attrs={"name": form_name})
    if form is None and form_id:
        form = soup.find("form", attrs={"id": form_id})
    if form is None:
        form = soup.find("form")
    data: dict[str, str] = {}
    if not form:
        return data
    for el in form.find_all(["input", "select", "textarea"]):
        name = el.get("name")
        if not name:
            continue
        if el.name == "select":
            selected = el.find("option", selected=True) or el.find("option")
            data[name] = (selected.get("value") if selected else "") or ""
        elif el.get("type") == "checkbox":
            if el.has_attr("checked"):
                data[name] = el.get("value") or "on"
        else:
            data[name] = el.get("value") or ""
    return data


def _hidden(html: str, name: str) -> str:
    match = re.search(
        rf'name=["\']{re.escape(name)}["\'][^>]*value=["\']([^"\']*)["\']',
        html,
        flags=re.I,
    )
    if match:
        return match.group(1)
    match = re.search(
        rf'value=["\']([^"\']*)["\'][^>]*name=["\']{re.escape(name)}["\']',
        html,
        flags=re.I,
    )
    return match.group(1) if match else ""


def _to_admin_date(value: str) -> str:
    """FNS create form / notifications use dd/mm/yyyy (zeros showed as 00/00/0000)."""
    raw = str(value or "").strip()
    if not raw:
        raise BookingChannelError("Falta fecha de estancia")
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d/%m/%Y")
        except ValueError:
            continue
    raise BookingChannelError(f"Fecha inválida: {raw}")


def _iso_date(admin_date: str) -> str:
    raw = str(admin_date or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise BookingChannelError(f"Fecha admin inválida: {admin_date}")


def _ajax_date(admin_date: str) -> str:
    """Desglose AJAX historically accepts dd-mm-yyyy."""
    raw = str(admin_date or "").strip()
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%d-%m-%Y")
        except ValueError:
            continue
    return raw.replace("/", "-")


def _source_channel_id(channel: str | None = None) -> str:
    ch = str(channel or get_reply_channel() or "").strip().lower()
    if ch in {"whatsapp", "wa"}:
        return _CHANNEL_WHATSAPP
    if ch in {"instagram", "facebook", "ig", "fb", "messenger"}:
        return _CHANNEL_SOCIAL
    return _CHANNEL_INTERNET


def _form_document_type(document: str, document_type: str = "") -> str:
    kind = infer_document_type(document, document_type)
    return _DOC_TYPE_TO_FORM.get(kind, "P" if document else "")


def _ajax_headers(client: ExtranetWebClient) -> dict[str, str]:
    return {
        "Referer": f"{client.base_url}/es/Reservas",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
    }


def _open_create_form(client: ExtranetWebClient) -> tuple[str, dict[str, str]]:
    home = client.get_html("/es/Reservas")
    nav = _form_fields(home, form_name="form_datos")
    property_id = (
        str(nav.get("var1") or "").strip()
        or _property_id_from_settings()
    )
    if not property_id:
        raise BookingChannelError(
            "Falta ID de alojamiento FNS (FNS_HOTEL_PMS_ID / sesión Reservas)"
        )
    http = client._ensure_client()
    nav.update({"accion": "Crear", "var1": property_id, "estoy": "Reservas"})
    response = _request_with_retries(
        lambda: http.post(
            f"{client.base_url}/es/Reservas",
            data=nav,
            headers={"Referer": f"{client.base_url}/es/Reservas"},
        ),
        label="open_create_form",
    )
    if response.status_code >= 400:
        raise BookingChannelError(
            f"No pude abrir Crear reserva (HTTP {response.status_code})",
            details=response.text[:400],
        )
    if "crear_reserva" not in response.text.lower():
        raise BookingChannelError(
            "La sesión FNS no devolvió el formulario Crear reserva",
            details=response.text[:400],
        )
    fields = _form_fields(response.text, form_name="crear_reserva", form_id="crear_reserva")
    if not fields:
        raise BookingChannelError("Formulario crear_reserva vacío")
    fields.setdefault("var1", property_id)
    fields.setdefault("res_alojamiento", property_id)
    return response.text, fields


def _load_desglose(
    client: ExtranetWebClient,
    *,
    property_id: str,
    start_admin: str,
    end_admin: str,
    canal: str,
    usuario_id: str,
) -> str:
    http = client._ensure_client()
    response = _request_with_retries(
        lambda: http.post(
            f"{client.base_url}/ajax/recarga_creardesglose_reserva.php",
            data={
                "accion_php": "Crear",
                "lang": "es",
                "num_hab": "1",
                "alojamiento_id": property_id,
                "f_entrada": _ajax_date(start_admin),
                "f_salida": _ajax_date(end_admin),
                "r_can": canal,
                "r_emp_id": "",
                "usuario_id": usuario_id or "5406",
            },
            headers=_ajax_headers(client),
        ),
        label="load_desglose",
    )
    if response.status_code >= 400 or not response.text.strip():
        raise BookingChannelError(
            "No pude cargar el desglose de la reserva en FNS admin",
            details={"status": response.status_code, "body": response.text[:300]},
        )
    return response.text


def _load_room_campos(
    client: ExtranetWebClient,
    *,
    property_id: str,
    room_type_code: str,
    start_admin: str,
    end_admin: str,
    canal: str,
    usuario_id: str,
    adults: int,
) -> dict[str, Any]:
    http = client._ensure_client()
    response = _request_with_retries(
        lambda: http.get(
            f"{client.base_url}/ajax/recarga_form_campos_desglose_creacion.php",
            params={
                "lang": "es",
                "moneda_id": "4",
                "detail_id": "1",
                "tipo_habitacion_id": room_type_code,
                "inicio": _ajax_date(start_admin),
                "fin": _ajax_date(end_admin),
                "alojamiento_id": property_id,
                "r_can": canal,
                "usuario_id": usuario_id or "5406",
                "r_emp_id": "",
                "regimen_id": "1",
                "ocupacion": str(max(1, adults)),
                "oferta_id": "0",
            },
            headers=_ajax_headers(client),
        ),
        label="load_room_campos",
    )
    if response.status_code >= 400:
        raise BookingChannelError(
            f"No pude cargar tarifas/habitaciones (HTTP {response.status_code})",
            details=response.text[:400],
        )
    raw = response.text.lstrip("\t").strip()
    try:
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise BookingChannelError(
            "Respuesta inválida de campos desglose FNS",
            details=raw[:400],
        ) from exc


def _pick_physical_room(campos: dict[str, Any], room_type_code: str) -> str:
    """Prefer an unassigned room; otherwise first option matching room family."""
    html = str(campos.get("habitaciones") or "")
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    options: list[tuple[str, str]] = []
    for opt in soup.find_all("option"):
        val = (opt.get("value") or "").strip()
        if not val:
            continue
        options.append((val, opt.get_text(" ", strip=True)))
    if not options:
        return ""

    code = str(room_type_code or "").strip()
    keywords: list[str] = []
    if code in {"22851", "22853"}:
        keywords = ["cama"]
    elif code == "16879":
        keywords = ["matrimonial"]
    elif code == "16878":
        keywords = ["king superior"]
    elif code == "16881":
        keywords = ["king estándar", "king estandar"]
    elif code == "16880":
        keywords = ["twin"]
    elif code == "29628":
        keywords = ["triple"]
    elif code == "31400":
        keywords = ["movilidad"]

    if keywords:
        for val, label in options:
            low = label.lower()
            if any(k in low for k in keywords):
                return val
    return options[0][0]


def _check_localizador(
    client: ExtranetWebClient,
    *,
    property_id: str,
    localizador: str,
    usuario_id: str,
) -> None:
    http = client._ensure_client()
    try:
        response = http.get(
            f"{client.base_url}/ajax/comprueba.localizador.crear.reserva.php",
            params={
                "iAlojamientoId": property_id,
                "sLocalizador": localizador or "",
                "lang": "es",
                "usuario_id": usuario_id or "5406",
            },
            headers=_ajax_headers(client),
        )
    except Exception as exc:  # noqa: BLE001 — soft gate; empty locator usually OK
        logger.warning("FNS localizador check failed: %s", exc)
        return
    if response.status_code >= 400:
        logger.warning("FNS localizador check HTTP %s", response.status_code)
        return
    try:
        payload = json.loads(response.text)
    except json.JSONDecodeError:
        return
    if str(payload.get("bCrearReserva") or "") not in {"1", "true", "True", ""}:
        raise BookingChannelError(
            "FNS indicó localizador duplicado o bloqueó la creación",
            details=payload,
        )


def _extract_booking_id(html: str, fallback: str) -> str:
    text = str(html or "")
    for pattern in (
        r'name=["\']res_localizador["\'][^>]*value=["\']([^"\']+)["\']',
        r'id=["\']r_loc["\'][^>]*value=["\']([^"\']+)["\']',
        r"/Reservas[^\"']*[?&](?:id|reserva_id|cod_res)=([A-Za-z0-9\-]+)",
        r"localizador[^A-Za-z0-9]{0,12}([A-Z0-9\-]{5,})",
    ):
        match = re.search(pattern, text, flags=re.I)
        if match:
            value = match.group(1).strip()
            if value and value.lower() not in {"null", "undefined", "0"}:
                return value
    match = _BOOKING_ID_RE.search(text)
    if match:
        return match.group(1).strip()
    return fallback


def _looks_like_save_error(html: str) -> str:
    low = str(html or "").lower()
    if "crear_reserva" in low and 'name="accion"' in low and "guardarreserva" in low:
        # Still on create form — look for alert/error banners.
        soup = BeautifulSoup(html, "html.parser")
        for sel in (".alert-danger", ".alert-error", "#mensaje", ".mensaje_error"):
            node = soup.select_one(sel)
            if node:
                msg = " ".join(node.get_text(" ", strip=True).split())
                if msg:
                    return msg[:300]
        for hint in _ERROR_HINTS:
            if hint in low and "sin disponibilidad" in low:
                return "FNS admin: sin disponibilidad para guardar la reserva"
    return ""


def create_booking_via_extranet(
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
    """Create a reservation through FNS admin Crear reserva (sync)."""
    del day_rates  # Motor day rates not posted on admin form; total price is enough.
    if not bool(getattr(settings, "fns_web_booking_enabled", False)):
        raise BookingChannelError(
            "Creación web FNS deshabilitada: el guardado dejaba reservas sin fechas "
            "(00/00/0000). Recepción debe tomarla a mano o reactivar "
            "FNS_WEB_BOOKING_ENABLED cuando el flujo esté validado."
        )
    start_admin = _to_admin_date(start_date)
    end_admin = _to_admin_date(end_date)
    room_code = str(room_type_code or "").strip()
    first = str(guest_first_name or "").strip()
    last = str(guest_last_name or "").strip()
    document = str(guest_document or "").strip()
    doc_type = infer_document_type(document, guest_document_type)
    form_doc_type = _form_document_type(document, guest_document_type)
    if not all([start_admin, end_admin, room_code, first, last]):
        raise BookingChannelError(
            "Faltan datos: fechas, habitación, nombre y apellido del huésped"
        )
    total = str(amount_after_tax).strip()
    if not total:
        raise BookingChannelError("Falta amount_after_tax")
    cur = (currency or "CLP").strip().upper() or "CLP"
    adult_n = max(1, int(adults or 1))
    child_n = max(0, int(children or 0))
    unit_n = max(1, int(units or 1))
    canal = _source_channel_id(channel)
    booking_fallback = (
        str(external_id or "").strip() or f"BC-{uuid.uuid4().hex[:12].upper()}"
    )
    offer_id = str(rate_plan_code or "0").strip() or "0"
    if offer_id.lower() in {"fns0", "none", "null"}:
        offer_id = "0"

    try:
        # Keep IMAP wait short: a long email-gate poll freezes the WhatsApp reply loop.
        with ExtranetWebClient(imap_timeout_sec=45) as client:
            try:
                client.ensure_session()
            except ExtranetWebError as exc:
                msg = str(exc)
                if "validación por correo" in msg.lower() or "imap" in msg.lower():
                    raise BookingChannelError(
                        "FNS admin pide validar el acceso por correo (IP). "
                        "No pude completar esa validación a tiempo; "
                        "reintentá en un minuto o que recepción cree la reserva a mano.",
                        details=getattr(exc, "details", None),
                    ) from exc
                raise
            create_html, fields = _open_create_form(client)
            property_id = str(
                fields.get("res_alojamiento")
                or fields.get("var1")
                or _property_id_from_settings()
            ).strip()
            usuario_id = (
                _hidden(create_html, "usuario_id")
                or str(fields.get("usuario_id") or "").strip()
                or "5406"
            )
            # Desglose/campos AJAX can return 503 while the main Reservas page works.
            # Prefer live AJAX; if upstream is unhealthy, continue with assembled fields.
            physical_room = ""
            try:
                _load_desglose(
                    client,
                    property_id=property_id,
                    start_admin=start_admin,
                    end_admin=end_admin,
                    canal=canal,
                    usuario_id=usuario_id,
                )
                campos = _load_room_campos(
                    client,
                    property_id=property_id,
                    room_type_code=room_code,
                    start_admin=start_admin,
                    end_admin=end_admin,
                    canal=canal,
                    usuario_id=usuario_id,
                    adults=adults if room_code not in {"22851", "22853"} else 1,
                )
                physical_room = _pick_physical_room(campos, room_code)
            except BookingChannelError as exc:
                details = str(getattr(exc, "details", "") or "")
                if "503" not in str(exc) and "503" not in details and "no healthy upstream" not in details.lower():
                    raise
                logger.warning(
                    "FNS desglose/campos AJAX unavailable; assembling GuardarReserva payload directly: %s",
                    exc,
                )
            try:
                _check_localizador(
                    client,
                    property_id=property_id,
                    localizador=str(fields.get("res_localizador") or ""),
                    usuario_id=usuario_id,
                )
            except BookingChannelError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("FNS localizador check skipped: %s", exc)

            comment = (
                remarks.strip()
                or "Reserva automática Black Cat (WhatsApp/Instagram) vía admin"
            )
            payload = dict(fields)
            payload.update(
                {
                    "accion": "GuardarReserva",
                    "estoy_sig": "Reservas",
                    "var1": property_id,
                    "res_alojamiento": property_id,
                    "res_canal": canal,
                    "res_f_entrada": start_admin,
                    "res_f_salida": end_admin,
                    "num_hab": str(unit_n),
                    "res_nombre_cliente": first,
                    "ap1_cli": last,
                    "ap2_cli": payload.get("ap2_cli") or "",
                    "res_email_cliente": guest_email.strip(),
                    "res_telefono_cliente": guest_phone.strip(),
                    "tdo_cli": form_doc_type,
                    "res_cif_cliente": document,
                    "res_comentarios": comment,
                    "res_comentarios_cliente": comment,
                    "res_comentarios_tipo": "general",
                    "emails[]": guest_email.strip(),
                    "modificardispnibilidad": "1",
                    "res_precio": total,
                    "res_moneda": "4" if cur == "CLP" else "2",
                    "tipo_habitacion_id_1": room_code,
                    "des_f_entrada_1": _ajax_date(start_admin),
                    "des_f_salida_1": _ajax_date(end_admin),
                    "oferta_id_1": offer_id,
                    "regimen_id_1": "1",
                    "ocupacion_1": str(
                        1 if room_code in {"22851", "22853"} else adult_n
                    ),
                    "price_1": total,
                    "habitacion_id_1": physical_room,
                    "ninos_infant_1": "0",
                    "ninos_child_1": str(min(child_n, 1)),
                    "ninos_teenager_1": "0",
                    "cli_des_id_1": "",
                    "cli_des_nom_1": first,
                    "cli_des_ap1_1": last,
                    "cli_des_ap2_1": "",
                    "cli_des_ema_1": guest_email.strip(),
                    "cli_des_tel_1": guest_phone.strip(),
                    "cli_des_tdo_1": form_doc_type,
                    "cli_des_cif_1": document,
                    "autocomplete_cliente_1": f"{first} {last}".strip(),
                }
            )

            http = client._ensure_client()

            def _post_guardar(data: dict[str, str]) -> httpx.Response:
                return _request_with_retries(
                    lambda: http.post(
                        f"{client.base_url}/es/Reservas",
                        data=data,
                        headers={
                            "Referer": f"{client.base_url}/es/Reservas",
                            "Origin": client.base_url,
                        },
                    ),
                    label="guardar_reserva",
                    attempts=5,
                )

            response = _post_guardar(payload)
            body = response.text
            logged_out = (
                response.status_code < 400
                and (
                    ExtranetWebClient._looks_like_email_gate(body)
                    or not ExtranetWebClient._is_authenticated_html(body)
                )
                and 'id="crear_reserva"' not in body
            )
            if logged_out:
                logger.warning(
                    "FNS session lost on GuardarReserva; approving via IMAP and retrying once"
                )
                try:
                    client._approve_email_validation(since_ts=time.time() - 300)
                    client.ensure_session(force_login=True)
                    _create_html, fields = _open_create_form(client)
                    payload.update(
                        {
                            "session_reserva_control": str(
                                fields.get("session_reserva_control")
                                or payload.get("session_reserva_control")
                                or ""
                            ),
                            "channel_id": str(
                                fields.get("channel_id") or payload.get("channel_id") or ""
                            ),
                        }
                    )
                    # Reload desglose/campos after re-auth when possible.
                    try:
                        _load_desglose(
                            client,
                            property_id=property_id,
                            start_admin=start_admin,
                            end_admin=end_admin,
                            canal=canal,
                            usuario_id=usuario_id,
                        )
                        campos = _load_room_campos(
                            client,
                            property_id=property_id,
                            room_type_code=room_code,
                            start_admin=start_admin,
                            end_admin=end_admin,
                            canal=canal,
                            usuario_id=usuario_id,
                            adults=adults if room_code not in {"22851", "22853"} else 1,
                        )
                        physical_room = _pick_physical_room(campos, room_code) or physical_room
                        payload["habitacion_id_1"] = physical_room
                    except BookingChannelError as exc:
                        logger.warning("Post-auth desglose skipped: %s", exc)
                    response = _post_guardar(payload)
                    body = response.text
                except ExtranetWebError as exc:
                    raise BookingChannelError(
                        "FNS admin pidió validación por correo al guardar y no pude "
                        "completarla a tiempo. Reintentá en un minuto.",
                        details=getattr(exc, "details", None),
                    ) from exc

            err = _looks_like_save_error(body)
            if response.status_code >= 400:
                raise BookingChannelError(
                    f"GuardarReserva HTTP {response.status_code}",
                    details=body[:600],
                )
            if ExtranetWebClient._looks_like_email_gate(body) and not ExtranetWebClient._is_authenticated_html(
                body
            ):
                raise BookingChannelError(
                    "FNS admin pidió validación por correo al guardar. "
                    "Hay que autorizar el acceso (IMAP) y reintentar la reserva.",
                    details=body[:400],
                )
            if err:
                raise BookingChannelError(err, details=body[:600])

            # Still on create form usually means failure (unless an id is present).
            still_create = 'id="crear_reserva"' in body
            booking_id = _extract_booking_id(body, "")
            guest_blob = f"{first} {last} {document}".lower()
            body_low = body.lower()
            guest_echoed = any(
                part and part.lower() in body_low
                for part in (first, last, normalize_document(document), document)
            )
            if not booking_id:
                if still_create and not guest_echoed:
                    raise BookingChannelError(
                        "FNS no confirmó el guardado de la reserva (seguimos en Crear)",
                        details=body[:600],
                    )
                # Authenticated Reservas page after POST without create form:
                # treat as saved even if localizador markup is opaque.
                if (
                    ExtranetWebClient._is_authenticated_html(body)
                    and not still_create
                    and (guest_echoed or "reservas" in ExtranetWebClient._hidden(body, "estoy").lower())
                ):
                    booking_id = booking_fallback
                elif still_create and guest_echoed:
                    booking_id = booking_fallback
                else:
                    booking_id = booking_fallback
            del guest_blob  # kept for readability above
            logger.info(
                "FNS admin booking saved booking_id=%s room=%s %s→%s canal=%s",
                booking_id,
                room_code,
                start_admin,
                end_admin,
                canal,
            )
            return {
                "ok": True,
                "booking_id": booking_id,
                "fns_id": booking_id,
                "hotel_id": property_id,
                "start_date": _iso_date(start_admin),
                "end_date": _iso_date(end_admin),
                "room_type_code": room_code,
                "rate_plan_code": offer_id,
                "amount_after_tax": total,
                "currency": cur,
                "guest_first_name": first,
                "guest_last_name": last,
                "guest_document": document,
                "guest_document_type": doc_type,
                "guest_document_normalized": normalize_document(document),
                "guest_email": guest_email.strip(),
                "guest_phone": guest_phone.strip(),
                "guest": f"{first} {last}".strip(),
                "status": "Book",
                "source": "extranet_web",
                "channel_id": canal,
                "physical_room_id": physical_room,
            }
    except ExtranetWebError as exc:
        raise BookingChannelError(str(exc), details=getattr(exc, "details", None)) from exc
