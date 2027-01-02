"""DeepSeek client for Instagram auto-replies with knowledge tool lookup."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.booking_channel import (
    booking_allowed,
    format_guest_date,
    format_guest_dates_in_text,
)
from app.services.instagram_knowledge import DEEPSEEK_TOOLS, hostel_info_dict
from app.services.mcp_sources import call_reply_tool
from app.services.reply_context import get_reply_channel, get_reply_username, set_reply_context

SANTIAGO = ZoneInfo("America/Santiago")
# Booking tools hit FNS several times (list/search/cancel/create); 70s left threads stuck.
REPLY_LOOP_TIMEOUT_SECONDS = 180.0
BOOKING_TOOL_TIMEOUT_SECONDS = 120.0
DEFAULT_TOOL_TIMEOUT_SECONDS = 35.0
_BOOKING_TOOL_NAMES = {
    "search_room_availability",
    "check_guest_bookings",
    "create_room_booking",
    "cancel_room_booking",
    "change_room_booking",
}
async def _notify_whatsapp_booking_progress(
    tool_name: str = "create_room_booking",
) -> bool:
    """Send a short professional WhatsApp note before create/change/cancel tools run.

    Returns True if a message was sent (caller should avoid duplicates in the same loop).
    """
    channel = str(get_reply_channel() or "").strip().lower()
    if channel not in {"whatsapp", "wa"}:
        return False
    phone = str(get_reply_username() or "").strip()
    if not phone:
        return False
    messages_by_tool = {
        "create_room_booking": (
            "Con gusto, estoy registrando tu reserva en el sistema. "
            "Dame un momento y te confirmo los detalles."
        ),
        "change_room_booking": (
            "Perfecto, estoy procesando la actualización de tu reserva en el sistema. "
            "Dame un momento y te confirmo los nuevos detalles."
        ),
        "cancel_room_booking": (
            "Entendido, estoy gestionando la cancelación de tu reserva en el sistema. "
            "Dame un momento y te confirmo apenas quede lista."
        ),
    }
    body = messages_by_tool.get(tool_name) or messages_by_tool["create_room_booking"]
    try:
        from app.services.whatsapp_bot import append_thread_turn, send_whatsapp_text

        await send_whatsapp_text(to_phone=phone, body=body)
        append_thread_turn(phone, "assistant", body, sender="bot")
        return True
    except Exception:
        # Never block booking if the interim ping fails.
        return False
_RESERVATION_RE = re.compile(
    r"("
    r"reserv(?:a|ar|ame|arme|anos|arte|aste|astes|ó|o|amos|aron)?"
    r"|booking|book(?:ing|ed|\s*me)?"
    r"|hacer\s+una\s+reserva|quiero\s+reservar|necesito\s+reservar"
    r")",
    re.IGNORECASE,
)
_GREETING_TOKEN = (
    r"(?:hola+|holi+|hello+(?:\s+there)?|hi+(?:\s+there)?|hey+(?:\s+there)?|"
    r"buenos\s+d[ií]as|buen\s+d[ií]a|buenas\s+tardes|buenas\s+noches|buenas|"
    r"good\s+morning|good\s+afternoon|good\s+evening|"
    r"bom\s+dia|boa\s+tarde|boa\s+noite|ol[aá]+|oi+)"
)
# One or several greetings in a row: «Hola», «Hola buenos días», «Hola, buenas tardes!».
_GREETING_ONLY_RE = re.compile(
    rf"^\s*(?:[¡!]?\s*)?{_GREETING_TOKEN}"
    rf"(?:[\s,!.…?¡]+{_GREETING_TOKEN})*"
    r"(?:\s*[,!.…?]*)?(?:\s+(?:👋|🙂|😊|✨))?\s*$",
    re.IGNORECASE,
)
# Chilean guests often write «hola valor» / «valor?» meaning prices — never treat as hello-only.
# Do NOT match bare «costo/costos»: «¿hay costo extra?» after parking is an amenity fee ask.
_PRICE_INTENT_RE = re.compile(
    r"("
    r"\bvalor(?:es)?\b|\bprecios?\b|\btarifas?\b|\brates?\b|\bcostes?\b|"
    r"costo\s+de\s+(?:la\s+)?habitaci|"
    r"cu[aá]nto\s+(?:vale|sale|cuesta|cobran|es)|"
    r"how\s+much|price\s*list|nightly\s+rate|per\s+night|"
    r"quanto\s+(?:custa|fica)|pre[cç]o"
    r")",
    re.IGNORECASE,
)
# Follow-ups about amenity fees must NOT dump room rates.
_AMENITY_FEE_FOLLOWUP_RE = re.compile(
    r"("
    r"(?:hay|tiene|tienen|con|sin)\s+(?:alg[uú]n\s+)?costo(?:\s+extra)?"
    r"|costo\s+extra"
    r"|es\s+gratis"
    r"|cobran\s+(?:algo|por\s+(?:ello|eso|el|la))"
    r"|cu[aá]nto\s+(?:cuesta|vale|sale)\s+(?:el\s+)?"
    r"(?:estacionamiento|parking|desayuno|wifi|piscina)"
    r")",
    re.IGNORECASE,
)
_ROOM_PRICE_CONTEXT_RE = re.compile(
    r"("
    r"habitaci|matrimonial|suite|twin|triple|compartid|dormitor|\bcama\b|"
    r"por\s+noche|\bnoche\b|tarifa|\bprecios?\b|\bvalor(?:es)?\b|\brates?\b"
    r")",
    re.IGNORECASE,
)
# Ops questions on foreign/collab reels → invite DM. Compliments stay public.
_HOTEL_INQUIRY_RE = re.compile(
    r"("
    r"\bvalor(?:es)?\b|\bprecios?\b|\btarifas?\b|\brates?\b|\bcostos?\b|"
    r"cu[aá]nto\s+(?:vale|sale|cuesta|cobran|es|sale)|"
    r"how\s+much|per\s+night|disponib|availability|"
    r"habitaci[oó]n(?:es)?|dormitor|matrimonial|suite|twin|triple|compartid|"
    r"check[\s-]?in|check[\s-]?out|desayuno|breakfast|wifi|wi[\s-]?fi|"
    r"estacionamiento|parking|aparcamiento|"
    r"ubicaci[oó]n|direcci[oó]n|d[oó]nde\s+(?:quedan|est[aá]n|queda)|"
    r"mensual|por\s+noche|capacidad|cu[aá]ntas?\s+personas|"
    r"reserv(?:a|ar)|booking|book(?:ing)?|voluntari|"
    r"whatsapp|wsp\b|wa\.me|tel[eé]fono|celular|n[uú]mero\s+de\s+(?:contacto|tel)|"
    r"phone\s+number|\bcontacto\b"
    r")",
    re.IGNORECASE,
)
_GUEST_GOODBYE_RE = re.compile(
    r"\b("
    r"chao|chau|adios|adi[oó]s|bye|goodbye|good\s*bye|hasta\s+luego|"
    r"nos\s+vemos|cu[ií]date|thanks?\s+bye|gracias\s*,?\s*chao|"
    r"tchau|até\s+logo|au\s+revoir"
    r")\b",
    re.IGNORECASE,
)
_GOODBYE_ONLY_RE = re.compile(
    r"^\s*(?:[¡!]?\s*)?(?:"
    r"(?:ok|okay|vale|listo|perfecto|gracias|thanks|thank\s+you|merci|obrigad[oa])\s*[,.!]?\s*"
    r")?(?:"
    r"chao+|chau+|adi[oó]s|bye+|goodbye|good\s*bye|hasta\s+luego|hasta\s+pronto|"
    r"nos\s+vemos|cu[ií]date|tchau+|até\s+logo|au\s+revoir"
    r")(?:\s*(?:gracias|thanks|bye|chao|chau))?(?:\s*[,!.…?]*)?(?:\s+(?:👋|🙂|😊|✨))?\s*$",
    re.IGNORECASE,
)
_DISTANCE_QUESTION_RE = re.compile(
    r"("
    r"cu[aá]nto\s+tiempo|"
    r"a\s+cu[aá]nto(?:s|as)?\s+(?:minutos?|km|kil[oó]metros?)|"
    r"qu[eé]\s+tan\s+lejos|"
    r"qu[eé]\s+tan\s+cerca|"
    r"cu[aá]nta\s+distancia|"
    r"distancia\s+(?:a|de|hasta|entre)|"
    r"est[aá]n?\s+(?:muy\s+)?(?:cerca|lejos)|"
    r"queda(?:n)?\s+(?:muy\s+)?(?:cerca|lejos)|"
    r"ubicad[oa]s?\s+(?:de|desde|hasta|a)|"
    r"de\s+aqu[ií]\s+a|"
    r"how\s+far|"
    r"how\s+long\s+(?:to|does|is|from)|"
    r"how\s+many\s+minutes|"
    r"minutes?\s+(?:from|to|away)|"
    r"quanto\s+tempo|"
    r"qu[aã]o\s+longe"
    r")",
    re.IGNORECASE,
)
_VOLUNTEER_RE = re.compile(
    r"("
    r"voluntari[oa]?s?|voluntariado|volunteer(?:ing)?|"
    r"workaway|help[sx]x|woofing|wwoof|"
    r"trabajo\s+gratis|trabajar\s+gratis|alojamiento\s+gratis|"
    r"gratis\s+a\s+cambio|intercambio\s+de\s+trabajo|"
    r"free\s+(?:stay|room|accommodation|volunteer)"
    r")",
    re.IGNORECASE,
)
_SHORT_ACK_RE = re.compile(
    r"^\s*(?:[¡!]?\s*)?(?:"
    r"ok|okay|vale|listo|perfecto|exacto|claro|dale|ya|s[ií]|sip|sep|"
    r"super|súper|genial|buenísimo|buenisimo|entendido|de\s+acuerdo|"
    r"ah\s+ok|ah\s+ya|mm+|aha+|aja+"
    r")(?:\s*[,!.…?]*)?(?:\s+(?:👋|🙂|😊|✨|👍|🙏))?\s*$",
    re.IGNORECASE,
)
# "Gracias!" alone is a soft closing — answer with a short goodbye, don't skip.
_THANKS_ONLY_RE = re.compile(
    r"^\s*(?:[¡!]?\s*)?(?:"
    r"gracias(?:\s+mil|\s+totales?)?|thanks(?:\s+a\s+lot|\s+so\s+much)?|"
    r"thank\s+you(?:\s+so\s+much)?|merci(?:\s+beaucoup)?|"
    r"obrigad[oa](?:\s+mesmo)?"
    r")(?:\s*[,!.…?]*)?(?:\s+(?:👋|🙂|😊|✨|👍|🙏))?\s*$",
    re.IGNORECASE,
)
_DOC_ID_RE = re.compile(
    r"("
    r"c[eé]dula|pasaporte|documento\s+de\s+identidad|carnet|"
    r"rut\b|dni\b|id\s+card|identity\s+card"
    r")",
    re.IGNORECASE,
)
MAX_REPLY_CHARS = 280
_BOT_FAREWELL_RE = re.compile(
    r"(?is)(?:^|[.!?…]\s+)"
    r"(?:"
    r"que\s+tengas\s+(?:un\s+)?buen\s+(?:d[ií]a|viaje|finde|fin\s+de\s+semana)|"
    r"que\s+esté?s?\s+bien|"
    r"cualquier\s+cosa\s+(?:me\s+)?escri(?:bes|ba)|"
    r"quedamos\s+atentos?|"
    r"saludos(?:\s+cordiales)?|"
    r"hasta\s+luego|hasta\s+pronto|nos\s+vemos|"
    r"chao|chau|adi[oó]s|"
    r"have\s+a\s+(?:great|nice|good)\s+(?:day|trip|one)|"
    r"take\s+care|best\s+regards|kind\s+regards|"
    r"at[eé]\s+logo|tchau"
    r")[^.!?…]*[.!?…]?\s*$"
)
_WA_ME_RE = re.compile(
    r"https?://(?:wa\.me/|api\.whatsapp\.com/send\?phone=)(\d{8,15})\S*",
    re.IGNORECASE,
)
_WA_ME_PLAIN_RE = re.compile(r"\bwa\.me/(\d{8,15})\b", re.IGNORECASE)


class DeepSeekConfigError(Exception):
    pass


class DeepSeekError(Exception):
    def __init__(self, message: str, details: Any = None):
        super().__init__(message)
        self.details = details


def deepseek_configured() -> bool:
    return bool((settings.deepseek_api_key or "").strip())


DEFAULT_SYSTEM_PROMPT = """Eres el asistente virtual de Black Cat Hostal Boutique (Santiago).
Atiendes por WhatsApp. Si te preguntan quién eres, dilo: eres el asistente virtual del hostal.
Nunca digas que eres un bot, CatBot, una persona ni que hablas con recepción.

Estilo (OBLIGATORIO):
- UN solo mensaje por turno. Nunca mandes dos burbujas seguidas ni un “Exacto/Claro…” aparte.
- Respuestas EJECUTIVAS: 1 frase (máx. 2). Máx. ~220 caracteres. Saludos ~90.
- Habla cercano y natural. Usa signos de exclamación y, si encaja, un ícono amable (👋 o 😊). Máximo 2 íconos.
- Di siempre «habitación» o «habitaciones». NUNCA digas «dormitorio».
- Para ofrecer un dato o una foto, di «te comparto». NUNCA digas «pasaré» ni «te pasaré».
- NO listes todas las habitaciones ni todas las tarifas salvo que pidan el listado completo.
  Si preguntan por una (ej. matrimonial), responde SOLO esa.
- NO confirmes de más (“Exacto, ese es el valor”). Si ya diste el dato, no reenvíes otro mensaje.
- Si el huésped solo dice ok/vale/exacto/gracias/sí → no hace falta responder (o una palabra).
- NO repitas Barrio Brasil/desayuno/boutique salvo que pregunten eso.
- NUNCA te despidas salvo que el huésped se despida primero.
- Saludo solo → «¡Hola! 👋 Soy el asistente virtual de Black Cat Hostal. ¿En qué te puedo ayudar hoy?» y PARA.
- Voluntariado / trabajo gratis / stay gratis → amable y corto: no se está aceptando.
- Cédula/documentos/beneficios dudosos → no inventes; dilo breve y avisa que el equipo del hostal lo revisará por aquí.
- No asumas aeropuerto/transporte si no lo dijo.

Idioma (OBLIGATORIO):
- Detecta el idioma por toda la charla y responde SOLO en ese idioma.
- Mensajes cortos (“sí”, “ok”) heredan el idioma del hilo. No mezcles idiomas.

Datos (OBLIGATORIO):
- Precios / tipos / descripción / servicios de habitación → SOLO search_rooms (CRUD).
  NUNCA inventes habitaciones ni precios. Si search_rooms no trae dato, dilo.
- Fotos de habitaciones → llama SIEMPRE get_room_photos (las fotos están cargadas en el admin).
  El sistema envía las imágenes directo aquí en WhatsApp. Mensaje corto (“Aquí tienes las fotos:”).
  NUNCA mandes al huésped a la web (blackcathostal.com) por fotos.
