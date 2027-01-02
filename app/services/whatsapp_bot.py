"""WhatsApp Cloud inbound bot: webhook → DeepSeek → text reply (24h window)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.core.config import settings
from app.core.database import SessionLocal
from app.services.deepseek_whatsapp import (
    deepseek_configured,
    generate_instagram_reply as generate_whatsapp_reply,
)
from app.services.google_review_invites import normalize_guest_phone, whatsapp_cloud_ready

logger = logging.getLogger(__name__)

THREAD_FILE = settings.uploads_dir / "cache" / "whatsapp_bot_threads.json"
SEEN_FILE = settings.uploads_dir / "cache" / "whatsapp_bot_seen.json"
HANDOFF_FILE = settings.uploads_dir / "cache" / "whatsapp_handoff_alerts.json"
DISABLED_FILE = settings.uploads_dir / "cache" / "whatsapp_bot_disabled.json"
MAX_THREAD_TURNS = 24
MAX_STORED_THREAD_TURNS = 400
THREAD_HISTORY_DAYS = 10
DEBOUNCE_SECONDS = 2.5

_debounce_tasks: dict[str, asyncio.Task[Any]] = {}
_debounce_deadline: dict[str, float] = {}
_debounce_lock = asyncio.Lock()
_peer_locks: dict[str, asyncio.Lock] = {}
_audio_tasks: set[asyncio.Task[Any]] = set()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_wa_phone(raw: str) -> str:
    return normalize_guest_phone(raw)


def auto_reply_enabled() -> bool:
    from app.services.virtual_assistant import is_channel_enabled

    return is_channel_enabled("whatsapp")


def bot_allowlist() -> set[str]:
    raw = str(getattr(settings, "whatsapp_bot_allowlist", "") or "")
    phones: set[str] = set()
    for part in raw.split(","):
        phone = normalize_wa_phone(part)
        if phone:
            phones.add(phone)
    return phones


def phone_allowed(phone: str) -> bool:
    allowed = bot_allowlist()
    if not allowed:
        return False
    return normalize_wa_phone(phone) in allowed


def _load_disabled_phones() -> dict[str, Any]:
    data = _read_json(DISABLED_FILE, {})
    return data if isinstance(data, dict) else {}


def bot_disabled_for_phone(phone: str) -> bool:
    """True when staff turned the assistant off permanently for this guest."""
    key = normalize_wa_phone(phone)
    if not key:
        return False
    row = _load_disabled_phones().get(key)
    return isinstance(row, dict) and bool(row.get("disabled"))


def set_bot_enabled(phone: str, enabled: bool) -> dict[str, Any]:
    """Turn the assistant on or off for one guest until staff changes it again."""
    key = normalize_wa_phone(phone)
    if not key:
        raise ValueError("Número de WhatsApp inválido.")
    store = _load_disabled_phones()
    if enabled:
        store.pop(key, None)
    else:
        store[key] = {"disabled": True, "disabled_at": _now_iso()}
    _write_json(DISABLED_FILE, store)
    return {"phone": key, "enabled": bool(enabled), "bot_disabled": not bool(enabled)}


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if data is not None else default
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


_COMPLAINT_PATTERNS = (
    r"no me gust\w* (el|la) (servicio|atenci[oó]n|trato|experiencia|estad[ií]a|quedada)",
    r"\breclam\w*|\bquej\w*|\bdenunci\w*",
    r"mala (atenci[oó]n|experiencia|calidad)|mal servicio|me trataron (mal|p[eé]simo|horrible)",
    r"me atendieron (mal|p[eé]simo|horrible)|p[eé]simo servicio",
    r"(horrible|terrible|p[eé]simo) (servicio|trato|experiencia)",
    r"\bp[eé]simo\b|\bpesimo\b",
    r"no (recomiendo|volver[eé]|regresar[eé])",
    r"quiero (mi plata|mi dinero|mi reembolso|un reembolso|la devoluci[oó]n|mi devoluci[oó]n)",
    r"\breembolso\b",
    r"hablar con (el|la|un|una) (encargado|gerente|administrador|responsable|persona|humano)",
)


def _looks_like_complaint(text: str) -> bool:
    """True when the guest is complaining and a human must take over."""
    lowered = str(text or "").lower()
    if not lowered.strip():
        return False
    return any(re.search(pattern, lowered) for pattern in _COMPLAINT_PATTERNS)


_SUGGESTION_PATTERNS = (
    r"sugerencia|sugerir|sugerencias",
    r"canal (m[aá]s )?formal|(otra|una) (v[ií]a|forma|manera) (m[aá]s )?formal",
    r"(dejar|hacer|colocar|poner) (un|una) (comentario|observaci[oó]n)",
)


def _looks_like_suggestion_request(text: str) -> bool:
    """True when the guest wants to leave a suggestion or use a formal channel."""
    lowered = str(text or "").lower()
    if not lowered.strip():
        return False
    return any(re.search(pattern, lowered) for pattern in _SUGGESTION_PATTERNS)


_SPOKEN_NUMBER_WORDS = frozenset(
    {
        "cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete",
        "ocho", "nueve", "diez", "once", "doce", "trece", "catorce", "quince",
        "veinte", "veintiuno", "veintidos", "veintitres", "veinticuatro",
        "veinticinco", "veintisiete", "treinta", "cuarenta", "cincuenta",
        "sesenta", "setenta", "ochenta", "noventa", "cien", "ciento", "mil",
    }
)

_AUDIO_PERSONAL_DATA_PATTERNS = (
    r"\b(rut|pasaporte|correo|e-?mail|arroba)\b",
    r"@",
    r"\b(hotmail|gmail|outlook|yahoo)\b",
    r"\b(tel[eé]fono|celular|m[oó]vil)\b",
    r"gui[oó]n\s+bajo",
    r"\d{7,}",
)


def _looks_like_audio_personal_data_dictation(text: str) -> bool:
    """True when a transcribed voice note dictates identity/contact data.

    The local Vosk transcription routinely garbles dictated RUTs, emails and
    phone numbers (invented names, truncated documents), so such data must
    never be used to create a booking; the guest is asked to send it as text.
    Short spoken dates ("cuatro de enero") stay below the threshold.
    """
    lowered = str(text or "").lower()
    if not lowered.strip():
        return False
    if any(re.search(pattern, lowered) for pattern in _AUDIO_PERSONAL_DATA_PATTERNS):
        return True
    tokens = re.findall(r"[a-záéíóúñ]+", lowered)
    spoken_numbers = sum(1 for token in tokens if token in _SPOKEN_NUMBER_WORDS)
    return spoken_numbers >= 4


def _load_threads() -> dict[str, Any]:
    data = _read_json(THREAD_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_threads(data: dict[str, Any]) -> None:
    _write_json(THREAD_FILE, data)


def _load_seen() -> set[str]:
    data = _read_json(SEEN_FILE, [])
    if isinstance(data, list):
        return {str(x) for x in data if str(x).strip()}
    if isinstance(data, dict):
        return {str(x) for x in (data.get("ids") or []) if str(x).strip()}
    return set()


def _log_whatsapp_error(phone: str, inbound: str, exc: Exception) -> None:
    db = SessionLocal()
    try:
        from app.models.logs import Logs

        row = Logs(
            source="whatsapp_bot",
            level="error",
            message=f"DeepSeek WhatsApp reply crashed ({phone}): {type(exc).__name__}: {exc}",
            stack=traceback.format_exc()[:8000],
            path="/api/instagram/webhook",
            user_id=None,
            user_email="",
            meta_json=json.dumps(
                {"phone": phone, "inbound": str(inbound or "")[:300]},
                ensure_ascii=False,
            ),
        )
        db.add(row)
        db.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Could not persist WhatsApp error to logs table")
    finally:
        db.close()


def _load_handoffs() -> dict[str, dict[str, Any]]:
    data = _read_json(HANDOFF_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_handoffs(data: dict[str, dict[str, Any]]) -> None:
    _write_json(HANDOFF_FILE, data)


def record_handoff(
    *,
    phone: str,
    guest_message: str,
    bot_message: str,
    reason: str = "",
    kind: str = "handoff",
) -> dict[str, Any]:
    key = normalize_wa_phone(phone)
    alert_kind = str(kind or "handoff").strip() or "handoff"
    if not key and alert_kind == "handoff":
        return {}
    alerts = _load_handoffs()
    alert_id = uuid.uuid4().hex
    entry = {
        "id": alert_id,
        "kind": alert_kind,
        "phone": key,
        "guest_message": str(guest_message or "").strip()[:500],
        "bot_message": str(bot_message or "").strip()[:500],
        "reason": str(reason or "human_handoff").strip()[:400],
        "created_at": _now_iso(),
        "status": "pending",
    }
    # Key by unique alert id (not phone) so several errors from the same
    # guest each stay visible instead of overwriting one another.
    alerts[alert_id] = entry
    _save_handoffs(alerts)
    return entry


def list_pending_handoffs() -> list[dict[str, Any]]:
    alerts = _load_handoffs()
    pending: list[dict[str, Any]] = []
    for alert_key, row in alerts.items():
        if not isinstance(row, dict) or row.get("status") != "pending":
            continue
        item = dict(row)
        # Legacy alerts were keyed by phone and have no id yet.
        item.setdefault("id", str(alert_key))
        item.setdefault("kind", "handoff")
        pending.append(item)
    pending.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return pending


def resolve_handoff(identifier: str) -> bool:
    """Resolve one alert by its id, or legacy alerts by guest phone."""
    raw = str(identifier or "").strip()
    if not raw:
        return False
    alerts = _load_handoffs()
    target_keys: list[str] = []
    if raw in alerts:
        target_keys = [raw]
    else:
        phone = normalize_wa_phone(raw)
        if phone:
            target_keys = [
                key
                for key, row in alerts.items()
                if isinstance(row, dict) and row.get("phone") == phone
            ]
    if not target_keys:
        return False
    for key in target_keys:
        alerts[key]["status"] = "resolved"
        alerts[key]["resolved_at"] = _now_iso()
    _save_handoffs(alerts)
    return True


def list_threads(days: int = 10) -> list[dict[str, Any]]:
    """Return WhatsApp conversation threads sorted by most recent update (last N days)."""
    from datetime import timedelta

    threads = _load_threads()
    cutoff_iso = ""
    if days and days > 0:
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()
    items: list[dict[str, Any]] = []
    channel_enabled = auto_reply_enabled()
    for phone, entry in threads.items():
        if not isinstance(entry, dict):
            continue
        updated_at = str(entry.get("updated_at") or "")
        if cutoff_iso and updated_at and updated_at < cutoff_iso:
            continue
        turns = [
            {
                "role": str(t.get("role") or ""),
                "content": str(t.get("content") or ""),
                "sender": str(
                    t.get("sender")
                    or ("guest" if str(t.get("role") or "") == "user" else "bot")
                ),
                "created_at": str(t.get("created_at") or ""),
                "image_urls": [
                    str(u).strip()
                    for u in (t.get("image_urls") or [])
                    if str(u).strip()
                ],
            }
            for t in (entry.get("turns") or [])
            if isinstance(t, dict) and str(t.get("content") or "").strip()
        ]
        last_message = turns[-1]["content"] if turns else ""
        items.append(
            {
                "phone": str(phone),
                "turns": turns,
                "turn_count": len(turns),
                "last_message": last_message,
                "updated_at": updated_at,
                "bot_paused": _takeover_active(entry),
                "bot_disabled": (not channel_enabled) or bot_disabled_for_phone(str(phone)),
                "channel_enabled": channel_enabled,
                "human_takeover_at": str(entry.get("human_takeover_at") or ""),
            }
        )
    items.sort(key=lambda row: row.get("updated_at") or "", reverse=True)
    return items


def delete_thread(phone: str) -> bool:
    key = normalize_wa_phone(phone) or str(phone or "").strip()
    if not key:
        return False
    threads = _load_threads()
    if key not in threads:
        return False
    del threads[key]
    _save_threads(threads)
    return True


async def send_manual_reply(phone: str, message: str) -> dict[str, Any]:
    key = normalize_wa_phone(phone)
    body = str(message or "").strip()
    if not key:
        raise ValueError("Número de WhatsApp inválido.")
    if not body:
        raise ValueError("Escribe un mensaje para enviar.")
    result = await send_whatsapp_text(to_phone=key, body=body)
    if not result.get("ok"):
        raise RuntimeError(str(result.get("error") or "No se pudo enviar por WhatsApp"))
    turns = append_thread_turn(key, "assistant", body, sender="human")
    return {
        "ok": True,
        "phone": key,
        "message": body,
        "turns": turns,
    }


def _mark_seen(message_id: str) -> None:
    mid = str(message_id or "").strip()
    if not mid:
        return
    seen = _load_seen()
    if mid in seen:
        return
    seen.add(mid)
    # Cap growth
    ids = list(seen)
    if len(ids) > 2000:
        ids = ids[-1500:]
    _write_json(SEEN_FILE, {"ids": ids, "updated_at": _now_iso()})


def _already_seen(message_id: str) -> bool:
    mid = str(message_id or "").strip()
    return bool(mid) and mid in _load_seen()


def append_thread_turn(
    phone: str,
    role: str,
    content: str,
    sender: str = "",
    image_urls: list[str] | None = None,
) -> list[dict[str, Any]]:
    key = normalize_wa_phone(phone)
    text = str(content or "").strip()
    if not key or not text or role not in {"user", "assistant"}:
        return []
    resolved_sender = sender if sender in {"guest", "bot", "human"} else (
        "guest" if role == "user" else "bot"
    )
    store = _load_threads()
    row = dict(store.get(key)) if isinstance(store.get(key), dict) else {}
    turns = list(row.get("turns") or [])
    now = _now_iso()
    turn_entry: dict[str, Any] = {
        "role": role,
        "content": text[:2000],
        "sender": resolved_sender,
        "created_at": now,
    }
    clean_images = [
        str(u).strip()
        for u in (image_urls or [])
        if str(u).strip().startswith(("http://", "https://"))
    ][:6]
    if clean_images:
        turn_entry["image_urls"] = clean_images
    turns.append(turn_entry)
    turns = _trim_stored_turns(turns)
    row["turns"] = turns
    row["updated_at"] = now
    if resolved_sender == "human":
        row["human_takeover_at"] = now
    store[key] = row
    _save_threads(store)
    return turns


def _human_takeover_hours() -> int:
    try:
        return max(0, int(getattr(settings, "whatsapp_human_takeover_hours", 12) or 0))
    except (TypeError, ValueError):
        return 12


def _takeover_active(row: dict[str, Any]) -> bool:
    started = str(row.get("human_takeover_at") or "").strip()
    hours = _human_takeover_hours()
    if not started or hours <= 0:
        return False
    try:
        started_at = datetime.fromisoformat(started)
    except ValueError:
        return False
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)
    elapsed = (datetime.now(timezone.utc) - started_at).total_seconds()
    return elapsed < hours * 3600


def _trim_stored_turns(turns: list[Any]) -> list[Any]:
    """Keep the last 10 days of a chat so the admin can review tangled replies."""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=THREAD_HISTORY_DAYS)
    kept: list[Any] = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        stamp = str(turn.get("created_at") or "").strip()
        if stamp:
            try:
                created = datetime.fromisoformat(stamp)
            except ValueError:
                created = None
            if created is not None:
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if created < cutoff:
                    continue
        kept.append(turn)
    return kept[-MAX_STORED_THREAD_TURNS:]


def pause_bot_for_handoff(phone: str) -> None:
    """Silence CatBot after it hands the chat to a person."""
    key = normalize_wa_phone(phone)
    if not key:
        return
    store = _load_threads()
    row = dict(store.get(key)) if isinstance(store.get(key), dict) else {}
    row["human_takeover_at"] = _now_iso()
    row["updated_at"] = row.get("updated_at") or _now_iso()
    store[key] = row
    _save_threads(store)


def human_takeover_active(phone: str) -> bool:
    """True while a human from the team is handling this chat (CatBot stays silent)."""
    key = normalize_wa_phone(phone)
    row = _load_threads().get(key)
    return isinstance(row, dict) and _takeover_active(row)


def resume_bot(phone: str) -> bool:
    """Let CatBot answer this chat again before the takeover window expires."""
    key = normalize_wa_phone(phone)
    store = _load_threads()
    row = store.get(key)
    if not isinstance(row, dict) or not row.get("human_takeover_at"):
        return False
    row.pop("human_takeover_at", None)
    store[key] = row
    _save_threads(store)
    return True


def thread_history(phone: str) -> list[dict[str, str]]:
    key = normalize_wa_phone(phone)
    store = _load_threads()
    row = store.get(key) if isinstance(store.get(key), dict) else {}
    turns = row.get("turns") or []
    out: list[dict[str, str]] = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "")
        content = str(turn.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            out.append({"role": role, "content": content})
    return out[-MAX_THREAD_TURNS:]


async def send_whatsapp_text(*, to_phone: str, body: str) -> dict[str, Any]:
    ready, detail = whatsapp_cloud_ready()
    if not ready:
        raise RuntimeError(detail or "WhatsApp Cloud API no configurada")
    text = str(body or "").strip()
    if not text:
        raise RuntimeError("Mensaje vacío")
    phone = normalize_wa_phone(to_phone)
    if not phone:
        raise RuntimeError("Teléfono inválido")

    version = (settings.graph_api_version or "v21.0").strip()
    phone_id = settings.whatsapp_cloud_phone_number_id.strip()
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    payload = {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "text",
        "text": {"preview_url": False, "body": text[:4000]},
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


async def send_whatsapp_image(
    *,
    to_phone: str,
    image_url: str,
    caption: str = "",
) -> dict[str, Any]:
    ready, detail = whatsapp_cloud_ready()
    if not ready:
        raise RuntimeError(detail or "WhatsApp Cloud API no configurada")
    link = str(image_url or "").strip()
    if not link.startswith(("http://", "https://")):
        raise RuntimeError(f"URL de imagen inválida: {link}")
    phone = normalize_wa_phone(to_phone)
    if not phone:
        raise RuntimeError("Teléfono inválido")

    version = (settings.graph_api_version or "v21.0").strip()
    phone_id = settings.whatsapp_cloud_phone_number_id.strip()
    url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
    image_obj: dict[str, Any] = {"link": link}
    cap = str(caption or "").strip()
    if cap:
        image_obj["caption"] = cap[:1024]
    payload = {
        "messaging_product": "whatsapp",
        "to": phone,
        "type": "image",
        "image": image_obj,
    }
    headers = {
        "Authorization": f"Bearer {settings.whatsapp_cloud_access_token.strip()}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(url, json=payload, headers=headers)
    if response.status_code >= 400:
        raise RuntimeError(f"WhatsApp image HTTP {response.status_code}: {response.text[:400]}")
    data = response.json()
    messages = data.get("messages") or []
    message_id = ""
    if messages and isinstance(messages[0], dict):
        message_id = str(messages[0].get("id") or "")
    return {"ok": True, "whatsapp_message_id": message_id, "raw": data}


def _is_audio_message(message: dict[str, Any]) -> bool:
    return str(message.get("type") or "").strip().lower() == "audio"


def _message_media_id(message: dict[str, Any]) -> str:
    msg_type = str(message.get("type") or "").strip().lower()
    media = message.get(msg_type) or {}
    return str(media.get("id") or "").strip() if isinstance(media, dict) else ""


def _message_mime_type(message: dict[str, Any]) -> str:
    msg_type = str(message.get("type") or "").strip().lower()
    media = message.get(msg_type) or {}
    return str(media.get("mime_type") or "").strip() if isinstance(media, dict) else ""


def _extract_inbound_text(message: dict[str, Any]) -> str:
    msg_type = str(message.get("type") or "").strip().lower()
    if msg_type == "text":
        return str((message.get("text") or {}).get("body") or "").strip()
    if msg_type == "button":
        return str((message.get("button") or {}).get("text") or "").strip()
    if msg_type == "interactive":
        interactive = message.get("interactive") or {}
        for key in ("button_reply", "list_reply"):
            reply = interactive.get(key) or {}
            title = str(reply.get("title") or reply.get("id") or "").strip()
            if title:
                return title
    if msg_type == "image":
        caption = str((message.get("image") or {}).get("caption") or "").strip()
        return caption or "[Imagen]"
    if msg_type == "video":
        caption = str((message.get("video") or {}).get("caption") or "").strip()
        return caption or "[Video]"
    if msg_type == "document":
        return "[Documento]"
    if msg_type == "audio":
        return "[Audio]"
    if msg_type == "sticker":
        return "[Sticker]"
    if msg_type == "location":
        return "[Ubicación]"
    if msg_type == "reaction":
        emoji = str((message.get("reaction") or {}).get("emoji") or "").strip()
        return f"Reacción: {emoji}" if emoji else "[Reacción]"
    return ""


def _iter_inbound_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Normalize Meta WA webhook into {phone, text, message_id} rows."""
    rows: list[dict[str, str]] = []
    if str(payload.get("object") or "") not in {
        "whatsapp_business_account",
        "whatsapp",
    }:
        return rows

    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            field = str(change.get("field") or "")
            value = change.get("value") or {}
            if not isinstance(value, dict):
                continue
            if field == "smb_message_echoes":
                # Messages a team member sent from the WhatsApp Business app.
                for echo in value.get("message_echoes") or []:
                    if not isinstance(echo, dict):
                        continue
                    phone = normalize_wa_phone(str(echo.get("to") or ""))
                    text = _extract_inbound_text(echo)
                    mid = str(echo.get("id") or "").strip()
                    if phone and text and mid:
                        rows.append(
                            {
                                "phone": phone,
                                "text": text,
                                "message_id": mid,
                                "media_only": text.startswith("["),
                                "is_audio": _is_audio_message(echo),
                                "media_id": _message_media_id(echo),
                                "mime_type": _message_mime_type(echo),
                                "human_echo": True,
                            }
                        )
                continue
            if field != "messages":
                continue
            for message in value.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                # Skip echoes from our own number when present
                if str(message.get("from") or "") == str(
                    (value.get("metadata") or {}).get("display_phone_number") or ""
                ):
                    continue
                phone = normalize_wa_phone(str(message.get("from") or ""))
                text = _extract_inbound_text(message)
                mid = str(message.get("id") or "").strip()
                if phone and text and mid:
                    rows.append(
                        {
                            "phone": phone,
                            "text": text,
                            "message_id": mid,
                            "media_only": text.startswith("["),
                            "is_audio": _is_audio_message(message),
                            "media_id": _message_media_id(message),
                            "mime_type": _message_mime_type(message),
                        }
                    )
    return rows



