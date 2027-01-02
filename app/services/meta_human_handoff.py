"""Instagram/Facebook human handoff: guests continue on WhatsApp with a person."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from sqlalchemy.orm import Session

HANDOFF_REASON = "whatsapp_human_handoff"

_META_CHANNELS = {"instagram", "ig", "facebook", "fb", "messenger"}

_HUMAN_REQUEST_RE = re.compile(
    r"(?:"
    r"hablar con (?:una |un )?(?:persona|humano|alguien|encargad[oa]|gerente)|"
    r"quiero (?:hablar|atenci[oó]n) (?:con|de) (?:una |un )?(?:persona|humano)|"
    r"atenci[oó]n humana|"
    r"no (?:quiero|me gusta) (?:el |un )?(?:bot|asistente)|"
    r"speak (?:to|with) (?:a )?(?:person|human|someone)|"
    r"talk to (?:a )?(?:person|human|someone)"
    r")",
    re.IGNORECASE,
)
_PET_ASK_RE = re.compile(
    r"\b(?:mascotas?|perros?|gatos?|hur[oó]n(?:es)?|pets?|dogs?|cats?)\b",
    re.IGNORECASE,
)
_INVOICE_ASK_RE = re.compile(
    r"\b(?:factura|boleta|invoice|receipt)\b",
    re.IGNORECASE,
)
_HANDOFF_INBOUND_RE = re.compile(
    r"(?:"
    r"vengo de (?:instagram|facebook|messenger)|"
    r"vine de (?:instagram|facebook|messenger)|"
    r"escribo desde (?:instagram|facebook|messenger)|"
    r"from (?:instagram|facebook|messenger)|"
    r"el asistente ya me atendi[oó]|"
    r"the assistant already helped me"
    r")",
    re.IGNORECASE,
)
_HERE_HUMAN_CLAIM_RE = re.compile(
    r"(?:"
    r"te (?:va a |va atender|atender[aá]) (?:alguien|una persona)|"
    r"una persona del equipo|"
    r"persona del equipo|"
    r"someone (?:will|from the team)"
    r")",
    re.IGNORECASE,
)


def is_meta_channel(channel: str | None) -> bool:
    return str(channel or "").strip().lower() in _META_CHANNELS


def looks_like_human_request(text: str) -> bool:
    return bool(_HUMAN_REQUEST_RE.search(str(text or "")))


def looks_like_unknown_policy_ask(text: str) -> bool:
    sample = str(text or "")
    return bool(_PET_ASK_RE.search(sample) or _INVOICE_ASK_RE.search(sample))


def looks_like_meta_human_handoff(text: str) -> bool:
    return bool(_HANDOFF_INBOUND_RE.search(str(text or "")))


def looks_like_here_human_claim(text: str) -> bool:
    return bool(_HERE_HUMAN_CLAIM_RE.search(str(text or "")))


def channel_label(channel: str | None) -> str:
    raw = str(channel or "").strip().lower()
    if raw in {"facebook", "fb", "messenger"}:
        return "Facebook"
    return "Instagram"


def handoff_prefill(*, channel: str | None, username: str | None = None) -> str:
    label = channel_label(channel)
    handle = str(username or "").strip().lstrip("@")
    who = f" (@{handle})" if handle else ""
    return (
        f"Hola, vengo de {label}{who}. El asistente ya me atendió; "
        "necesito hablar con una persona."
    )


def hostel_whatsapp_source(db: Session) -> str:
    from app.services.instagram_knowledge import hostel_info_dict

    info = hostel_info_dict(db)
    return str(info.get("whatsapp_url") or "").strip()


def handoff_share_url(db: Session, *, channel: str | None, username: str | None = None) -> str:
    from app.services.short_links import whatsapp_share_url

    return whatsapp_share_url(
        hostel_whatsapp_source(db),
        prefill=handoff_prefill(channel=channel, username=username),
    )


def handoff_guest_message(
    db: Session,
    *,
    channel: str | None,
    username: str | None = None,
    language: str = "es",
) -> str:
    link = handoff_share_url(db, channel=channel, username=username)
    if language == "en":
        return (
            "A person from the team can help you on WhatsApp. "
            f"Open the chat and send the message that is already written: {link}"
        )
    if language == "pt":
        return (
            "Uma pessoa da equipe te atende no WhatsApp. "
            f"Abre o chat e envia a mensagem que já vem escrita: {link}"
        )
    return (
        "Esto lo ve una persona del equipo por WhatsApp. "
        f"Toca el enlace y envía el mensaje que ya viene escrito: {link}"
    )


def build_handoff_reply(
    db: Session,
    *,
    channel: str | None,
    username: str | None = None,
    inbound_text: str = "",
    prior: list[dict[str, Any]] | None = None,
    reason: str = HANDOFF_REASON,
) -> dict[str, Any]:
    from app.services.deepseek_instagram import (
        _conversation_language,
        apply_time_greeting,
        sanitize_outbound_message,
    )

    prior_texts = [
        str(turn.get("content") or "")
        for turn in (prior or [])
        if turn.get("role") == "user"
    ]
    lang = _conversation_language([*prior_texts, inbound_text], default="es")
    message = handoff_guest_message(
        db,
        channel=channel,
        username=username,
        language=lang,
    )
    message = apply_time_greeting(message, is_follow_up=bool(prior))
    message = sanitize_outbound_message(message)
    return {
        "action": "escalate",
        "message": message,
        "reason": (
            reason
            if "whatsapp" in str(reason or "").lower()
            else f"{HANDOFF_REASON}:{reason or 'human'}"
        ),
        "model": "rule:whatsapp_human_handoff",
        "map_image_url": "",
        "maps_url": "",
    }


def whatsapp_direct_with_prefill(digits_or_url: str, prefill: str = "") -> str:
    from app.services.short_links import whatsapp_direct_url

    target = whatsapp_direct_url(digits_or_url)
    text = str(prefill or "").strip()
    if not text:
        return target
    return f"{target}?text={quote(text[:300])}"