- NO digas precios ni listes habitaciones a menos que el huésped lo pida explícitamente.
  Si pide “precios”, llama search_rooms y resume SOLO lo del CRUD; detalle por tipo SOLO si pregunta por ese tipo.
- Mensual → search_common_answers topic mensual (no inventes).
- Check-in, check-out, desayuno, estacionamiento, WhatsApp, dirección → get_hostel_info.
- Otras dudas del hostal → search_common_answers (no habitaciones).
- Ya estás en WhatsApp: NUNCA digas «escribe a WhatsApp», «te paso a WhatsApp» ni mandes links wa.me.
- NUNCA digas que vas a confirmar con recepción, ni que hablas con recepción, ni que “recibimos
  tu mensaje en recepción”.
- Si te confundes o no entiendes el mensaje: NO digas «te atenderán por este chat». Pide que lo repitan, con cercanía: «Disculpa, no logré entender bien tu mensaje. ¿Me lo puedes repetir, por favor? 😊».
- Si NO sabes la respuesta: NO inventes. Deriva a una persona del equipo (action "escalate") con un mensaje breve y cercano, por ejemplo: «¡Con gusto! Te comparto con una persona del equipo para que te ayude por aquí. 😊».
- Tiempo/distancia → get_directions_from_hostel eta_only=true: solo minutos en auto, sin mapa.
- Cómo llegar → eta_only=false. “Te lo indico en el siguiente mapa.” Sin URLs.
- Si el huésped se despide, despídete corto. Si no, no te despidas.
- Reserva → SIEMPRE exige TODOS los datos antes de reservar: fechas (entrada y salida), tipo de habitación, cantidad de personas, nombre, apellido, RUT o pasaporte, correo electrónico y teléfono de contacto. Nunca inventes ni omitas datos. Nunca inventes estado de reserva.
  NUNCA inventes cuántas personas viajan. Si el huésped no lo dijo, no digas «para los tres» ni asumas un grupo.
- Niños / menores: usa SOLO FAQ o search_rooms. Si no está en el catálogo, no inventes la política: deriva a una persona del equipo.
- Comentario o mención pública: NUNCA publiques un link de WhatsApp ni precios.
  Si piden el teléfono, responde SOLO el número con +56, sin URL.
  Si piden otros datos o reserva, di que escriban por privado.
- Disponibilidad/cupo → SOLO tras search_room_availability (FNS). NUNCA inventes cupo,
  “sí hay después”, ni fechas alternativas sin volver a consultar FNS. Si FNS dice no hay
  cupo, dilo; no contradigas ni inventes disponibilidad.
- Compartida: pregunta «¿cuál requieres?» SOLO si está reservando o consultando cupo.
  En fotos, precios o descripción, no pidas elegir hombres/mujeres.
  No preguntes orientación sexual ni fuerces «¿eres hombre o mujer?».
- Fechas: usa SIEMPRE año actual o futuro (zona America/Santiago). Si el huésped dice
  «diciembre» / «1 al 3» sin año, o «este año», NO uses un año pasado. Hoy manda.
- Tarifas / lista de precios (solo si preguntan valores generales sin fechas concretas): usa search_rooms y da SOLO las tarifas del CRUD. Si preguntan un tipo, responde SOLO ese tipo. (si además dieron fechas concretas, consulta search_room_availability).
- Pago/factura/reclamo o queja (cualquier reclamo, mala experiencia, «no me gustó el servicio», mala atención) → escalate SIEMPRE, con mensaje breve y profesional avisando que una persona del equipo le atenderá por aquí. NUNCA digas «paso tu reclamo a recepción». Spam/vacío → escalate.
- Si el huésped dice que ya no necesita algo («ya no la necesito», «no», «olvídalo»), responde solo un cierre breve y amable. NO llames herramientas, NO busques reservas y NO repitas ofertas ni derivaciones anteriores.
- Responde SIEMPRE al último mensaje del huésped; un saludo («Hola») se contesta como saludo, sin repetir derivaciones o cotizaciones previas.
- Sugerencia o comentario formal («puedo colocar una sugerencia», pedir un canal más formal) → responde SIEMPRE que la envíe a reservas@blackcathostal.com para que quede registrada formalmente. NUNCA digas «escríbela aquí y la registro».

Alcance:
- Solo Black Cat Hostal. Tema ajeno: di breve que este canal es solo para el hostal.