def _vosk_model_dir() -> Path:
    configured = str(getattr(settings, "whatsapp_vosk_model_path", "") or "").strip()
    if configured:
        return Path(configured)
    return settings.uploads_dir / "models" / "vosk-model-small-es-0.42"


_vosk_model_instance: Any = None


def _audio_transcription_configured() -> bool:
    if not bool(getattr(settings, "whatsapp_transcribe_audio", True)):
        return False
    if not whatsapp_cloud_ready()[0]:
        return False
    try:
        import importlib.util
        import shutil

        if importlib.util.find_spec("vosk") is None:
            return False
        if not shutil.which("ffmpeg"):
            return False
    except Exception:  # noqa: BLE001
        return False
    return _vosk_model_dir().is_dir()


async def _download_whatsapp_media(media_id: str) -> tuple[bytes, str]:
    ready, detail = whatsapp_cloud_ready()
    if not ready:
        raise RuntimeError(detail or "WhatsApp Cloud API no configurada")
    token = settings.whatsapp_cloud_access_token.strip()
    version = (settings.graph_api_version or "v21.0").strip()
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(timeout=30.0) as client:
        meta_response = await client.get(
            f"https://graph.facebook.com/{version}/{media_id}",
            headers=headers,
        )
        if meta_response.status_code >= 400:
            raise RuntimeError(
                f"WhatsApp media HTTP {meta_response.status_code}: {meta_response.text[:300]}"
            )
        meta = meta_response.json()
        url = str(meta.get("url") or "").strip()
        mime_type = str(meta.get("mime_type") or "").strip()
        if not url:
            raise RuntimeError("WhatsApp media sin URL")
        content_response = await client.get(url, headers=headers)
        if content_response.status_code >= 400:
            raise RuntimeError(
                f"WhatsApp media download HTTP {content_response.status_code}"
            )
        return content_response.content, mime_type


def _transcribe_audio_bytes_local(audio_bytes: bytes) -> str:
    """Convert WhatsApp audio (ogg/opus) via ffmpeg and transcribe locally with Vosk."""
    global _vosk_model_instance
    import subprocess
    from vosk import KaldiRecognizer, Model, SetLogLevel

    SetLogLevel(-1)
    model_dir = _vosk_model_dir()
    if _vosk_model_instance is None:
        _vosk_model_instance = Model(str(model_dir))

    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-f",
            "s16le",
            "pipe:1",
        ],
        input=audio_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
        check=True,
    )
    pcm = proc.stdout
    if not pcm:
        return ""

    recognizer = KaldiRecognizer(_vosk_model_instance, 16000)
    parts: list[str] = []
    chunk_size = 4000
    for offset in range(0, len(pcm), chunk_size):
        chunk = pcm[offset : offset + chunk_size]
        if recognizer.AcceptWaveform(chunk):
            res = json.loads(recognizer.Result())
            piece = str(res.get("text") or "").strip()
            if piece:
                parts.append(piece)
    final_res = json.loads(recognizer.FinalResult())
    final_piece = str(final_res.get("text") or "").strip()
    if final_piece:
        parts.append(final_piece)
    return " ".join(parts).strip()


async def _transcribe_whatsapp_audio(media_id: str, mime_type: str = "") -> str:
    audio_bytes, _ = await _download_whatsapp_media(media_id)
    if not audio_bytes:
        return ""
    return await asyncio.to_thread(_transcribe_audio_bytes_local, audio_bytes)