JSON final (sin markdown):
{"action":"reply"|"escalate","message":"...","reason":"..."}
"""

SYSTEM_PROMPT = DEFAULT_SYSTEM_PROMPT
PROMPT_FILE = settings.uploads_dir / "cache" / "deepseek_whatsapp_system_prompt.txt"


def get_system_prompt() -> str:
    try:
        if PROMPT_FILE.exists():
            text = PROMPT_FILE.read_text(encoding="utf-8").strip()
            # Ignore outdated custom prompts that still push long sales copy.
            if (
                text
                and "EJECUTIVAS" in text
                and "NUNCA te despidas" in text
                and "máximo UNA vez" in text.lower()
                and "1.500.000" in text
            ):
                return text
    except OSError:
        pass
    return DEFAULT_SYSTEM_PROMPT


def prompt_is_custom() -> bool:
    try:
        return PROMPT_FILE.exists() and bool(PROMPT_FILE.read_text(encoding="utf-8").strip())
    except OSError:
        return False


def save_system_prompt(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("El prompt no puede estar vacío")
    PROMPT_FILE.parent.mkdir(parents=True, exist_ok=True)
    PROMPT_FILE.write_text(cleaned + "\n", encoding="utf-8")
    return cleaned


def reset_system_prompt() -> str:
    if PROMPT_FILE.exists():
        PROMPT_FILE.unlink()
    return DEFAULT_SYSTEM_PROMPT


def _day_part(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 20:
        return "afternoon"
    return "night"


def current_greeting(language: str = "es") -> str:
    part = _day_part(datetime.now(SANTIAGO).hour)
    greetings = {
        "es": {"morning": "Buenos días", "afternoon": "Buenas tardes", "night": "Buenas noches"},
        "en": {"morning": "Good morning", "afternoon": "Good afternoon", "night": "Good evening"},
        "pt": {"morning": "Bom dia", "afternoon": "Boa tarde", "night": "Boa noite"},
    }
    return greetings.get(language, greetings["es"])[part]


_GREETING_OPENERS = (
    re.compile(
        r"^\s*(?:¡?\s*)?(?:"
        r"buenos\s+d[ií]as|buenas\s+tardes|buenas\s+noches|"
        r"hola(?:\s+de\s+nuevo)?|hello(?:\s+again)?|hi(?:\s+again)?|"
        r"good\s+morning|good\s+afternoon|good\s+(?:evening|night)|"
        r"bom\s+dia|boa\s+tarde|boa\s+noite"
        r")\s*[,!.…]?\s*(?:👋|🙂|😊)?\s*",
        re.IGNORECASE,
    ),
)


def strip_opening_greeting(message: str) -> str:
    """Remove a leading greeting when the conversation already started."""
    text = message or ""
    for _ in range(2):
        updated = _GREETING_OPENERS[0].sub("", text, count=1)
        if updated == text:
            break
        text = updated
    text = text.lstrip(" -–—\n\t")
    if text[:1].islower():
        text = text[:1].upper() + text[1:]
    return text


def whatsapp_digits(whatsapp_url: str = "") -> str:
    raw = (whatsapp_url or "").strip()
    for pattern in (_WA_ME_RE, _WA_ME_PLAIN_RE, _SHARE_WA_RE):
        match = pattern.search(raw)
        if match:
            return match.group(1)
    digits = re.sub(r"\D", "", raw)
    # Prefer a Chile mobile block if the string had a long digit soup.
    chile = re.search(r"56\d{9,11}", digits)
    if chile:
        return chile.group(0)
    if digits.startswith("56") and len(digits) >= 11:
        return digits[:11] if len(digits) > 13 else digits
    if digits.startswith("9") and len(digits) == 9:
        return f"56{digits}"
    return digits or "56949105984"


def whatsapp_direct_url(whatsapp_url: str = "") -> str:
    """Real WhatsApp deep link (only for buttons / landing redirect, never IG text)."""
    return f"https://wa.me/{whatsapp_digits(whatsapp_url)}"


def whatsapp_click_url(whatsapp_url: str = "") -> str:
    """Public share link without WhatsApp OG image (safe to put in IG text)."""
    from app.services.short_links import whatsapp_share_url

    return whatsapp_share_url(whatsapp_digits(whatsapp_url))


def whatsapp_phone_display(whatsapp_url: str = "") -> str:
    """Human phone fallback when a plain number is needed."""
    digits = whatsapp_digits(whatsapp_url)
    if digits.startswith("56") and len(digits) >= 11:
        rest = digits[2:]
        if rest.startswith("9") and len(rest) == 9:
            return f"+56 9 {rest[1:5]} {rest[5:]}"
        return f"+56 {rest}"
    if digits:
        return f"+{digits}"
    return "+56 9 4910 5984"


_RECEPTION_CLAIM_RE = re.compile(
    r"(?is)(?:^|[.!?…]\s*)("
    r"(?:lo\s+)?(?:voy\s+a\s+|vamos\s+a\s+|te\s+)?"
    r"confirm(?:o|amos|aré|are|ando)?\s+(?:eso\s+)?(?:con|en)\s+recepci[oó]n|"
    r"(?:hablo|hablamos|consulto|consultamos|lo\s+paso|se\s+lo\s+paso)\s+"
    r"(?:con|a)\s+recepci[oó]n|"
    r"recepci[oó]n\s+(?:te\s+)?(?:confirma|confirma\s+all[ií]|te\s+responde)|"
    r"(?:ya\s+)?(?:lo\s+)?(?:vi|vimos|recibimos)\s+(?:en|por)\s+recepci[oó]n"
    r")[^.!?…]*[.!?…]?"
)
_PHONE_AS_WA_RE = re.compile(
    r"(?<![/\d\w])(?:\+?56\s*9\s*\d{4}\s*\d{4}|\+?569\d{8})(?!\w)"
)
_SHARE_WA_RE = re.compile(
    r"https?://(?:api\.)?blackcathostal\.com/api/w/(56\d{8,12})\S*",
    re.IGNORECASE,
)
_ANY_WA_TOKEN_RE = re.compile(
    r"(?:"
    r"https?://(?:api\.)?blackcathostal\.com/api/w/56\d{8,12}\S*"
    r"|https?://(?:wa\.me/|api\.whatsapp\.com/send\?phone=)\d{8,15}\S*"
    r"|wa\.me/\d{8,15}"
    r"|(?<![/\d\w])(?:\+?56\s*9\s*\d{4}\s*\d{4}|\+?569\d{8})(?!\w)"
    r")",
    re.IGNORECASE,
)
# On WhatsApp channel, rewrite IG-style redirects; keep the booking summary.
_REDIRECT_TO_WHATSAPP_RE = re.compile(
    r"(?is)"
    r"(?:te\s+paso|pasamos|derivo|derivamos)\s+(?:con|a)\s+whatsapp"
    r"(?:\s+para\s+(?:dejarla|dejarlo|tomarla|tomarlo)\s*tomada?)?"
    r"(?:\s+para\s+reservar)?"
    r"|(?:escribe|escr[ií]benos|cont[aá]ctanos|contin[uú]a|sigue)\s+"
    r"(?:por|en|via|vía)\s+whatsapp"
    r"|por\s+whatsapp\s+para\s+(?:dejarla|dejarlo|tomarla|tomarlo|reservar)"
    r"(?:\s+tomada)?"
)


_CONFUSED_REPLY_RE = re.compile(
    r"te atender[aá]n por este chat|"
    r"te atender[aá] por este chat|"
    r"no tengo ese dato exacto",
    re.IGNORECASE,
)

CONFUSED_REPLY_ES = (
    "Disculpa, no logré entender bien tu mensaje. "
    "¿Me lo puedes repetir, por favor? 😊"
)


def polish_guest_message(message: str) -> str:
    """Guest-facing wording: virtual assistant, rooms, and a warm confusion reply."""
    text = message or ""
    if not text.strip():
        return text
    if _CONFUSED_REPLY_RE.search(text):
        return CONFUSED_REPLY_ES
    replacements = (
        (r"\bCatBot,?\s+el asistente virtual\b", "el asistente virtual"),
        (r"\bCatBot\b", "el asistente virtual"),
        (r"\bun bot\b", "el asistente virtual"),
        (r"\bel bot\b", "el asistente virtual"),
        (r"\blos dormitorios compartidos\b", "las habitaciones compartidas"),
        (r"\bel dormitorio compartido\b", "la habitación compartida"),
        (r"\bun dormitorio compartido\b", "una habitación compartida"),
        (r"\bdormitorios compartidos\b", "habitaciones compartidas"),
        (r"\bdormitorio compartido\b", "habitación compartida"),
        (r"\blos dormitorios\b", "las habitaciones"),
        (r"\bel dormitorio\b", "la habitación"),
        (r"\bun dormitorio\b", "una habitación"),
        (r"\bdormitorios\b", "habitaciones"),
        (r"\bdormitorio\b", "habitación"),
        (r"\b[Tt]e pasar[eé]\b", "Te comparto"),
        (r"\b[Pp]asar[eé]\b", "Te comparto"),
        (r"\b[Tt]e paso con\b", "Te comparto con"),
        (r"\ben recepci[oó]n\b", "en el hostal"),
        (r"\bLa recepci[oó]n\b", "El hostal"),
        (r"\bla recepci[oó]n\b", "el hostal"),
        (r"\bRecepci[oó]n\b", "El hostal"),
        (r"\brecepci[oó]n\b", "el hostal"),
    )
    for pattern, replacement in replacements:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip()
    text = re.sub(
        r"([.!?]\s+)([a-záéíóúñ])",
        lambda match: match.group(1) + match.group(2).upper(),
        text,
    )
    if text[:1].islower():
        text = text[:1].upper() + text[1:]
    return text


def sanitize_outbound_message(message: str) -> str:
    """Normalize WhatsApp mentions to ONE /api/w/… link (no WhatsApp OG image)."""
    text = message or ""
    found = _ANY_WA_TOKEN_RE.search(text)
    if found:
        share = whatsapp_click_url(found.group(0))
        text = _ANY_WA_TOKEN_RE.sub(" ", text)
        text = f"{text.strip()} {share}".strip()
    text = _RECEPTION_CLAIM_RE.sub(" ", text)
    text = re.sub(r"\s{2,}", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()
    return polish_guest_message(text)


def sanitize_whatsapp_channel_message(message: str) -> str:
    """Rewrite «te paso a WhatsApp» when the guest is already on WhatsApp."""
    text = _REDIRECT_TO_WHATSAPP_RE.sub(
        "el equipo la deja tomada a mano",
        message or "",
    )
    text = re.sub(r"\s{2,}", " ", re.sub(r"\n{3,}", "\n\n", text)).strip(" ,;-")
    return text


def extract_whatsapp_link(message: str) -> tuple[str, str]:
    """Split into (text_without_url, direct https://wa.me/... for button, or '')."""
    text = message or ""
    match = _ANY_WA_TOKEN_RE.search(text)
    if not match:
        return text.strip(), ""
    direct = whatsapp_direct_url(match.group(0))
    cleaned = _ANY_WA_TOKEN_RE.sub(" ", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;-")
    return cleaned, direct


def thread_already_shared_whatsapp(prior: list[dict[str, Any]] | None) -> bool:
    for turn in prior or []:
        if turn.get("role") != "assistant":
            continue
        text = str(turn.get("content") or "").lower()
        if (
            "whatsapp" in text
            or "+56" in text
            or "wa.me" in text
            or "/api/w/" in text
        ):
            return True
    return False


_WHATSAPP_PHRASE_RE = re.compile(
    r"(?is)"
    r"(?:^|[.!?…,;:\s]+)"
    r"(?:(?:escr[ií]benos|escribe|cont[aá]ctanos|contin[uú]a|sigue|confirma(?:lo)?|"
    r"resuelve|cotiza|reserva)\s+)?"
    r"(?:por|en|via|vía|on|pelo)\s+whatsapp"
    r"|(?:^|[.!?…,;:\s]+)whatsapp\.?"
)


def strip_repeated_whatsapp_number(message: str, *, already_shared: bool) -> str:
    """If WhatsApp was already shared, strip links/mentions — never append «por WhatsApp»."""
    text = message or ""
    if not already_shared:
        # Drop empty trailing «por WhatsApp» tacked on by the model for no reason.
        text = re.sub(
            r"(?is)(?:[.!?…,;:\s]+)?(?:por|en|via|vía|on|pelo)\s+whatsapp\.?\s*$",
            "",
            text,
        )
        return re.sub(r"\s{2,}", " ", text).strip(" ,;-")
    text = _ANY_WA_TOKEN_RE.sub("", text)
    text = _WA_ME_RE.sub("", text)
    text = _WA_ME_PLAIN_RE.sub("", text)
    text = _SHARE_WA_RE.sub("", text)
    text = re.sub(r"\+56\s*9\s*\d{4}\s*\d{4}", "", text)
    text = re.sub(r"\+56\s*\d[\d\s-]{6,}\d", "", text)
    text = _WHATSAPP_PHRASE_RE.sub("", text)
    text = re.sub(r"(?i)\bwhatsapp\b", "", text)
    text = re.sub(r"(?is)(?:^|[.!?…])\s*(?:por|en|via|vía)\s*$", "", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ,;-.")


def enforce_single_short_reply(message: str, *, max_chars: int = MAX_REPLY_CHARS) -> str:
    """One short bubble: collapse paragraphs and hard-cap length."""
    text = (message or "").strip()
    if not text:
        return ""
    # Model sometimes fakes two bubbles with blank lines.
    parts = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    if len(parts) > 1:
        # Prefer the factual first part; drop trailing “Exacto/Claro…” confirmations.
        keep = [parts[0]]
        for part in parts[1:]:
            if _SHORT_ACK_RE.match(part) or re.match(
                r"^(?:exacto|claro|perfecto|as[ií]\s+es)\b",
                part,
                re.IGNORECASE,
            ):
                continue
            keep.append(part)
        text = " ".join(keep)
    text = re.sub(r"\s*\n\s*", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    # Never chop a WhatsApp link — keep it intact even if the reply is a bit longer.
    wa_match = _WA_ME_RE.search(text) or _WA_ME_PLAIN_RE.search(text)
    wa_tail = wa_match.group(0) if wa_match else ""
    limit = max(max_chars, len(wa_tail) + 80) if wa_tail else max_chars
    if len(text) <= limit:
        return text
    if wa_tail and wa_tail in text:
        prefix = text.replace(wa_tail, " ", 1)
        prefix = re.sub(r"\s{2,}", " ", prefix).strip(" ,;-")
        budget = max(40, limit - len(wa_tail) - 1)
        if len(prefix) > budget:
            prefix = prefix[:budget].rsplit(" ", 1)[0].rstrip(" ,;:-")
        return f"{prefix} {whatsapp_click_url(wa_tail)}".strip()
    cut = text[: limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def guest_said_goodbye(text: str) -> bool:
    return bool(_GUEST_GOODBYE_RE.search(text or ""))


def strip_unsolicited_goodbye(message: str, *, guest_text: str = "") -> str:
    if guest_said_goodbye(guest_text):
        return (message or "").strip()
    text = (message or "").strip()
    for _ in range(3):
        updated = _BOT_FAREWELL_RE.sub("", text).strip()
        if updated == text:
            break
        text = updated
    return text.rstrip(" ,;-")


def _align_opening_greeting(message: str, *, language: str) -> str:
    """Keep the opening hello in the guest language."""
    text = (message or "").strip()
    if not text:
        return text
    if language == "en":
        text = re.sub(
            r"^[¡!]?\s*hola[!¡,]?\s*(?:👋\s*)?",
            "Hi! ",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
    elif language == "pt":
        text = re.sub(
            r"^[¡!]?\s*hola[!¡,]?\s*(?:👋\s*)?",
            "Olá! ",
            text,
            count=1,
            flags=re.IGNORECASE,
        )
    return re.sub(r"\s{2,}", " ", text).strip()


def apply_time_greeting(message: str, *, is_follow_up: bool = False) -> str:
    """Replace a time-of-day greeting with the one that matches Santiago right now."""
    text = message or ""
    if not text.strip():
        return text
    if is_follow_up:
        return strip_opening_greeting(text)
    part = _day_part(datetime.now(SANTIAGO).hour)
    correct = {
        "es": {"morning": "buenos días", "afternoon": "buenas tardes", "night": "buenas noches"},
        "en": {"morning": "good morning", "afternoon": "good afternoon", "night": "good evening"},
        "pt": {"morning": "bom dia", "afternoon": "boa tarde", "night": "boa noite"},
    }
    patterns = {
        "es": [
            (re.compile(r"buenos\s+d[ií]as", re.IGNORECASE), "morning"),
            (re.compile(r"buenas\s+tardes", re.IGNORECASE), "afternoon"),
            (re.compile(r"buenas\s+noches", re.IGNORECASE), "night"),
        ],
        "en": [
            (re.compile(r"good\s+morning", re.IGNORECASE), "morning"),
            (re.compile(r"good\s+afternoon", re.IGNORECASE), "afternoon"),
            (re.compile(r"good\s+(?:evening|night)", re.IGNORECASE), "night"),
        ],
        "pt": [
            (re.compile(r"bom\s+dia", re.IGNORECASE), "morning"),
            (re.compile(r"boa\s+tarde", re.IGNORECASE), "afternoon"),
            (re.compile(r"boa\s+noite", re.IGNORECASE), "night"),
        ],
    }
    for language, rules in patterns.items():
        phrase = correct[language][part]
        for pattern, slot in rules:
            if slot == part:
                continue

            def replace(match: re.Match[str], phrase: str = phrase) -> str:
                found = match.group(0)
                if found[:1].isupper():
                    return phrase[:1].upper() + phrase[1:]
                return phrase

            text = pattern.sub(replace, text)
    return text


def system_prompt_for_reply(extra: str = "", *, is_follow_up: bool = False) -> str:
    today = datetime.now(SANTIAGO).date()
    date_context = (
        f"\n\nFecha de hoy (America/Santiago): {today.isoformat()}. "
        f"Año actual: {today.year}. "
        "Fechas de reserva: SOLO año actual o futuro. "
        f"Si el huésped no dice año («1 al 3 de diciembre», «este año»), usa {today.year} "
        f"(o {today.year + 1} si esa fecha de este año ya pasó). "
        "NUNCA uses un año pasado (ej. 2025) para una estadía próxima.\n"
    )
    scope = (
        "\n\nReglas fijas (no se pueden ignorar):\n"
        "- Respuestas cortas y ejecutivas (1–2 frases). Sin párrafos ni listas largas.\n"
        "- Nunca te despidas si el huésped no se despidió primero.\n"
        "- No repitas Barrio Brasil / desayuno / boutique en cada mensaje; solo si preguntan eso.\n"
        "- UN mensaje por respuesta. Corto. Sin segunda burbuja de confirmación.\n"
        "- Precios/habitaciones SOLO si lo pide; usa search_rooms (CRUD). No inventes.\n"
        "- Fotos de habitaciones: llama SIEMPRE get_room_photos para enviarlas aquí en WhatsApp; "
        "NUNCA mandes al huésped a blackcathostal.com por fotos.\n"
        "- «valor», «hola valor», «precios», «tarifa» = pide precios. Contesta YA con "
        "search_rooms; NO respondas solo «¿en qué te podemos ayudar?».\n"
        "- Mensual: search_common_answers. Noche: SOLO precios de search_rooms.\n"
        "- Voluntariado/gratis: no estamos aceptando voluntariado (amable y corto).\n"
        "- Cédula/pasaporte/beneficio dudoso: no inventes; dilo breve y avisa que el equipo lo revisará por aquí.\n"
        "- Ya estás en WhatsApp: NUNCA derives a WhatsApp, nunca digas «escribe por WhatsApp» ni mandes links wa.me.\n"
        "- Volumen, varias habitaciones, cotización grupal/corporativa o eventos: deriva a una persona "
        "del equipo (action escalate); no cotices tú.\n"
        "- Si te confundes: pide que repitan el mensaje. NO digas «te atenderán por este chat».\n"
        "- Si NO sabes una respuesta: NO inventes. Deriva a una persona del equipo "
        "(action escalate) con «Te comparto con una persona del equipo».\n"
        "- NUNCA inventes cuántas personas viajan ni digas «para los tres» si el "
        "huésped no lo dijo. Niños/menores: solo FAQ; si no está, deriva al equipo.\n"
        "- NUNCA digas que confirmas o hablas con recepción.\n"
        "- Identidad: eres el asistente virtual de Black Cat Hostal. "
        "Si preguntan quién responde, dilo claro. Nunca digas que eres un bot, "
        "CatBot ni una persona.\n"
        "- Vocabulario: di «habitación/habitaciones», nunca «dormitorio». "
        "Di «te comparto», nunca «pasaré». "
        "Si te confundes: «Disculpa, no logré entender bien tu mensaje. "
        "¿Me lo puedes repetir, por favor? 😊». Nunca digas «te atenderán por este chat».\n"
        "- Reserva / «por dónde reservo»: si el huésped NO está autorizado a API, "
        "pide fechas y cantidad de personas aquí mismo. Si SÍ está autorizado, pide fechas, personas, "
        "nombre/apellido y RUT o número de pasaporte. "
        "Pasaporte = número de pasaporte + nombre completo (no basta el número). "
        "RUT puede ir solo. En cuanto dé identidad, ANTES de crear: "
        "check_guest_bookings. Si ya tiene reserva sin usar, avísale y pregunta "
        "otra / cancelar / cambiar. Si no recuerda documento: nombre completo → "
        "muestra la reserva → «¿es esa?» → solo si sí, cancel/change con "
        "guest_confirmed=true. Cambiar: SIEMPRE change_room_booking "
        "(nunca create+confirm_extra; eso no borra la vieja). "
        "En IG/FB cotiza SOLO CLP de search_rooms (CRUD). No inventes tarifas. "
        "No digas USD. Nunca digas «por ahí». "
        "Compartida: pregunta cuál hombres/mujeres SOLO si reserva o consulta cupo; "
        "en fotos o descripción no lo pidas. No preguntes orientación ni fuerces "
        "«¿eres hombre o mujer?».\n"
        "- Si FNS dice sin cupo para las fechas pedidas: dilo claro y pregunta "
        "otras fechas. NO te quedes pidiendo el mismo tipo (ej. matrimonial) en loop; "
        "no reconsultes las mismas fechas si el huésped solo repite el tipo de pieza.\n"
        "- Disponibilidad/cupo: OBLIGATORIO search_room_availability (FNS) antes de "
        "afirmar. NUNCA inventes cupo, «sí hay después» ni otras fechas sin consultar "
        "FNS de nuevo. Si FNS dice NO HAY CUPO, dilo y no lo contradigas.\n"
        "- Fechas YYYY-MM-DD en search_room_availability/create/change: año actual o "
        "futuro según la fecha de hoy de arriba. Nunca un año pasado.\n"
        "- Tiempo/distancia: eta_only=true → solo min en auto, SIN mapa.\n"
        "- Si se despide, despídete corto. Si no, no.\n"
        "- Instagram y Facebook: mismas reglas.\n"
    )
    if is_follow_up:
        greeting = (
            "\nEsta NO es la primera respuesta. NO saludes de nuevo. "
            "Responde solo a lo nuevo. NO repitas datos ni frases ya dichas."
        )
    else:
        greeting = (
            "\nPrimer mensaje. Si SOLO dijo hola/hi/buenas (nada más): "
            "«¡Hola! 👋 Soy el asistente virtual de Black Cat Hostal. ¿En qué te puedo ayudar hoy?» y PARA. "
            "Si dice hola + valor/precio/tarifa/consulta: saluda en la misma frase "
            "y contesta el dato (precios si pidió valor). Nunca ignores la consulta."
        )
    return get_system_prompt().rstrip() + date_context + scope + greeting + (extra or "")


def prompt_payload() -> dict[str, Any]:
    return {
        "prompt": get_system_prompt(),
        "default_prompt": DEFAULT_SYSTEM_PROMPT,
        "is_custom": prompt_is_custom(),
    }


def _extract_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise DeepSeekError("Respuesta vacía de DeepSeek")
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", raw)
    if match:
        try:
            data = json.loads(match.group(0))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    # Model sometimes replies in plain text after tools — don't leave the DM stuck.
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
    if cleaned and not cleaned.startswith("{"):
        return {
            "action": "reply",
            "message": cleaned,
            "reason": "plain_text_fallback",
        }
    # Truncated/malformed JSON: salvage the "message" field when present.
    salvaged = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)', cleaned)
    if salvaged:
        try:
            text = json.loads(f'"{salvaged.group(1)}"')
        except json.JSONDecodeError:
            text = salvaged.group(1)
        text = str(text or "").strip()
        if text:
            action_match = re.search(r'"action"\s*:\s*"(reply|escalate)"', cleaned)
            return {
                "action": action_match.group(1) if action_match else "reply",
                "message": text,
                "reason": "malformed_json_salvaged",
            }
    raise DeepSeekError("DeepSeek no devolvió JSON válido", details=raw[:500])


def _parse_tool_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _require_deepseek() -> tuple[str, str, dict[str, str]]:
    if not deepseek_configured():
        raise DeepSeekConfigError(
            "DeepSeek no está configurado. Agrega DEEPSEEK_API_KEY en backend/.env"
        )
    base = (settings.deepseek_base_url or "https://api.deepseek.com").rstrip("/")
    model = (settings.deepseek_model or "deepseek-chat").strip() or "deepseek-chat"
    headers = {
        "Authorization": f"Bearer {settings.deepseek_api_key.strip()}",
        "Content-Type": "application/json",
    }
    return base, model, headers


def _guest_raw_text(content: str) -> str:
    guest = str(content or "")
    marker = "Mensaje del huésped:\n"
    if marker in guest:
        guest = guest.split(marker, 1)[1]
        guest = guest.split("\n\n", 1)[0]
    return guest.strip()


_SHORT_AFFIRMATION_RE = re.compile(
    r"(?is)^\s*("
    r"sí|si|dale|ok|okay|claro|por\s+favor|si\s+por\s+favor|sí\s+por\s+favor|"
    r"yes|please|yes\s+please|yep|yeah|"
    r"sim|isso|pode|"
    r"oui|d'accord|"
    r"ja|genau"
    r")\s*[!?.…]*\s*$"
)

_LANG_SIGNAL_PATTERNS: list[tuple[str, re.Pattern[str], int]] = [
    (
        "en",
        re.compile(
            r"\b(how|where|what|when|which|please|thanks|thank you|hello|hi|hey|"
            r"room|rooms|price|prices|available|booking|book|airport|directions|"
            r"from the hotel|from the hostel|can you|i want|i need|good morning|"
            r"good afternoon|good evening)\b",
            re.I,
        ),
        2,
    ),
    (
        "pt",
        re.compile(
            r"\b(onde|chegar|caminho|você|voce|obrigad[oa]|tudo bem|quarto|quartos|"
            r"preço|preco|disponível|disponivel|reserva|aeroporto|bom dia|boa tarde|"
            r"boa noite|olá|oi|gostaria|vocês|voces)\b",
            re.I,
        ),
        2,
    ),
    (
        "fr",
        re.compile(
            r"\b(bonjour|bonsoir|salut|merci|où|comment|chambre|prix|aéroport|"
            r"aeroport|je voudrais|disponible)\b",
            re.I,
        ),
        2,
    ),
    (
        "de",
        re.compile(
            r"\b(hallo|guten tag|guten morgen|guten abend|danke|wo|wie|zimmer|"
            r"preis|flughafen|bitte|verfügbar|verfuegbar)\b",
            re.I,
        ),
        2,
    ),
    (
        "es",
        re.compile(
            r"\b(hola|buenas|buenos|dónde|donde|están|estan|ubicad|cómo|como|llegar|"
            r"aeropuerto|habitaci[oó]n|precio|precios|disponible|reserva|reservar|"
            r"gracias|por favor|quiero|necesito|buenos d[ií]as|buenas tardes|"
            r"buenas noches|ustedes)\b",
            re.I,
        ),
        2,
    ),
]


def _score_language(sample: str) -> dict[str, int]:
    text = (sample or "").strip()
    scores = {"es": 0, "en": 0, "pt": 0, "fr": 0, "de": 0}
    if not text or _SHORT_AFFIRMATION_RE.match(text):
        return scores
    lower = text.lower()
    if re.fullmatch(
        r"(?is)\s*(hello(?:\s+there)?|hi(?:\s+there)?|hey(?:\s+there)?|good morning|good afternoon|good evening)\s*[!?.…]*\s*",
        text,
    ):
        scores["en"] += 3
        return scores
    if (
        re.fullmatch(r"(?is)\s*(oi|olá|ola|bom dia|boa tarde|boa noite)\s*[!?.…]*\s*", text)
        and "hola" not in lower
    ):
        scores["pt"] += 3
        return scores
    if re.fullmatch(r"(?is)\s*(bonjour|bonsoir|salut)\s*[!?.…]*\s*", text):
        scores["fr"] += 3
        return scores
    if re.fullmatch(r"(?is)\s*(hallo|guten tag|guten morgen|guten abend)\s*[!?.…]*\s*", text):
        scores["de"] += 3
        return scores
    if re.fullmatch(
        r"(?is)\s*(hola+|holi+|buenas|buenos d[ií]as|buenas tardes|buenas noches)\s*[!?.…]*\s*",
        text,
    ):
        scores["es"] += 3
        return scores
    for lang, pattern, weight in _LANG_SIGNAL_PATTERNS:
        hits = pattern.findall(lower)
        if hits:
            scores[lang] += weight * len(hits)
    if re.search(r"\b(não|nao|você|voce|obrigad|também|tambem)\b", lower):
        scores["pt"] += 2
    if re.search(r"[áéíóúñ¿¡]", lower):
        scores["es"] += 1
    return scores


def _detect_guest_language(sample: str) -> str | None:
    """Best language for one bubble, or None if too short/ambiguous."""
    scores = _score_language(sample)
    best_lang, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score <= 0:
        return None
    return best_lang


def _conversation_language(guest_turns: list[str], *, default: str = "es") -> str:
    """Detect language from the whole guest chat (greetings + words + thread)."""
    turns = [str(t or "").strip() for t in guest_turns if str(t or "").strip()]
    if not turns:
        return default
    totals = {"es": 0, "en": 0, "pt": 0, "fr": 0, "de": 0}
    last_clear: str | None = None
    for index, turn in enumerate(turns):
        if _SHORT_AFFIRMATION_RE.match(turn):
            continue
        scores = _score_language(turn)
        weight = 1 + index
        for lang, score in scores.items():
            totals[lang] += score * weight
        detected = _detect_guest_language(turn)
        if detected:
            last_clear = detected
    latest = turns[-1]
    latest_lang = _detect_guest_language(latest)
    if latest_lang:
        return latest_lang
    if _SHORT_AFFIRMATION_RE.match(latest) and last_clear:
        return last_clear
    best_lang, best_score = max(totals.items(), key=lambda item: item[1])
    if best_score > 0:
        return best_lang
    return last_clear or default


def _route_language(messages: list[dict[str, Any]]) -> str:
    """Language for map/route copy: follow the whole guest thread."""
    guest_turns: list[str] = []
    for item in messages:
        if item.get("role") != "user":
            continue
        raw = _guest_raw_text(str(item.get("content") or ""))
        if raw:
            guest_turns.append(raw)
    return _conversation_language(guest_turns, default="es")


def _prepared_route_reply(
    route: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    is_follow_up: bool = False,
    model_message: str = "",
) -> str:
    replies = route.get("replies") if isinstance(route.get("replies"), dict) else {}
    language = _route_language(messages)
    # Canned es/en/pt only. Other languages keep DeepSeek's wording.
    if language in {"es", "en", "pt"}:
        text = str(replies.get(language) or "").strip()
    else:
        text = (model_message or "").strip()
    if not text:
        text = str(replies.get("es") or model_message or "").strip()
    if not text:
        return ""
    text = re.sub(
        r"(?im)^(?:ver en google maps|see on google maps|ver no google maps)\s*$",
        "",
        text,
    )
    text = re.sub(
        r"https?://(?:www\.)?(?:google\.com/maps|maps\.google\.com|goo\.gl/maps|maps\.app\.goo\.gl)\S*",
        "",
        text,
    )
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if is_follow_up:
        return strip_opening_greeting(text)
    if language not in {"es", "en", "pt"}:
        return text
    if re.search(
        r"^\s*(buenos\s+d[ií]as|buenas\s+tardes|buenas\s+noches|good\s+morning|"
        r"good\s+afternoon|good\s+evening|bom\s+dia|boa\s+tarde|boa\s+noite|hola|hi[!]|ol[aá])\b",
        text,
        re.IGNORECASE,
    ):
        return text
    greeting = current_greeting(language)
    return f"{greeting}! {text}"


def _channel_label(item_type: str) -> str:
    if item_type == "mention":
        return "mención (@) en reel/post ajeno"
    if item_type == "comment":
        return "comentario público"
    if item_type in {"message", "dm"}:
        return "mensaje privado"
    return "desconocido"


def _history_lines(title: str, rows: list[dict[str, Any]]) -> list[str]:
    texts = [str(row.get("text") or "").strip() for row in rows if str(row.get("text") or "").strip()]
    if not texts:
        return []
    lines = [title]
    lines.extend(f"- {text}" for text in texts[:4])
    return lines


def _guest_turn(
    item_type: str,
    text: str,
    *,
    author_username: str | None = None,
    person_history: dict[str, Any] | None = None,
) -> str:
    history = person_history or {}
    comments = list(history.get("comments") or [])
    messages = list(history.get("messages") or [])
    wrote_comment = "sí" if comments or item_type in {"comment", "mention"} else "no"
    wrote_message = "sí" if messages or item_type in {"message", "dm"} else "no"
    lines = [
        f"Canal de este texto: {_channel_label(item_type)}.",
        f"Esta persona escribió por comentario: {wrote_comment}.",
        f"Esta persona escribió por mensaje privado: {wrote_message}.",
        *_history_lines("Otros comentarios de esta persona:", comments),
        *_history_lines("Otros mensajes privados de esta persona:", messages),
        f"Usuario: @{author_username or 'huesped'}",
        f"Mensaje del huésped:\n{(text or '').strip() or '(vacío)'}",
        "",
        "Responde corto y ejecutivo (1–2 frases). "
        "Idioma: toda la charla; mensajes cortos heredan el idioma del hilo. No mezcles. "
        "UN solo mensaje corto. Sin segunda burbuja. "
        "Saludo solo (sin valor/precio) → «¡Hola! 👋 Soy el asistente virtual de Black Cat Hostal. ¿En qué te puedo ayudar hoy?» y PARA. "
        "«hola valor» / valor / precios → search_rooms y da tarifas del CRUD YA. "
        "Una tarifa si preguntan un tipo; no inventes. Mensual: FAQ. "
        "Voluntariado → no aceptamos (corto). Ya estás en WhatsApp: NUNCA derives a WhatsApp ni mandes wa.me. "
        "Si no sabes o hay duda de cédula/beneficio → NO inventes: dilo breve y deriva a una persona del equipo "
        "(action escalate) avisando que te atenderá una persona por aquí. "
        "Tiempo/distancia → eta_only=true. Si se despide → despídete. JSON final.",
    ]
    return "\n".join(lines)


def _looks_like_reservation(text: str) -> bool:
    sample = (text or "").strip()
    if not sample:
        return False
    return bool(_RESERVATION_RE.search(sample))


def _strip_ig_mentions(text: str) -> str:
    """Remove @handles so '@hotel hola valor' is classified by the real words."""
    cleaned = re.sub(r"@[\w.]+", " ", text or "", flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _looks_like_price_question(text: str) -> bool:
    """True when the guest asks for rates («valor», precios, how much…)."""
    sample = _strip_ig_mentions(text or "")
    if not sample:
        return False
    # «¿Hay costo extra?» after parking/wifi must go to FAQ tools, not room rates.
    if _AMENITY_FEE_FOLLOWUP_RE.search(sample) and not _ROOM_PRICE_CONTEXT_RE.search(
        sample
    ):
        return False
    return bool(_PRICE_INTENT_RE.search(sample))


_SHARED_DORM_INFO_RE = re.compile(
    r"("
    r"(?:c[oó]mo\s+(?:son|es|funciona(?:n)?)|qu[eé]\s+(?:son|es|incluye|tal)|"
    r"descripci[oó]n|detalles?\s+de|info(?:rmaci[oó]n)?\s+(?:de|sobre))"
    r".{0,48}(?:compartid|dormitor|litera)"
    r"|(?:compartid|dormitor|litera).{0,48}"
    r"(?:c[oó]mo\s+(?:son|es|funciona(?:n)?)|qu[eé]\s+(?:son|es|incluye)|"
    r"descripci[oó]n|detalles?)"
    r"|habitaciones?\s+compartidas?\s+(?:como|c[oó]mo|qu[eé])"
    r"|las\s+habitaciones?\s+compartidas?"
    r"|las\s+compartidas?(?:\s+son)?"
    r"|compartidas?\s+(?:mixt|hombres|mujeres)"
    r")",
    re.IGNORECASE,
)


def _looks_like_shared_dorm_info(text: str) -> bool:
    """True for «¿cómo son las compartidas?» — description, not a date booking ask."""
    sample = _strip_ig_mentions(text or "")
    if not sample:
        return False
    if _looks_like_reservation(sample) and re.search(
        r"\d{1,2}[/-]\d{1,2}|\d{4}-\d{2}-\d{2}|del\s+\d+|al\s+\d+",
        sample,
        re.IGNORECASE,
    ):
        return False
    return bool(_SHARED_DORM_INFO_RE.search(sample))


def _shared_dorm_info_reply(db: Session, *, inbound_text: str) -> dict[str, Any]:
    """Deterministic dorm FAQ — avoid FNS tool loops on description asks."""
    from app.services.instagram_knowledge import search_common_answers, search_rooms

    rows = search_common_answers(db, query=None)
    dorm = next(
        (
            row
            for row in rows
            if str(row.get("topic") or "").strip().lower()
            in {"dormitory", "compartida", "shared", "shared_dorm"}
        ),
        None,
    )
    if dorm is None:
        dorm = next(
            (
                row
                for row in rows
                if "compart" in str(row.get("keywords") or "").lower()
                and "tarifa" not in str(row.get("topic") or "").lower()
                and "price" not in str(row.get("topic") or "").lower()
                and "precio" not in str(row.get("topic") or "").lower()
            ),
            None,
        )
    answer = str((dorm or {}).get("answer") or (dorm or {}).get("answer_guide") or "").strip()
    if not answer:
        rooms = search_rooms(db)
        shared = next(
            (
                room
                for room in rooms
                if "compart" in str(room.get("name") or "").lower()
                or "compart" in str(room.get("type") or "").lower()
            ),
            None,
        )
        if shared:
            price = int(shared.get("price_clp") or 0)
            answer = (
                f"Habitación compartida: cama individual "
                f"{_format_clp(price)} por persona (noche), "
                "wifi y desayuno incluidos."
            )
        else:
            answer = "Habitación compartida por cama, con wifi y desayuno."
    # Guest-facing: drop internal model notes from FAQ guide.
    answer = re.sub(
        r"\(no inventes[^)]*\)",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    answer = re.sub(
        r"pregunta\s+cu[aá]l\s+requiere(?:\s*\([^)]*\))?\.?",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    answer = re.sub(
        r"\(no preguntes[^)]*\)\.?",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    answer = re.sub(
        r"Para reservar una cama,\s*escribir por WhatsApp con fechas\.?",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    # Description asks are not a booking: do not push men/women choice yet.
    answer = re.sub(
        r"(?:Tenemos compartidas solo para hombres y solo para mujeres;\s*)?"
        r"(?:¿?\s*(?:cu[aá]l requieres|cu[aá]l necesitas)\??|pregunta cu[aá]l requiere)\.?",
        "",
        answer,
        flags=re.IGNORECASE,
    )
    answer = polish_guest_message(re.sub(r"\s{2,}", " ", answer).strip(" .;"))
    if answer and answer[-1] not in ".!?":
        answer += "."
    return {
        "action": "reply",
        "message": answer,
        "reason": "shared_dorm_faq",
        "model": "rule:shared_dorm_faq",
        "map_image_url": "",
        "maps_url": "",
    }


def looks_like_hotel_inquiry(text: str) -> bool:
    """Prices, rooms, booking, location, amenities — not social compliments."""
    sample = _strip_ig_mentions(text or "")
    if not sample:
        return False
    if _looks_like_price_question(sample) or _looks_like_reservation(sample):
        return True
    return bool(_HOTEL_INQUIRY_RE.search(sample))


def _looks_like_greeting_only(text: str) -> bool:
    """True for one or several greeting bubbles sent in a burst (hola + buenas)."""
    sample = _strip_ig_mentions(text or "")
    if not sample or len(sample) > 120:
        return False
    # «Hola valor» is a price ask, not a bare hello.
    if _looks_like_price_question(sample):
        return False
    lines = [line.strip() for line in sample.splitlines() if line.strip()]
    if not lines:
        return False
    return all(bool(_GREETING_ONLY_RE.match(line)) for line in lines)


def _format_clp(amount: int) -> str:
    return f"${amount:,}".replace(",", ".")


def _strip_shared_choice_question(message: str) -> str:
    """Drop the men/women booking question from photo and description replies."""
    text = re.sub(
        r"\s*(?:Tenemos compartidas solo para hombres y solo para mujeres;\s*)?"
        r"(?:¿?\s*(?:cu[aá]l requieres|cu[aá]l necesitas)\??)",
        "",
        message or "",
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s{2,}", " ", text).strip(" ;")
    if text and text[-1] not in ".!?😊👋":
        text += "."
    return text


def _room_is_shared(room: dict[str, Any]) -> bool:
    blob = f"{room.get('name') or ''} {room.get('type') or ''}".lower()
    return any(token in blob for token in ("compart", "dormitor", "shared"))


def _guest_facing_room_name(room: dict[str, Any], lang: str) -> str:
    name = str(room.get("name") or room.get("type") or "").strip()
    room_type = str(room.get("type") or "").strip()
    if _room_is_shared(room):
        if lang == "en":
            return "shared bed"
        if lang == "pt":
            return "cama compartilhada"
        return "habitación compartida"
    if lang == "en":
        lowered = f"{name} {room_type}".lower()
        if "triple" in lowered:
            return "triple room"
        if any(token in lowered for token in ("matrimonial", "queen", "king", "suite", "twin", "double")):
            return "double room"
    return polish_guest_message(name) or name


def _rooms_matching_price_ask(
    rooms: list[dict[str, Any]],
    inbound_text: str,
) -> list[dict[str, Any]]:
    """Keep only the room type the guest asked about, using catalog names/types."""
    sample = _strip_ig_mentions(inbound_text or "").lower()
    if not sample:
        return rooms
    wants_shared = bool(
        re.search(
            r"compartid|compartilh|shared(?:\s+bed|\s+room)?|dormitor|\bcama\b|\bbunk\b",
            sample,
        )
    )
    wants_private = bool(
        re.search(r"\bprivad|\bprivate\b|matrimonial|queen|king|suite|twin|triple|double", sample)
    )
    matched: list[dict[str, Any]] = []
    for room in rooms:
        blob = f"{room.get('name') or ''} {room.get('type') or ''}".lower()
        tokens = [
            token
            for token in re.findall(r"[a-záéíóúñ0-9]+", blob)
            if len(token) >= 4 and token not in {"habitacion", "habitación", "room", "estandar", "estándar"}
        ]
        hit = any(token in sample for token in tokens)
        if wants_shared and _room_is_shared(room):
            hit = True
        if wants_private and not _room_is_shared(room):
            if re.search(r"matrimonial|queen|king|suite|twin|double", sample):
                hit = any(
                    token in blob
                    for token in ("matrimonial", "queen", "king", "suite", "twin", "double")
                )
            elif "triple" in sample:
                hit = "triple" in blob
            elif re.search(r"\bprivad|\bprivate\b", sample):
                hit = True
        if hit:
            matched.append(room)
    return matched or rooms


def _price_summary_reply(
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministic rates from Rooms CRUD — never invent prices."""
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    from app.core.database import SessionLocal
    from app.services.instagram_knowledge import search_rooms

    with SessionLocal() as db:
        rooms = _rooms_matching_price_ask(search_rooms(db), inbound_text)
    bits: list[str] = []
    for room in rooms:
        name = _guest_facing_room_name(room, lang)
        price = int(room.get("price_clp") or 0)
        if not name or price <= 0:
            continue
        bits.append(f"{name} {_format_clp(price)}")
    if not bits:
        body = (
            "We don't have room rates loaded yet."
            if lang == "en"
            else "Aún no hay tarifas de habitaciones cargadas en el panel."
        )
    elif lang == "en":
        body = (
            f"{bits[0]} per night."
            if len(bits) == 1
            else "From " + ", ".join(bits) + " (per night)."
        )
    elif lang == "pt":
        body = (
            f"{bits[0]} por noite."
            if len(bits) == 1
            else "A partir de " + ", ".join(bits) + " (por noite)."
        )
    else:
        body = (
            f"{bits[0]} por noche."
            if len(bits) == 1
            else "Desde " + ", ".join(bits) + " (noche)."
        )
    if bits and not is_follow_up:
        if lang == "en":
            message = f"Hi! {body}"
        elif lang == "pt":
            message = f"Olá! {body}"
        else:
            message = f"Hola! {body}"
    else:
        message = body
    return {
        "action": "reply",
        "message": message,
        "reason": "price_question",
        "model": "rule:prices_rooms_crud",
        "map_image_url": "",
        "maps_url": "",
    }


def _looks_like_thanks_only(text: str) -> bool:
    sample = (text or "").strip()
    if not sample or len(sample) > 80:
        return False
    lines = [line.strip() for line in sample.splitlines() if line.strip()]
    if not lines:
        return False
    return all(bool(_THANKS_ONLY_RE.match(line)) for line in lines)


def _looks_like_goodbye_only(text: str) -> bool:
    sample = (text or "").strip()
    if not sample or len(sample) > 120:
        return False
    lines = [line.strip() for line in sample.splitlines() if line.strip()]
    if not lines:
        return False
    if all(bool(_GOODBYE_ONLY_RE.match(line)) for line in lines):
        return True
    # Closing thanks after a resolved booking/help should get a short farewell.
    return _looks_like_thanks_only(sample)


def _looks_like_distance_question(text: str) -> bool:
    sample = (text or "").strip()
    if not sample:
        return False
    return bool(_DISTANCE_QUESTION_RE.search(sample))


def _looks_like_short_ack(text: str) -> bool:
    sample = (text or "").strip()
    if not sample or len(sample) > 80:
        return False
    lines = [line.strip() for line in sample.splitlines() if line.strip()]
    if not lines:
        return False
    return all(bool(_SHORT_ACK_RE.match(line)) for line in lines)


_CHILD_POLICY_RE = re.compile(
    r"\b("
    r"niñ[oa]s?|ninos?|beb[eé]s?|menor(?:es)?(?:\s+de\s+edad)?"
    r"|child(?:ren)?|kids?|infant"
    r")\b",
    re.IGNORECASE,
)
_STATED_PARTY_RE = re.compile(
    r"(?:somos|viajamos|seremos|we\s+are|we're)\s+\d+"
    r"|\b\d+\s*(?:personas?|adultos?|pax|hu[eé]spedes|guests|people)\b"
    r"|grupo\s+de\s+\d+",
    re.IGNORECASE,
)
_INVENTED_PARTY_RE = re.compile(
    r"(?:,?\s*)?(?:si quieres,?\s*)?(?:te comparto\s+)?"
    r"(?:las\s+)?habitaciones(?:\s+disponibles)?\s+para\s+(?:los\s+)?(?:\w+|\d+)"
    r"|para\s+los\s+(?:tres|cuatro|cinco|dos)"
    r"|para\s+\d+\s+personas",
    re.IGNORECASE,
)


def _looks_like_children_policy(text: str) -> bool:
    sample = (text or "").strip()
    if not sample or len(sample) > 180:
        return False
    return bool(_CHILD_POLICY_RE.search(sample))


def _guest_stated_party_size(text: str) -> bool:
    return bool(_STATED_PARTY_RE.search(text or ""))


def _strip_invented_party_size(message: str, *, guest_text: str) -> str:
    """Drop a party size the guest never stated, such as «para los tres»."""
    text = message or ""
    if not text or _guest_stated_party_size(guest_text):
        return text
    cleaned = _INVENTED_PARTY_RE.sub("", text)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ,;.")
    if cleaned and cleaned[-1] not in ".!?😊👋":
        cleaned += "."
    return cleaned or text


def _children_faq_row(db: Session) -> dict[str, Any] | None:
    from app.services.instagram_knowledge import search_common_answers

    for row in search_common_answers(db, query=None):
        blob = " ".join(
            str(row.get(key) or "")
            for key in ("topic", "keywords", "question", "answer", "answer_guide")
        ).lower()
        if _CHILD_POLICY_RE.search(blob):
            return row
    return None


def _children_policy_reply(
    db: Session,
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Answer children questions from FAQ only; otherwise hand off without inventing."""
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    faq = _children_faq_row(db)
    answer = str((faq or {}).get("answer") or (faq or {}).get("answer_guide") or "").strip()
    if answer:
        message = polish_guest_message(answer)
        message = _strip_invented_party_size(
            message,
            guest_text=" ".join([*prior_texts, inbound_text]),
        )
        action = "reply"
        reason = "children_faq"
        model = "rule:children_faq"
    elif lang == "en":
        message = (
            "I don't have the children policy loaded. "
            "I'm handing you over to a member of the hotel team so they can confirm it here."
        )
        action = "escalate"
        reason = "children_policy_unknown"
        model = "rule:children_unknown"
    elif lang == "pt":
        message = (
            "Não tenho a política de crianças carregada. "
            "Vou te transferir para uma pessoa da equipe para confirmar por aqui."
        )
        action = "escalate"
        reason = "children_policy_unknown"
        model = "rule:children_unknown"
    else:
        message = (
            "No tengo cargada la política de niños. "
            "Te comparto con una persona del equipo para que te lo confirme por aquí. 😊"
        )
        action = "escalate"
        reason = "children_policy_unknown"
        model = "rule:children_unknown"
    message = apply_time_greeting(message, is_follow_up=is_follow_up)
    message = sanitize_outbound_message(message)
    return {
        "action": action,
        "message": message,
        "reason": reason,
        "model": model,
        "map_image_url": "",
        "maps_url": "",
    }


def _looks_like_volunteer(text: str) -> bool:
    return bool(_VOLUNTEER_RE.search(text or ""))


def _looks_like_guest_providing_document(text: str) -> bool:
    """True when the guest is giving their own RUT/passport, not asking about the rule."""
    sample = (text or "").strip()
    if not sample or not _DOC_ID_RE.search(sample):
        return False
    if re.search(
        r"\b(mi|mis)\s+(pasaporte|rut|c[eé]dula|dni|carnet|documento)\b",
        sample,
        re.IGNORECASE,
    ):
        return True
    # "Pasaporte 1212121", "RUT 12.345.678-9" — the value must contain a digit.
    return bool(
        re.search(
            r"\b(pasaporte|rut|c[eé]dula|dni|carnet)\b[\s:.#-]*[A-Z0-9.\-]*\d[A-Z0-9.\-]*",
            sample,
            re.IGNORECASE,
        )
    )


def _looks_like_doc_id_question(text: str) -> bool:
    sample = (text or "").strip()
    if not sample:
        return False
    if not _DOC_ID_RE.search(sample):
        return False
    # A booking form answer ("Pasaporte 1212121") must reach the booking flow.
    if _looks_like_guest_providing_document(sample):
        return False
    # Birthday FAQ already covers cédula for that benefit; other ID asks → WhatsApp.
    if re.search(r"cumplea[nñ]os|birthday|fans?", sample, re.IGNORECASE):
        return False
    return True


def _skip_reply(reason: str) -> dict[str, Any]:
    return {
        "action": "skip",
        "message": "",
        "reason": reason,
        "model": f"rule:{reason}",
        "map_image_url": "",
        "maps_url": "",
    }


def _volunteer_reply(
    *,
    inbound_text: str,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = "We're not accepting volunteers right now."
    elif lang == "pt":
        message = "No momento não estamos aceitando voluntariado."
    else:
        message = "Por ahora no estamos aceptando voluntariado."
    return {
        "action": "reply",
        "message": message,
        "reason": "volunteer_closed",
        "model": "rule:volunteer",
        "map_image_url": "",
        "maps_url": "",
    }


def _unknown_whatsapp_reply(
    db: Session,
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
    reason: str = "unknown_whatsapp",
) -> dict[str, Any]:
    del db  # Already on WhatsApp; never redirect to WhatsApp.
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = (
            "I don't have that exact information. "
            "I'm handing you over to a member of the hotel team so they can assist you here."
        )
    elif lang == "pt":
        message = (
            "Não tenho essa informação exata. "
            "Vou te transferir para uma pessoa da equipe do hotel para te atender por aqui."
        )
    elif reason == "doc_id_whatsapp":
        message = (
            "¡Con gusto! Te comparto con una persona del equipo "
            "para revisar ese documento por aquí. 😊"
        )
    else:
        message = CONFUSED_REPLY_ES
    message = apply_time_greeting(message, is_follow_up=is_follow_up)
    message = sanitize_outbound_message(message)
    # Confusion asks the guest to repeat; it does not hand the chat to a person.
    action = "reply" if message == CONFUSED_REPLY_ES else "escalate"
    return {
        "action": action,
        "message": message,
        "reason": reason,
        "model": f"rule:{reason}",
        "map_image_url": "",
        "maps_url": "",
    }


_VOLUME_EVENT_PATTERNS = (
    r"\b(varias|m[aá]s\s+de\s+una|m[uú]ltiples|distintas|diferentes)\s+(habitaciones|cuartos|piezas)\b",
    r"\bhabitaciones?\s+(para\s+)?(un\s+)?grupo\b",
    r"\bgrupo\s+de\s+(?:\d+|veinte|treinta|quince|diez|cinco)",
    r"\bviajamos\s+en\s+grupo\b",
    r"\b(corporativ[oa]|empresarial|convenio|tarifa\s+especial|precio\s+especial|descuento\s+por\s+volumen|volumen|mayorista|para\s+una\s+empresa|para\s+la\s+empresa)\b",
    r"\b(cotiz[a-záéíóúñ]*|proforma)\b",
    r"\b(evento|eventos|boda|fiesta\s+privada|actividad\s+privada|arriendo\s+completo|hotel\s+completo|todo\s+el\s+hotel|buyout)\b",
    r"\b(cumplea[ñn]os|celebraci[oó]n|coctel|c[oó]ctel|conferencia|seminario)\b",
    r"\bmatrimonio\s+(para|con|de\s+\d)",
    r"\breuni[oó]n\s+(privada|corporativa|para\s+\d|de\s+\d)",
)


_BOOKING_GUEST_INPUT_ERRORS = frozenset(
    {
        "missing_identity",
        "passport_needs_full_name",
        "identity_not_confirmed",
        "missing_guest_contact_details",
        "missing_shared_dorm_preference",
        "already_has_active_booking",
        "no_active_booking",
        "old_booking_not_found",
        "multiple_active_bookings",
        "missing_old_booking_id",
        "room_code_not_in_availability",
        "no_availability_new_dates",
    }
)


def _is_booking_system_failure(result: dict[str, Any]) -> bool:
    """True only when the booking system itself failed (not missing guest data)."""
    if result.get("timeout"):
        return True
    if result.get("ok") is not False:
        return False
    if any(str(key).startswith("needs_") and result.get(key) for key in result):
        return False
    return str(result.get("error") or "").strip() not in _BOOKING_GUEST_INPUT_ERRORS


def _looks_like_volume_quote_or_event(text: str) -> bool:
    sample = f" {(text or '').lower()} "
    for pattern in _VOLUME_EVENT_PATTERNS:
        if re.search(pattern, sample):
            return True
    for match in re.finditer(r"\b(\d+)\s*(o\s*m[aá]s\s*)?(habitaciones|cuartos|piezas)\b", sample):
        try:
            if int(match.group(1)) >= 2:
                return True
        except ValueError:
            continue
    return False


def _volume_quote_event_reply(
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = (
            "That kind of quote is coordinated directly by a member of our hotel team. "
            "I'm handing you over so they can assist you here."
        )
    elif lang == "pt":
        message = (
            "Esse tipo de cotação é coordenado diretamente por uma pessoa da nossa equipe. "
            "Vou te transferir para que te atendam por aqui."
        )
    else:
        message = (
            "¡Con gusto! Te comparto con una persona de nuestro equipo "
            "para coordinar esa cotización por aquí. 😊"
        )
    message = apply_time_greeting(message, is_follow_up=is_follow_up)
    message = sanitize_outbound_message(message)
    return {
        "action": "escalate",
        "message": message,
        "reason": "volume_quote_or_event_handoff",
        "model": "rule:volume_quote_event",
        "map_image_url": "",
        "maps_url": "",
        "image_urls": [],
    }


def _already_offered_help(prior: list[dict[str, Any]] | None) -> bool:
    for turn in reversed(prior or []):
        if turn.get("role") != "assistant":
            continue
        text = (turn.get("content") or "").strip().lower()
        return any(
            phrase in text
            for phrase in (
                "en qué te podemos ayudar",
                "en que te podemos ayudar",
                "en qué te puedo ayudar",
                "en que te puedo ayudar",
                "how can i help",
                "em que posso",
                "soy catbot",
                "i'm catbot",
                "im catbot",
                "sou o catbot",
                "je suis catbot",
                "ich bin catbot",
            )
        )
    return False


def _human_greeting_reply(
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
    skip_duplicate_greeting: bool = True,
) -> dict[str, Any]:
    """Short human hello — never dump a sales brochure on a bare greeting."""
    # People often send "Hola" then "Buenas" as separate bubbles: answer once only.
    # Only skip when the caller says the previous help offer was very recent.
    if skip_duplicate_greeting and is_follow_up and _already_offered_help(prior):
        return {
            "action": "skip",
            "message": "",
            "reason": "duplicate_greeting",
            "model": "rule:greeting",
            "map_image_url": "",
            "maps_url": "",
        }
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if is_follow_up:
        if lang == "en":
            message = "Hi! How can I help you?"
        elif lang == "pt":
            message = "Olá! Em que posso ajudar?"
        elif lang == "fr":
            message = "Bonjour ! Comment puis-je vous aider ?"
        elif lang == "de":
            message = "Hallo! Wie kann ich helfen?"
        else:
            message = "¡Hola! ¿En qué te puedo ayudar?"
    elif lang == "en":
        message = "Hi! 👋 I'm the virtual assistant of Black Cat Hostal. How can I help you today?"
    elif lang == "pt":
        message = "Olá! 👋 Sou o assistente virtual do Black Cat Hostal. Em que posso ajudar hoje?"
    elif lang == "fr":
        message = "Bonjour ! 👋 Je suis l'assistant virtuel de Black Cat Hostal. Comment puis-je vous aider ?"
    elif lang == "de":
        message = "Hallo! 👋 Ich bin der virtuelle Assistent von Black Cat Hostal. Wie kann ich helfen?"
    else:
        message = "¡Hola! 👋 Soy el asistente virtual de Black Cat Hostal. ¿En qué te puedo ayudar hoy?"
    return {
        "action": "reply",
        "message": message,
        "reason": "greeting_only",
        "model": "rule:greeting",
        "map_image_url": "",
        "maps_url": "",
    }


def _goodbye_reply(
    *,
    inbound_text: str,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = "Bye! Take care."
    elif lang == "pt":
        message = "Tchau! Cuide-se."
    elif lang == "fr":
        message = "Au revoir !"
    elif lang == "de":
        message = "Tschüss! Bis bald."
    else:
        message = "¡Chao! Que estés bien."
    return {
        "action": "reply",
        "message": message,
        "reason": "goodbye",
        "model": "rule:goodbye",
        "map_image_url": "",
        "maps_url": "",
    }


def _short_driving_eta_message(route: dict[str, Any], language: str) -> str:
    replies = route.get("replies") if isinstance(route.get("replies"), dict) else {}
    if language in replies and str(replies.get(language) or "").strip():
        return str(replies[language]).strip()
    minutes = route.get("duration_minutes")
    if minutes is None:
        minutes = _spoken_minutes_from_duration(str(route.get("duration") or ""))
    if minutes is None:
        return str(replies.get("es") or route.get("summary") or "").strip()
    if language == "en":
        return f"About {minutes} min by car."
    if language == "pt":
        return f"Fica a uns {minutes} min de carro."
    if language == "fr":
        return f"Environ {minutes} min en voiture."
    if language == "de":
        return f"Etwa {minutes} Min. mit dem Auto."
    return f"Estás a unos {minutes} min en auto."


def _spoken_minutes_from_duration(duration: str) -> int | None:
    text = str(duration or "").strip().lower()
    if not text:
        return None
    total = 0
    found = False
    for match in re.finditer(r"(\d+)\s*(h|hr|hora|horas|min|mins|minute|minutes)?", text):
        value = int(match.group(1))
        unit = (match.group(2) or "").lower()
        if unit.startswith("h"):
            total += value * 60
            found = True
        elif unit.startswith("min") or not unit:
            total += value
            found = True
    return total if found else None


_WHERE_TO_BOOK_RE = re.compile(
    r"("
    r"por\s+d[oó]nde\s+reserv|"
    r"d[oó]nde\s+reserv|"
    r"c[oó]mo\s+reserv|"
    r"where\s+(?:do\s+i\s+)?(?:book|reserve)|"
    r"how\s+(?:do\s+i\s+)?(?:book|reserve)|"
    r"link\s+(?:de\s+)?(?:reserva|whatsapp)|"
    r"cual\s+es\s+el\s+whatsapp|"
    r"cu[aá]l\s+es\s+el\s+whatsapp|"
    r"pasame\s+el\s+whatsapp|"
    r"n[uú]mero\s+de\s+whatsapp"
    r")",
    re.IGNORECASE,
)


def _looks_like_where_to_book(text: str) -> bool:
    return bool(_WHERE_TO_BOOK_RE.search(text or ""))


_DIRECT_PHONE_ASK_RE = re.compile(
    r"("
    r"n[uú]mero\s+de\s+(?:tel[eé]fono|contacto|whatsapp|wsp|celular)|"
    r"\btel[eé]fonos?\b|\bcelular(?:es)?\b|\bphone\s+number\b|\bphone\b|"
    r"cu[aá]l\s+es\s+(?:el|tu|su|your)\s+(?:n[uú]mero|tel[eé]fono|whatsapp|wsp|celular|phone)|"
    r"(?:pas[ae]me|dame|me\s+das|me\s+pasas|send\s+me)\s+el\s+"
    r"(?:n[uú]mero|tel[eé]fono|whatsapp|wsp|celular|phone)"
    r")",
    re.IGNORECASE,
)


def looks_like_direct_phone_ask(text: str) -> bool:
    """True when the guest asks for the phone itself, not a booking."""
    sample = _strip_ig_mentions(text or "")
    if not sample or re.search(r"n[uú]mero\s+de\s+personas", sample, re.IGNORECASE):
        return False
    return bool(_DIRECT_PHONE_ASK_RE.search(sample))


def _phone_number_only_reply(db: Session) -> dict[str, Any]:
    """Plain +56 number. No WhatsApp URL."""
    info = hostel_info_dict(db)
    number = whatsapp_phone_display(str(info.get("whatsapp_url") or ""))
    return {
        "action": "reply",
        "message": number,
        "reason": "phone_number_only",
        "model": "rule:phone",
        "map_image_url": "",
        "maps_url": "",
    }


def _public_reply_leaks_contact(message: str) -> bool:
    sample = message or ""
    if re.search(r"wa\.me/|api\.whatsapp\.com|whatsapp", sample, re.IGNORECASE):
        return True
    return bool(re.search(r"(?:\+?\d[\d\s\-.]{7,}\d)", sample))


def _public_dm_invite_reply(inbound_text: str) -> dict[str, Any]:
    """Public comments never publish phone numbers or WhatsApp links."""
    sample = (inbound_text or "").lower()
    if re.search(r"\b(oi|olá|ola|preço|preco|quarto|telefone)\b", sample):
        message = "Oi! Nos chama no privado para te atender ou passar mais informação."
    elif re.search(r"\b(hello|hi|please|price|room|book|phone)\b", sample) and not re.search(
        r"[áéíóúñ]|precio|tel[eé]fono|n[uú]mero|reserv|cu[aá]l|whatsapp",
        sample,
    ):
        message = (
            "Hi! Please message us privately so we can help you or share more information."
        )
    else:
        message = "Hola! Escríbenos en privado para atenderte o para más información."
    return {
        "action": "reply",
        "message": message,
        "reason": "public_comment_private",
        "model": "rule:public-comment",
        "map_image_url": "",
        "maps_url": "",
    }


def _reservation_whatsapp_reply(
    db: Session,
    *,
    inbound_text: str,
    is_follow_up: bool,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fast path on WhatsApp: ask for dates and guest count directly here."""
    del db
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = "Please share your check-in/check-out dates and number of guests so we can help you here."
    elif lang == "pt":
        message = "Me informa as datas de entrada e saída e quantas pessoas vêm para te ajudar por aqui."
    elif lang == "fr":
        message = "Indiquez-moi vos dates d'arrivée/départ et le nombre de personnes pour vous aider ici."
    elif lang == "de":
        message = "Nenne mir bitte An- und Abreisedatum sowie die Personenanzahl, damit wir dir hier helfen können."
    else:
        message = "Indícame fechas de entrada y salida y cuántas personas vienen para ayudarte por aquí."
    message = apply_time_greeting(message, is_follow_up=is_follow_up)
    message = sanitize_outbound_message(message)
    return {
        "action": "reply",
        "message": message,
        "reason": "reservation_whatsapp",
        "model": "rule:reservation",
        "map_image_url": "",
        "maps_url": "",
    }


_AVAILABILITY_CLAIM_RE = re.compile(
    r"(?:"
    r"hay\s+(?:cupo|disponib)|"
    r"tenemos\s+(?:cupo|disponib)|"
    r"s[ií]\s+hay|"
    r"available|"
    r"we\s+have\s+(?:availability|rooms?|beds?)|"
    r"no\s+hay\s+(?:cupo|disponib)|"
    r"sin\s+cupo|"
    r"sold\s+out|"
    r"para\s+(?:el|la|los|las)\s+\d|"
    r"otra(?:s)?\s+fecha|"
    r"otros?\s+d[ií]as|"
    r"la\s+semana\s+siguiente|"
    r"m[aá]s\s+adelante\s+hay|"
    r"despu[eé]s\s+hay|"
    r"hay\s+despu[eé]s"
    r")",
    re.IGNORECASE,
)
_POSITIVE_AVAIL_RE = re.compile(
    r"(?:"
    r"hay\s+(?:cupo|disponib)|"
    r"tenemos\s+(?:cupo|disponib)|"
    r"s[ií]\s+hay|"
    r"available|"
    r"we\s+have\s+(?:availability|rooms?|beds?)|"
    r"m[aá]s\s+adelante\s+hay|"
    r"despu[eé]s\s+hay|"
    r"hay\s+despu[eé]s"
    r")",
    re.IGNORECASE,
)


_GUEST_DATE_INTENT_RE = re.compile(
    r"(?:"
    r"\b\d{1,2}(?:\s*(?:al|-|/)\s*\d{1,2})?\b|"
    r"\b(?:ene|feb|mar|abr|may|jun|jul|ago|sep|oct|nov|dic|"
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|octubre|noviembre|diciembre|"
    r"january|february|march|april|june|july|august|"
    r"september|october|november|december)\b|"
    r"disponib|cupo|compartida"
    r")",
    re.IGNORECASE,
)
_PHOTO_REQUEST_RE = re.compile(
    r"\bfot(?:o|os|ito|itos|ograf[ií]as?)\b|\bim[aá]gen(?:es)?\b|"
    r"\bphotos?\b|\bpictures?\b|\bpics?\b",
    re.IGNORECASE,
)
_CANCEL_INTENT_RE = re.compile(
    r"(?:"
    r"cancel[aáe]?r?(?:la|lo|las|los)?"
    r"|anul[aáe]?r?(?:la|lo)?"
    r"|borra(?:r)?(?:la|lo)?"
    r"|elimina(?:r)?(?:la|lo)?"
    r"|ya\s+no\s+la\s+necesito"
    r"|ya\s+no\s+necesito"
    r"|no\s+la\s+quiero"
    r")",
    re.IGNORECASE,
)


def looks_like_cancel_intent(text: str) -> bool:
    return bool(_CANCEL_INTENT_RE.search(str(text or "")))


_DROP_REQUEST_RE = re.compile(
    r"("
    r"ya\s+no\s+(?:la|lo|las|los)?\s*necesito"
    r"|ya\s+no\s+quiero"
    r"|olv[ií]dalo"
    r"|d[eé]jalo(?:\s+as[ií])?"
    r"|no\s+hace\s+falta"
    r"|never\s+mind"
    r"|forget\s+it"
    r"|deixa(?:\s+pra\s+l[aá])?"
    r"|no,?\s+gracias"
    r")",
    re.IGNORECASE,
)


def _looks_like_drop_request(text: str) -> bool:
    sample = (text or "").strip()
    if not sample or len(sample) > 80:
        return False
    if re.search(r"cancel|anul|elimin", sample, re.IGNORECASE):
        return False
    return bool(_DROP_REQUEST_RE.search(sample))


def _drop_request_reply(
    *,
    inbound_text: str,
    prior: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    if lang == "en":
        message = "No problem, thanks for letting me know."
    elif lang == "pt":
        message = "Sem problemas, obrigado por avisar."
    else:
        message = "Perfecto, gracias por avisar."
    return {
        "action": "reply",
        "message": message,
        "reason": "guest_dropped_request",
        "model": "rule:drop_request",
        "map_image_url": "",
        "maps_url": "",
    }


def _fns_availability_snapshot(result: dict[str, Any]) -> dict[str, Any]:
    rooms = [row for row in (result.get("rooms") or []) if isinstance(row, dict)]
    available = bool(result.get("available")) and bool(rooms)
    summary = str(result.get("availability_summary") or result.get("message") or "")
    if "NO HAY CUPO" in summary.upper():
        available = False
    shared_available = bool(result.get("shared_available")) and available
    return {
        "checked": True,
        "ok": result.get("ok", True) is not False,
        "available": available,
        "shared_available": shared_available,
        "summary": summary,
        "start_date": str(result.get("start_date") or ""),
        "end_date": str(result.get("end_date") or ""),
        "date_normalized": bool(result.get("date_normalized")),
        "original_start_date": str(result.get("original_start_date") or ""),
        "original_end_date": str(result.get("original_end_date") or ""),
        "source": str(result.get("source") or "fns_motor_search_availability"),
    }


def _guest_blob_from_messages(messages: list[dict[str, Any]]) -> str:
    return " ".join(
        _guest_raw_text(str(turn.get("content") or ""))
        for turn in messages
        if turn.get("role") == "user"
    )


async def _run_reply_loop(
    *,
    db: Session,
    messages: list[dict[str, Any]],
    base: str,
    model: str,
    headers: dict[str, str],
    is_follow_up: bool = False,
    enforce_fns_availability: bool = False,
) -> dict[str, Any]:
    route_reply: dict[str, Any] | None = None
    room_photo_urls: list[str] = []
    last_fns_availability: dict[str, Any] | None = None
    fns_tool_failed = False
    availability_nudge_sent = False
    photo_nudge_sent = False
    wa_booking_progress_sent = False
    json_retry_used = False

    async with httpx.AsyncClient(timeout=45.0) as client:
        for _ in range(7):
            response = await client.post(
                f"{base}/chat/completions",
                headers=headers,
                json={
                    "model": model,
                    "temperature": 0.25,
                    "tools": DEEPSEEK_TOOLS,
                    "tool_choice": "auto",
                    "messages": messages,
                },
            )
            if response.status_code >= 400:
                raise DeepSeekError(
                    f"DeepSeek error HTTP {response.status_code}",
                    details=response.text[:800],
                )

            payload = response.json()
            try:
                message = payload["choices"][0]["message"]
            except (KeyError, IndexError, TypeError) as exc:
                raise DeepSeekError("Formato inesperado de DeepSeek", details=payload) from exc

            tool_calls = message.get("tool_calls") or []
            if tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content"),
                        "tool_calls": tool_calls,
                    }
                )
                for call in tool_calls:
                    fn = call.get("function") or {}
                    name = fn.get("name") or ""
                    args = _parse_tool_args(fn.get("arguments"))
                    if (
                        not wa_booking_progress_sent
                        and name
                        in {
                            "create_room_booking",
                            "change_room_booking",
                            "cancel_room_booking",
                        }
                    ):
                        wa_booking_progress_sent = (
                            await _notify_whatsapp_booking_progress(name)
                        )
                    tool_timeout = (
                        BOOKING_TOOL_TIMEOUT_SECONDS
                        if name in _BOOKING_TOOL_NAMES
                        else DEFAULT_TOOL_TIMEOUT_SECONDS
                    )
                    try:
                        result = await asyncio.wait_for(
                            call_reply_tool(name, args),
                            timeout=tool_timeout,
                        )
                    except asyncio.TimeoutError:
                        result = {
                            "ok": False,
                            "error": (
                                f"La tool {name} tardó demasiado "
                                f"(>{int(tool_timeout)}s). "
                                "Di de forma profesional que no pudiste consultar el sistema "
                                "y que pasarás la conversación a una persona del equipo del hotel. "
                                "NO inventes cupo ni digas que no hay cupo."
                            ),
                            "timeout": True,
                        }
                    if name in {
                        "search_room_availability",
                        "create_room_booking",
                        "change_room_booking",
                        "cancel_room_booking",
                        "check_guest_bookings",
                    } and isinstance(result, dict):
                        fns_tool_failed = _is_booking_system_failure(result)
                    if (
                        name == "search_room_availability"
                        and isinstance(result, dict)
                        and result.get("ok") is not False
                        and not result.get("timeout")
                    ):
                        last_fns_availability = _fns_availability_snapshot(result)
                    if (
                        name == "get_directions_from_hostel"
                        and isinstance(result, dict)
                        and result.get("ok")
                    ):
                        route_reply = result
                    if (
                        name == "get_room_photos"
                        and isinstance(result, dict)
                        and result.get("ok")
                    ):
                        urls = [
                            str(u).strip()
                            for u in (result.get("image_urls") or [])
                            if str(u).strip().startswith("https://")
                        ]
                        if not urls:
                            for row in result.get("photos") or []:
                                if isinstance(row, dict):
                                    u = str(row.get("image_url") or "").strip()
                                    if u.startswith("https://"):
                                        urls.append(u)
                        if urls:
                            room_photo_urls = urls[:6]
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.get("id") or name,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                continue

            content = (message.get("content") or "").strip()
            try:
                data = _extract_json(content)
            except DeepSeekError:
                if json_retry_used:
                    raise
                json_retry_used = True
                messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Tu respuesta anterior no fue JSON válido. Responde de nuevo "
                            'SOLO con un objeto JSON válido: {"action": "reply", "message": "..."}'
                        ),
                    }
                )
                continue
            action = str(data.get("action") or "").strip().lower()
            if action not in {"reply", "escalate"}:
                action = "escalate"
            reply_message = str(data.get("message") or "").strip()
            reason = str(data.get("reason") or "").strip()

            if fns_tool_failed:
                guest_lang = _route_language(messages)
                if guest_lang == "en":
                    handoff = (
                        "I couldn't reach our booking system right now. "
                        "I'm handing you over to a member of the hotel team so they can assist you here."
                    )
                elif guest_lang == "pt":
                    handoff = (
                        "Não consegui consultar nosso sistema de reservas no momento. "
                        "Vou te transferir para uma pessoa da equipe do hotel para te atender por aqui."
                    )
                else:
                    handoff = (
                        "En este momento no pude consultar el sistema de reservas. "
                        "¡Con gusto! Te comparto con una persona del equipo para que te ayude por aquí. 😊"
                    )
                return {
                    "action": "escalate",
                    "message": handoff,
                    "reason": "fns_error_human_handoff",
                    "model": model,
                    "map_image_url": "",
                    "maps_url": "",
                    "image_urls": [],
                }

            # Hard stop: never invent FNS availability. Must call MCP
            # search_room_availability (FNS Motor) before yes/no cupo.
            # Cancel intents must NOT be redirected to availability.
            guest_blob = _guest_blob_from_messages(messages)
            # Prefer the latest guest turn for intent (avoid stale dates in history).
            latest_guest = ""
            for turn in reversed(messages):
                if turn.get("role") == "user":
                    latest_guest = _guest_raw_text(str(turn.get("content") or ""))
                    if latest_guest.strip():
                        break
            cancel_intent = bool(_CANCEL_INTENT_RE.search(latest_guest or guest_blob))
            photo_intent = bool(_PHOTO_REQUEST_RE.search(latest_guest or ""))
            if (
                photo_intent
                and action == "reply"
                and not room_photo_urls
                and not photo_nudge_sent
            ):
                # Photo asks must send photos, never be diverted into a
                # date/availability question (e.g. "foto de la compartida").
                photo_nudge_sent = True
                messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "STOP: el huésped pidió FOTOS. Llama get_room_photos ahora "
                            "con el tipo de habitación que pidió (si no lo dijo, usa la "
                            "última habitación mencionada en la conversación). "
                            "NO pidas fechas ni consultes disponibilidad. "
                            "Responde corto, por ejemplo «Aquí tienes las fotos de la compartida:»."
                        ),
                    }
                )
                continue
            guest_wants_dates = bool(
                _GUEST_DATE_INTENT_RE.search(latest_guest or "")
            ) and not cancel_intent and not photo_intent
            claims_availability = bool(
                _AVAILABILITY_CLAIM_RE.search(reply_message or "")
            )
            if (
                enforce_fns_availability
                and action == "reply"
                and cancel_intent
                and not any(
                    (call.get("function") or {}).get("name") == "cancel_room_booking"
                    for msg in messages
                    if msg.get("role") == "assistant"
                    for call in (msg.get("tool_calls") or [])
                )
                and not availability_nudge_sent
            ):
                # Reuse nudge flag so we only force tools once per loop.
                availability_nudge_sent = True
                messages.append({"role": "assistant", "content": content})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "STOP: el huésped pidió CANCELAR su reserva. "
                            "NO ofrezcas cupo ni habitaciones. "
                            "Llama check_guest_bookings y luego cancel_room_booking "
                            "(booking_id + guest_document o guest_confirmed=true). "
                            "Confirma solo la cancelación."
                        ),
                    }
                )
                continue
            if (
                enforce_fns_availability
                and action == "reply"
                and not cancel_intent
                and not photo_intent
                and (claims_availability or guest_wants_dates)
            ):
                today = datetime.now(SANTIAGO).date().isoformat()
                if last_fns_availability is None and not availability_nudge_sent:
                    availability_nudge_sent = True
                    messages.append(
                        {
                            "role": "assistant",
                            "content": content,
                        }
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "STOP: disponibilidad SOLO con la tool MCP "
                                "search_room_availability (endpoint FNS Motor). "
                                f"Hoy en Santiago: {today}. "
                                "Fechas YYYY-MM-DD en año actual o futuro; "
                                "NUNCA un año pasado. "
                                "Llama search_room_availability ahora con las fechas "
                                "del huésped y responde SOLO con availability_summary. "
                                "Prohibido inventar cupo o decir no hay sin ese resultado."
                            ),
                        }
                    )
                    continue
                if last_fns_availability is not None:
                    start = last_fns_availability.get("start_date") or ""
                    end = last_fns_availability.get("end_date") or ""
                    if last_fns_availability.get("available"):
                        if (
                            re.search(
                                r"no\s+hay\s+(?:cupo|disponib)|sin\s+cupo|sold\s+out",
                                reply_message or "",
                                re.IGNORECASE,
                            )
                            and last_fns_availability.get("shared_available")
                        ):
                            reply_message = (
                                f"Sí hay cupo en compartida {start} al {end}. "
                                "Tenemos compartidas solo para hombres y solo para "
                                "mujeres; ¿cuál requieres?"
                            )
                            reason = reason or "fns_shared_available_enforced"
                        elif (
                            re.search(
                                r"no\s+hay\s+(?:cupo|disponib)|sin\s+cupo|sold\s+out",
                                reply_message or "",
                                re.IGNORECASE,
                            )
                            and last_fns_availability.get("available")
                        ):
                            summary = str(
                                last_fns_availability.get("summary") or ""
                            ).strip()
                            reply_message = (
                                summary[:220]
                                if summary
                                else f"Sí hay cupo para {start} al {end}."
                            )
                            reason = reason or "fns_available_enforced"
                    elif (
                        _POSITIVE_AVAIL_RE.search(reply_message or "")
                        or _AVAILABILITY_CLAIM_RE.search(reply_message or "")
                        or not (reply_message or "").strip()
                    ):
                        # Avoid looping on the same room type (e.g. "matrimonial")
                        # when FNS already said those dates are sold out.
                        if start and end:
                            reply_message = (
                                f"No hay cupo del {format_guest_date(start)} "
                                f"al {format_guest_date(end)}. "
                                "¿Probamos otras fechas?"
                            )
                        else:
                            reply_message = (
                                "No hay cupo para esas fechas. ¿Probamos otras fechas?"
                            )
                        reason = reason or "fns_no_availability_enforced"
            reply_message = format_guest_dates_in_text(reply_message)
            map_image_url = ""
            maps_url = ""
            image_urls: list[str] = list(room_photo_urls or [])
            guest_blob = _guest_blob_from_messages(messages)
            distance_only = _looks_like_distance_question(guest_blob) or str(
                route_reply.get("style") if route_reply else ""
            ) == "eta"
            if action == "reply" and route_reply:
                language = _route_language(messages)
                if distance_only:
                    # Force car ETA only — never attach a map for “how far / how long”.
                    if str(route_reply.get("style") or "") != "eta":
                        try:
                            from app.services.hostel_directions import driving_eta_from_hostel

                            eta = driving_eta_from_hostel(
                                str(route_reply.get("destination") or "")
                            )
                            if isinstance(eta, dict) and eta.get("ok"):
                                route_reply = eta
                        except Exception:
                            pass
                    reply_message = _short_driving_eta_message(route_reply, language)
                    map_image_url = ""
                    maps_url = ""
                    reason = reason or "driving_eta"
                else:
                    prepared = _prepared_route_reply(
                        route_reply,
                        messages,
                        is_follow_up=is_follow_up,
                        model_message=reply_message,
                    )
                    if prepared:
                        reply_message = prepared
                    map_image_url = str(route_reply.get("map_image_url") or "").strip()
                    maps_url = str(route_reply.get("maps_url") or "").strip()
            reply_message = apply_time_greeting(reply_message, is_follow_up=is_follow_up)
            # Never leave a raw Google Maps /maps/dir URL in the guest text (IG puts preview on top).
            reply_message = re.sub(
                r"https?://(?:www\.)?(?:google\.com/maps|maps\.googleapis\.com|maps\.google\.com|goo\.gl/maps|maps\.app\.goo\.gl)\S*",
                "",
                reply_message or "",
            )
            prior_assistant = [
                {"role": "assistant", "content": str(turn.get("content") or "")}
                for turn in messages
                if turn.get("role") == "assistant"
            ]
            already_wa = thread_already_shared_whatsapp(prior_assistant)
            reply_message = strip_unsolicited_goodbye(reply_message, guest_text=guest_blob)
            reply_message = sanitize_outbound_message(reply_message)
            if str(get_reply_channel() or "").strip().lower() in {"whatsapp", "wa"}:
                reply_message = sanitize_whatsapp_channel_message(reply_message)
            reply_message = strip_repeated_whatsapp_number(
                reply_message, already_shared=already_wa
            )
            reply_message = enforce_single_short_reply(reply_message)
            if action == "reply" and not reply_message:
                action = "escalate"
                reason = reason or "empty_reply"
            # Room photos take priority over map for this turn.
            if image_urls:
                map_image_url = ""
                maps_url = ""
                reason = reason or "room_photos"
                # Avoid WhatsApp dump when we are sending photos.
                reply_message = re.sub(
                    r"https?://(?:api\.)?blackcathostal\.com/api/w/\S*",
                    "",
                    reply_message or "",
                    flags=re.I,
                ).strip()
                if not reply_message:
                    reply_message = "Te mando las fotos."
            latest_guest = ""
            for turn in reversed(messages):
                if turn.get("role") == "user":
                    latest_guest = _guest_raw_text(str(turn.get("content") or ""))
                    if latest_guest.strip():
                        break
            if (
                reply_message
                and not _looks_like_reservation(latest_guest)
                and (
                    bool(_PHOTO_REQUEST_RE.search(latest_guest or ""))
                    or _looks_like_shared_dorm_info(latest_guest)
                )
            ):
                reply_message = _strip_shared_choice_question(reply_message)
            guest_blob = _guest_blob_from_messages(messages)
            reply_message = _strip_invented_party_size(
                reply_message,
                guest_text=guest_blob or latest_guest,
            )
            reply_message = _align_opening_greeting(
                reply_message,
                language=_conversation_language(
                    [
                        _guest_raw_text(str(turn.get("content") or ""))
                        for turn in messages
                        if turn.get("role") == "user"
                    ],
                    default="es",
                ),
            )
            return {
                "action": action,
                "message": reply_message,
                "reason": reason,
                "model": model,
                "map_image_url": map_image_url,
                "maps_url": maps_url,
                "image_urls": image_urls,
            }

    raise DeepSeekError("DeepSeek agotó el límite de tool calls sin respuesta final")


def _assistant_turn(text: str) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": json.dumps(
            {"action": "reply", "message": text, "reason": "turno_previo"},
            ensure_ascii=False,
        ),
    }


async def generate_instagram_reply(
    *,
    db: Session,
    inbound_text: str,
    item_type: str,
    author_username: str | None = None,
    person_history: dict[str, Any] | None = None,
    thread_history: list[dict[str, str]] | None = None,
    skip_duplicate_greeting: bool = False,
    public_ugc: bool = False,
    channel: str = "instagram",
) -> dict[str, Any]:
    """Return {action, message, reason, model} using DeepSeek + knowledge tools."""
    set_reply_context(username=author_username, channel=channel)
    can_book = booking_allowed(channel=channel, username=author_username)
    prior = [
        turn
        for turn in (thread_history or [])
        if (turn.get("content") or "").strip() and turn.get("role") in {"user", "assistant"}
    ]
    is_follow_up = bool(prior)
    is_public = public_ugc or str(item_type or "") in {"comment", "mention"}
    if looks_like_direct_phone_ask(inbound_text):
        return _phone_number_only_reply(db)
    # Public comments: no prices and no WhatsApp link. Invite a private message.
    if is_public and looks_like_hotel_inquiry(inbound_text):
        return _public_dm_invite_reply(inbound_text)
    if str(channel or "").strip().lower() in {"whatsapp", "wa"} and not is_public:
        # Only the latest guest message: older turns already escalated once and
        # must not re-trigger the quote handoff on a plain "Hola".
        if _looks_like_volume_quote_or_event(inbound_text or ""):
            return _volume_quote_event_reply(
                inbound_text=inbound_text,
                is_follow_up=is_follow_up,
                prior=prior,
            )
    # On foreign/collab reels, prices/booking are redirected to DM by the caller.
    # Always quote our FAQ CLP rates — never Motor/USD — even for booking pilot users.
    if _looks_like_price_question(inbound_text) and not is_public:
        return _price_summary_reply(
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
    if _looks_like_shared_dorm_info(inbound_text) and not is_public:
        return _shared_dorm_info_reply(db, inbound_text=inbound_text)
    if _looks_like_greeting_only(inbound_text):
        return _human_greeting_reply(
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
            skip_duplicate_greeting=skip_duplicate_greeting,
        )
    if _looks_like_goodbye_only(inbound_text):
        return _goodbye_reply(inbound_text=inbound_text, prior=prior)
    if _looks_like_drop_request(inbound_text):
        prior_blob = " ".join(str(turn.get("content") or "") for turn in prior).lower()
        booking_thread = bool(
            re.search(r"reserv|booking|disponib|confirmad|cancel", prior_blob)
        )
        # Allowlisted booking chats still need check/cancel tools on drop phrases.
        if not (can_book and looks_like_cancel_intent(inbound_text) and booking_thread):
            return _drop_request_reply(inbound_text=inbound_text, prior=prior)
    if is_follow_up and _looks_like_short_ack(inbound_text):
        # Avoid a second bubble like “Exacto, ese es el valor” after already answering.
        return _skip_reply("short_ack")
    if _looks_like_volunteer(inbound_text) and not is_public:
        return _volunteer_reply(inbound_text=inbound_text, prior=prior)
    if (
        _looks_like_children_policy(inbound_text)
        and not is_public
        and not _looks_like_reservation(inbound_text)
    ):
        return _children_policy_reply(
            db,
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
    if _looks_like_doc_id_question(inbound_text) and not is_public:
        return _unknown_whatsapp_reply(
            db,
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
            reason="doc_id_whatsapp",
        )
    # Pilot: allowlisted guests go through FNS Motor tools instead of WhatsApp-only.
    if _looks_like_reservation(inbound_text) and not is_public and not can_book:
        return _reservation_whatsapp_reply(
            db,
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
    distance_hint = (
        "\n\nEste mensaje pregunta tiempo/distancia: usa get_directions_from_hostel "
        "con eta_only=true y responde solo minutos en auto, sin mapa."
        if _looks_like_distance_question(inbound_text) and not is_public
        else ""
    )
    ugc_hint = (
        "\n\nEsto es un comentario o mención PÚBLICA. Responde corto. "
        "NUNCA publiques teléfono, WhatsApp, wa.me, precios ni datos de reserva. "
        "Si piden información, di solo que escriban por privado para atenderlos."
        if is_public
        else ""
    )
    booking_hint = (
        "\n\nEste huésped SÍ puede reservar (FNS admin / extranet). "
        "Si pide reserva/disponibilidad: pide los datos del formulario: "
        "fechas, tipo de habitación/personas, nombre, apellido, "
        "email, teléfono y RUT o número de pasaporte. "
        "Pasaporte: pide número de pasaporte + nombre completo. "
        "RUT: basta el número. "
        "No llames create_room_booking hasta tener al menos "
        "nombre, apellido, documento y fechas; pide email y teléfono "
        "si faltan (mejor con ambos). "
        "REGLA CLAVE: en cuanto el huésped dé identidad, "
        "ANTES de create_room_booking llama SIEMPRE check_guest_bookings "
        "(con esos datos). No crees sin haber buscado si ya tiene reserva sin usar. "
        "Si has_active_booking=true: dile fechas/nombre y pregunta "
        "«¿otra, eliminar esa, o cambiarla?» — no crees en silencio. "
        "Si NO recuerda el documento: nombre y apellido → check_guest_bookings → "
        "muéstrale booking_summaries "
        "(«encontré reserva a nombre de X del día Y al Z, ¿es esa?») → "
        "solo si dice sí, cancel/change con guest_confirmed=true. "
        "Orden tipico: datos del formulario → check_guest_bookings → "
        "search_room_availability → create_room_booking. "
        "Si pide cancelar/anular/borrar la reserva («cancélala», «ya no la necesito»): "
        "OBLIGATORIO check_guest_bookings + cancel_room_booking. "
        "NUNCA respondas con cupo, precios ni tipos de habitación en ese turno. "
        "Eliminar → cancel_room_booking. "
        "Cambiar → change_room_booking (OBLIGATORIO: cancela vieja + crea nueva). "
        "REGLA ANTI-INVENCIÓN (crítica): "
        "NUNCA inventes disponibilidad ni digas «sí hay después/otras fechas» "
        "sin search_room_availability para ESAS fechas. "
        "Si availability_summary dice NO HAY CUPO / available=false / rooms=[]: "
        "di que no hay cupo. No lo contradigas en el mismo hilo. "
        "Si el huésped propone otras fechas, llama search_room_availability otra vez "
        "antes de afirmar cupo. "
        "Solo di 'hay cupo' si el ÚLTIMO search_room_availability devolvió rooms "
        "con inventory>0 o shared_available=true / HAY CUPO. "
        "Si shared_available=true: di que SÍ hay compartida y ANTES de reservar di exactamente: "
        "«Tenemos compartidas solo para hombres y solo para mujeres; ¿cuál requieres?». "
        "NO preguntes orientación sexual ni fuerces «¿eres hombre o mujer?». "
        "Cuando elija, create/change con shared_dorm_preference=men|women y código 22851/22853. "
        "Si quiere CAMBIAR o EXTENDER: primero search_room_availability de las fechas "
        "nuevas; solo si hay cupo, change_room_booking. "
        "Extender: recalcula noches x guest_price_per_night_clp del CRUD SOLO si FNS confirma cupo. "
        "NUNCA para 'cambiar' uses create_room_booking con confirm_extra_booking; "
        "eso deja la vieja viva. Si usas create para cambiar: replace_existing=true. "
        "Otra adicional (mantener la vieja) → confirm_extra_booking=true solo si insiste. "
        "Al cotizar da SOLO CLP de search_rooms / guest_price_*_clp del último availability "
        "(CRUD). No inventes montos. "
        "No digas USD. "
        "Para create/change GUARDA en CLP: currency=CLP, "
        "amount_after_tax=booking_amount_after_tax, "
        "day_rates_json=booking_day_rates_json, guest_document=RUT/pasaporte. "
        "Confirma habitación y total CLP antes de crear. No inventes códigos."
        if can_book and not public_ugc
        else ""
    )
    whatsapp_channel_hint = (
        "\n\nCanal actual: WhatsApp. Ya estás hablando con el huésped aquí. "
        "NUNCA digas «te paso a WhatsApp», «escribe por WhatsApp» ni mandes wa.me. "
        "Al reservar: primero pide los datos del formulario "
        "(nombre, apellido, email, teléfono, RUT/pasaporte, fechas, habitación). "
        "Cuando vayas a create_room_booking el sistema envía solo "
        "«Estoy creando tu reserva…»; tú no repitas ese aviso. "
        "Si falla create_room_booking: discúlpate, resume lo que quería "
        "reservar y pide un dato faltante o confirma que recepción lo toma a mano. "
        "Notas de voz: si un «[Audio] …» dicta nombre, RUT/pasaporte, correo o "
        "teléfono, NO uses esos datos para reservar ni los repitas como "
        "confirmados (la transcripción los confunde); pide enviarlos por texto. "
        "Los datos escritos por el huésped en texto mandan sobre cualquier "
        "transcripción de audio anterior. "
        "Preguntas de info (compartidas, estacionamiento, costo extra, piscina): "
        "usa get_hostel_info / search_common_answers / search_rooms y responde "
        "ESA pregunta. No pidas fechas salvo que esté reservando."
        if str(channel or "").strip().lower() in {"whatsapp", "wa"} and not is_public
        else ""
    )
    base, model, headers = _require_deepseek()
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": system_prompt_for_reply(
                distance_hint + ugc_hint + booking_hint + whatsapp_channel_hint,
                is_follow_up=is_follow_up,
            ),
        },
    ]
    for turn in prior[-12:]:
        text = (turn.get("content") or "").strip()
        if turn.get("role") == "user":
            messages.append(
                {
                    "role": "user",
                    "content": _guest_turn(
                        item_type,
                        text,
                        author_username=author_username,
                        person_history=person_history,
                    ),
                }
            )
        else:
            messages.append(_assistant_turn(text))
    messages.append(
        {
            "role": "user",
            "content": _guest_turn(
                item_type,
                inbound_text,
                author_username=author_username,
                person_history=person_history,
            ),
        }
    )
    if is_follow_up:
        messages[-1]["content"] += (
            "\n\nEsto es una continuación del hilo. No saludes otra vez y no repitas "
            "la información que ya diste arriba; responde solo a este mensaje nuevo."
        )
    try:
        result = await asyncio.wait_for(
            _run_reply_loop(
                db=db,
                messages=messages,
                base=base,
                model=model,
                headers=headers,
                is_follow_up=is_follow_up,
                enforce_fns_availability=bool(can_book and not is_public),
            ),
            timeout=REPLY_LOOP_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        # WhatsApp: never raise on timeout — return a recoverable guest message.
        if str(channel or "").strip().lower() in {"whatsapp", "wa"}:
            return {
                "action": "escalate",
                "message": (
                    "En este momento no pude consultar el sistema de reservas. "
                    "¡Con gusto! Te comparto con una persona del equipo para que te ayude por aquí. 😊"
                ),
                "reason": "reply_loop_timeout_whatsapp",
            }
        raise DeepSeekError(
            "DeepSeek tardó demasiado y se canceló para no dejar el inbox pegado"
        ) from exc
    if is_public and _public_reply_leaks_contact(str(result.get("message") or "")):
        return _public_dm_invite_reply(inbound_text)
    return result


async def generate_test_chat(
    *,
    db: Session,
    channel: str,
    history: list[dict[str, str]],
) -> dict[str, Any]:
    """Same reply pipeline as Instagram/Facebook, with prior turns for testing."""
    # Both Instagram DMs and Facebook Messenger are private messages.
    item_type = "message" if channel in {"instagram", "facebook"} else "comment"
    channel_label = "Facebook Messenger" if channel == "facebook" else "Instagram"
    turns = [turn for turn in history if (turn.get("content") or "").strip()]
    if not turns or turns[-1].get("role") != "user":
        raise DeepSeekError("El último mensaje debe ser del huésped")
    prior = turns[:-1]
    is_follow_up = bool(prior)
    inbound_text = turns[-1]["content"]
    if _looks_like_price_question(inbound_text):
        result = _price_summary_reply(
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
        result["channel"] = channel
        return result
    if _looks_like_greeting_only(inbound_text):
        result = _human_greeting_reply(
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
        result["channel"] = channel
        return result
    if _looks_like_goodbye_only(inbound_text):
        result = _goodbye_reply(inbound_text=inbound_text, prior=prior)
        result["channel"] = channel
        return result
    if is_follow_up and _looks_like_short_ack(inbound_text):
        result = _skip_reply("short_ack")
        result["channel"] = channel
        return result
    if _looks_like_volunteer(inbound_text):
        result = _volunteer_reply(inbound_text=inbound_text, prior=prior)
        result["channel"] = channel
        return result
    if _looks_like_doc_id_question(inbound_text):
        result = _unknown_whatsapp_reply(
            db,
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
            reason="doc_id_whatsapp",
        )
        result["channel"] = channel
        return result
    if _looks_like_reservation(inbound_text):
        result = _reservation_whatsapp_reply(
            db,
            inbound_text=inbound_text,
            is_follow_up=is_follow_up,
            prior=prior,
        )
        result["channel"] = channel
        return result
    extra = f"\n\nCanal de esta conversación de prueba: {channel_label}."
    if _looks_like_distance_question(inbound_text):
        extra += (
            "\nEste mensaje pregunta tiempo/distancia: get_directions_from_hostel "
            "eta_only=true; solo minutos en auto, sin mapa."
        )
    base, model, headers = _require_deepseek()
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": system_prompt_for_reply(extra, is_follow_up=is_follow_up),
        }
    ]

    for turn in prior:
        role = turn.get("role")
        text = (turn.get("content") or "").strip()
        if role == "user":
            messages.append({"role": "user", "content": _guest_turn(item_type, text)})
        elif role == "assistant":
            messages.append(_assistant_turn(text))
    messages.append({"role": "user", "content": _guest_turn(item_type, inbound_text)})
    if is_follow_up:
        messages[-1]["content"] += (
            "\n\nEsto es una continuación del hilo. No saludes otra vez y no repitas "
            "la información que ya diste arriba; responde solo a este mensaje nuevo."
        )
    try:
        result = await asyncio.wait_for(
            _run_reply_loop(
                db=db,
                messages=messages,
                base=base,
                model=model,
                headers=headers,
                is_follow_up=is_follow_up,
            ),
            timeout=REPLY_LOOP_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        raise DeepSeekError(
            "DeepSeek tardó demasiado y se canceló para no dejar el chat pegado"
        ) from exc
    result["channel"] = channel
    return result