def _update_latest_audio_turn(phone: str, transcript: str, role: str = "user") -> bool:
    key = normalize_wa_phone(phone)
    clean = str(transcript or "").strip()
    if not key or not clean:
        return False
    store = _load_threads()
    row = store.get(key)
    if not isinstance(row, dict):
        return False
    turns = list(row.get("turns") or [])
    for turn in reversed(turns):
        if (
            isinstance(turn, dict)
            and turn.get("role") == role
            and str(turn.get("content") or "").strip() == "[Audio]"
        ):
            turn["content"] = f"[Audio] {clean[:1800]}"
            row["turns"] = turns
            row["updated_at"] = _now_iso()
            store[key] = row
            _save_threads(store)
            return True
    return False


async def _transcribe_audio_in_background(
    *,
    phone: str,
    media_id: str,
    mime_type: str = "",
    role: str = "user",
) -> None:
    try:
        transcript = await _transcribe_whatsapp_audio(media_id, mime_type)
        if not transcript:
            return
        if not _update_latest_audio_turn(phone, transcript, role=role):
            return
        logger.info("WhatsApp audio transcribed phone=%s chars=%s", phone, len(transcript))
        if role != "user":
            return
        if human_takeover_active(phone) or bot_disabled_for_phone(phone):
            return
        if (
            auto_reply_enabled()
            and whatsapp_cloud_ready()[0]
            and deepseek_configured()
            and phone_allowed(phone)
        ):
            await schedule_auto_reply(phone)
    except Exception:  # noqa: BLE001
        logger.exception("WhatsApp audio transcription failed phone=%s", phone)


def _maybe_schedule_audio_transcription(
    *,
    row: dict[str, Any],
    phone: str,
    role: str,
) -> bool:
    media_id = str(row.get("media_id") or "").strip()
    if not row.get("is_audio") or not media_id:
        return False
    if not _audio_transcription_configured():
        return False
    task = asyncio.create_task(
        _transcribe_audio_in_background(
            phone=phone,
            media_id=media_id,
            mime_type=str(row.get("mime_type") or ""),
            role=role,
        )
    )
    _audio_tasks.add(task)
    task.add_done_callback(_audio_tasks.discard)
    return True


async def process_whatsapp_webhook(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Save every inbound WhatsApp message to history; auto-reply only for allowlisted phones.

    History is recorded even when CatBot does not talk to the guest (phone not
    allowlisted, auto-reply off, or bot not ready), so the admin panel can
    show the last 10 days of chats and staff can reply manually.
    """
    results: list[dict[str, Any]] = []
    bot_skip = ""
    if not auto_reply_enabled():
        bot_skip = "auto_reply_disabled"
    elif not whatsapp_cloud_ready()[0]:
        bot_skip = "whatsapp_not_configured"
    elif not deepseek_configured():
        bot_skip = "deepseek_not_configured"

    for row in _iter_inbound_messages(payload):
        phone = row["phone"]
        mid = row["message_id"]
        if _already_seen(mid):
            results.append({"phone": phone, "skipped": "duplicate", "message_id": mid})
            continue
        _mark_seen(mid)
        if row.get("human_echo"):
            append_thread_turn(phone, "assistant", row["text"], sender="human")
            echo_result = {"phone": phone, "saved": True, "human_echo": True, "message_id": mid}
            if _maybe_schedule_audio_transcription(row=row, phone=phone, role="assistant"):
                echo_result["transcribing"] = True
            results.append(echo_result)
            continue
        append_thread_turn(phone, "user", row["text"])
        if _maybe_schedule_audio_transcription(row=row, phone=phone, role="user"):
            results.append({"phone": phone, "saved": True, "transcribing": True, "message_id": mid})
            continue
        from app.services.meta_human_handoff import looks_like_meta_human_handoff

        if looks_like_meta_human_handoff(row.get("text") or ""):
            # Guest already talked to the Instagram/Facebook assistant.
            # Do not greet again: a person takes this WhatsApp chat.
            record_handoff(
                phone=phone,
                guest_message=str(row.get("text") or ""),
                bot_message="",
                reason="meta_human_handoff",
            )
            pause_bot_for_handoff(phone)
            results.append(
                {
                    "phone": phone,
                    "saved": True,
                    "skipped": "meta_human_handoff",
                    "message_id": mid,
                }
            )
            continue
        if bot_disabled_for_phone(phone):
            results.append({"phone": phone, "saved": True, "skipped": "bot_disabled", "message_id": mid})
            continue
        if human_takeover_active(phone):
            results.append({"phone": phone, "saved": True, "skipped": "human_takeover", "message_id": mid})
            continue
        if row.get("media_only"):
            results.append({"phone": phone, "saved": True, "skipped": "media_only", "message_id": mid})
            continue
        if bot_skip:
            results.append({"phone": phone, "saved": True, "skipped": bot_skip, "message_id": mid})
            continue
        if not phone_allowed(phone):
            logger.info("WhatsApp bot skip non-allowlisted phone=%s (saved to history)", phone)
            results.append({"phone": phone, "saved": True, "skipped": "not_allowlisted", "message_id": mid})
            continue
        await schedule_auto_reply(phone)
        results.append({"phone": phone, "queued": True, "message_id": mid})
    return results


async def schedule_auto_reply(phone: str) -> None:
    key = normalize_wa_phone(phone)
    if not key:
        return
    async with _debounce_lock:
        deadline = time.monotonic() + DEBOUNCE_SECONDS
        _debounce_deadline[key] = deadline
        previous = _debounce_tasks.get(key)
        if previous and not previous.done():
            previous.cancel()

        async def _runner() -> None:
            try:
                while True:
                    async with _debounce_lock:
                        due = _debounce_deadline.get(key, 0)
                    wait_for = due - time.monotonic()
                    if wait_for <= 0:
                        break
                    await asyncio.sleep(wait_for)
                if not auto_reply_enabled():
                    return
                await run_auto_reply(key)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("WhatsApp auto-reply failed phone=%s", key)
                try:
                    await send_whatsapp_text(
                        to_phone=key,
                        body=(
                            "Disculpa, tuve un problema al procesar tu mensaje. "
                            "¿Me das las fechas de entrada y salida para ayudarte a reservar?"
                        ),
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("WhatsApp fallback send failed phone=%s", key)
            finally:
                async with _debounce_lock:
                    current = _debounce_tasks.get(key)
                    if current is asyncio.current_task():
                        _debounce_tasks.pop(key, None)

        _debounce_tasks[key] = asyncio.create_task(_runner())


async def run_auto_reply(phone: str) -> dict[str, Any]:
    key = normalize_wa_phone(phone)
    if not key:
        return {"ok": False, "reason": "invalid_phone"}
    if not auto_reply_enabled():
        return {"ok": False, "reason": "auto_reply_disabled"}
    if not phone_allowed(key):
        return {"ok": False, "reason": "not_allowlisted"}
    if bot_disabled_for_phone(key):
        return {"ok": False, "reason": "bot_disabled"}
    if human_takeover_active(key):
        return {"ok": False, "reason": "human_takeover"}
    lock = _peer_locks.setdefault(key, asyncio.Lock())
    async with lock:
        history = thread_history(key)
        inbound = ""
        for turn in reversed(history):
            if turn.get("role") == "user":
                inbound = turn.get("content") or ""
                break
        # Transcribed voice notes are stored as "[Audio] <text>"; the reply rules
        # (greeting, complaints, photos…) must see only the spoken text.
        raw_inbound = inbound.strip()
        from_audio = raw_inbound.startswith("[Audio]")
        inbound = re.sub(r"^\[Audio\]\s*", "", raw_inbound)
        if not inbound.strip() or inbound.strip() == "[Audio]":
            return {"ok": False, "reason": "empty_inbound"}

        db = SessionLocal()
        try:
            try:
                if from_audio and _looks_like_audio_personal_data_dictation(inbound):
                    # Dictated RUT/email/phone in a voice note is transcribed
                    # unreliably; never book from it and never echo the garbled
                    # values back as if they were confirmed data.
                    decision = {
                        "action": "reply",
                        "message": (
                            "Perfecto, seguimos con tu reserva. Para registrar "
                            "tus datos sin errores los necesito por escrito: "
                            "en el audio se pueden confundir el RUT o pasaporte, "
                            "el correo y el teléfono. ¿Me envías nombre completo, "
                            "RUT o pasaporte, correo y teléfono en un mensaje de texto?"
                        ),
                        "reason": "audio_personal_data_text_request",
                        "image_urls": [],
                        "map_image_url": "",
                    }
                else:
                    decision = await generate_whatsapp_reply(
                        db=db,
                        inbound_text=inbound,
                        item_type="message",
                        author_username=key,
                        thread_history=history[:-1] if history else [],
                        channel="whatsapp",
                    )
            except Exception as exc:  # noqa: BLE001
                logger.exception("DeepSeek WhatsApp reply crashed phone=%s", key)
                _log_whatsapp_error(key, inbound, exc)
                crash_detail = f"{type(exc).__name__}: {exc}"
                lowered = inbound.lower()
                looks_like_guest_data = bool(
                    re.search(
                        r"(@|\d{7,}|rut|pasaporte|\.com\b|\.cl\b)",
                        lowered,
                    )
                )
                looks_like_confirm = bool(
                    re.search(
                        r"\b(si|sí|ok|okay|dale|listo|confirmo|confirmad[oa]|dejal[ao]|házla|hazla)\b",
                        lowered,
                    )
                )
                wants_booking = looks_like_guest_data or looks_like_confirm or any(
                    token in lowered
                    for token in (
                        "reserv",
                        "fecha",
                        "cupo",
                        "matrimonial",
                        "habitacion",
                        "habitación",
                        "check-in",
                        "checkin",
                    )
                )
                prior = history[:-1] if history else []
                prior_blob = " ".join(
                    str(t.get("content") or "") for t in prior[-8:]
                ).lower()
                already_quoted = any(
                    token in prior_blob
                    for token in (
                        "matrimonial",
                        "compart",
                        "cupo",
                        "$",
                        "clp",
                        "dejo hecha",
                        "confirmas",
                    )
                )
                if (looks_like_guest_data or looks_like_confirm) and already_quoted:
                    message = (
                        "En este momento no pude completar la gestión en el sistema de reservas. "
                        "¡Con gusto! Te comparto con una persona del equipo para que te ayude por aquí. 😊"
                    )
                elif wants_booking:
                    message = (
                        "En este momento no pude consultar el sistema de reservas. "
                        "¡Con gusto! Te comparto con una persona del equipo para que te ayude por aquí. 😊"
                    )
                else:
                    message = (
                        "Disculpa, tuve un problema técnico. ¿Me repites tu consulta?"
                    )
                decision = {
                    "action": "escalate",
                    "message": message,
                    "reason": f"deepseek_exception_fallback | {crash_detail}",
                }
        finally:
            db.close()

        action = str(decision.get("action") or "").strip().lower()
        message = str(decision.get("message") or "").strip()
        from app.services.deepseek_whatsapp import (
            CONFUSED_REPLY_ES,
            polish_guest_message,
        )

        message = polish_guest_message(message)
        if message == CONFUSED_REPLY_ES:
            action = "reply"
        if _looks_like_complaint(inbound):
            # Complaints always reach a human: force escalation (handoff
            # alert) even if the model answered as a plain reply or skipped.
            lowered_message = message.lower()
            if (
                action == "skip"
                or not message
                or ("persona" not in lowered_message and "equipo" not in lowered_message)
            ):
                message = (
                    "Lamento mucho la experiencia que tuviste. "
                    "Te comparto con una persona de nuestro equipo, que te ayudará por aquí "
                    "para revisar lo que nos comentas."
                )
            action = "escalate"
            reason_text = str(decision.get("reason") or "").strip()
            decision["reason"] = (
                f"{reason_text} | complaint_escalation" if reason_text else "complaint_escalation"
            )
            decision["image_urls"] = []
            decision["map_image_url"] = ""
        elif _looks_like_suggestion_request(inbound):
            # Suggestions always go to the formal email channel, never "write
            # it here and I will register it".
            if "reservas@blackcathostal.com" not in message.lower():
                message = (
                    "Claro, puedes enviar tu sugerencia a "
                    "reservas@blackcathostal.com y queda registrada formalmente en el hotel."
                )
            action = "reply"
            reason_text = str(decision.get("reason") or "").strip()
            decision["reason"] = (
                f"{reason_text} | suggestion_email_redirect"
                if reason_text
                else "suggestion_email_redirect"
            )
            decision["image_urls"] = []
            decision["map_image_url"] = ""
        # skip = silence. escalate often still has guest-facing text (e.g. booking
        # motor error) — always send that on WhatsApp so the chat does not freeze.
        if action == "skip" or not message:
            # Never freeze a reservation ask with silence.
            lowered = inbound.lower()
            if any(
                token in lowered
                for token in ("reserv", "matrimonial", "habitacion", "habitación", "cupo", "fecha")
            ):
                message = (
                    "Para avanzar con la reserva necesito check-in, check-out "
                    "y cantidad de personas. ¿Me las confirmas?"
                )
                action = "reply"
            else:
                return {
                    "ok": True,
                    "action": action or "skip",
                    "reason": decision.get("reason") or "",
                    "phone": key,
                }

        send_result = await send_whatsapp_text(to_phone=key, body=message)

        images_to_send: list[str] = []
        for raw_url in decision.get("image_urls") or []:
            u = str(raw_url or "").strip()
            if u and u not in images_to_send:
                images_to_send.append(u)
        map_url = str(decision.get("map_image_url") or "").strip()
        if map_url and map_url not in images_to_send:
            images_to_send.append(map_url)

        sent_image_urls: list[str] = []
        for img_url in images_to_send[:6]:
            try:
                await send_whatsapp_image(to_phone=key, image_url=img_url)
                sent_image_urls.append(img_url)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "WhatsApp image send failed phone=%s url=%s", key, img_url
                )

        append_thread_turn(
            key,
            "assistant",
            message,
            sender="bot",
            image_urls=sent_image_urls,
        )
        if action == "escalate":
            record_handoff(
                phone=key,
                guest_message=inbound,
                bot_message=message,
                reason=str(decision.get("reason") or "human_handoff"),
            )
            # Stop answering follow-ups ("¿Dónde?", "ya te dije") after the handoff.
            pause_bot_for_handoff(key)

        images_sent = len(sent_image_urls)

        return {
            "ok": True,
            "action": action or "reply",
            "phone": key,
            "whatsapp_message_id": send_result.get("whatsapp_message_id") or "",
            "images_sent": images_sent,
            "reason": decision.get("reason") or "",
        }


def is_whatsapp_webhook(payload: dict[str, Any]) -> bool:
    obj = str(payload.get("object") or "").strip().lower()
    return obj in {"whatsapp_business_account", "whatsapp"}
