"""On/off switches for the virtual assistant, globally and per channel."""

from __future__ import annotations

import json
from typing import Any

from app.core.config import settings

SETTINGS_FILE = settings.uploads_dir / "cache" / "virtual_assistant_settings.json"
LEGACY_META_FILE = settings.uploads_dir / "cache" / "deepseek_auto_reply.json"
CHANNELS = ("whatsapp", "instagram", "facebook")


def _read_json(path) -> dict[str, Any] | None:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _default_enabled() -> bool:
    legacy = _read_json(LEGACY_META_FILE)
    if isinstance(legacy, dict) and "enabled" in legacy:
        return bool(legacy["enabled"])
    return bool(getattr(settings, "instagram_auto_reply_enabled", True)) and bool(
        getattr(settings, "whatsapp_auto_reply_enabled", True)
    )


def _normalize(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    enabled = bool(data["enabled"]) if "enabled" in data else _default_enabled()
    payload: dict[str, Any] = {"enabled": enabled}
    for channel in CHANNELS:
        payload[channel] = bool(data[channel]) if channel in data else True
    return payload


def _load() -> dict[str, Any]:
    saved = _read_json(SETTINGS_FILE)
    if saved is not None:
        return _normalize(saved)
    return _normalize({"enabled": _default_enabled()})


def _save(payload: dict[str, Any]) -> dict[str, Any]:
    data = _normalize(payload)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # Keep the previous Meta cache in sync for older readers.
    LEGACY_META_FILE.write_text(
        json.dumps({"enabled": bool(data["enabled"])}, ensure_ascii=False),
        encoding="utf-8",
    )
    return data


def _env_allows(channel: str) -> bool:
    if channel == "whatsapp":
        return bool(getattr(settings, "whatsapp_auto_reply_enabled", True))
    return bool(getattr(settings, "instagram_auto_reply_enabled", True))


def snapshot() -> dict[str, Any]:
    data = _load()
    master = bool(data["enabled"])
    result: dict[str, Any] = {"enabled": master}
    for channel in CHANNELS:
        stored = bool(data[channel])
        result[channel] = stored
        result[f"{channel}_active"] = master and stored and _env_allows(channel)
    return result


def is_enabled() -> bool:
    return bool(_load()["enabled"])


def is_channel_enabled(channel: str) -> bool:
    key = str(channel or "").strip().lower()
    if key not in CHANNELS:
        return False
    data = _load()
    return bool(data["enabled"]) and bool(data[key]) and _env_allows(key)


def set_enabled(enabled: bool) -> bool:
    data = _load()
    value = bool(enabled)
    data["enabled"] = value
    if value and not any(bool(data[channel]) for channel in CHANNELS):
        for channel in CHANNELS:
            data[channel] = True
    _save(data)
    return value


def set_channel(channel: str, enabled: bool) -> dict[str, Any]:
    key = str(channel or "").strip().lower()
    if key not in CHANNELS:
        raise ValueError("Canal de asistente virtual inválido.")
    data = _load()
    data[key] = bool(enabled)
    if data[key]:
        data["enabled"] = True
    elif not any(bool(data[item]) for item in CHANNELS):
        data["enabled"] = False
    _save(data)
    return snapshot()


def update(payload: dict[str, Any]) -> dict[str, Any]:
    data = _load()
    changed = False
    if "enabled" in payload and payload["enabled"] is not None:
        data["enabled"] = bool(payload["enabled"])
        changed = True
        if data["enabled"] and not any(bool(data[channel]) for channel in CHANNELS):
            for channel in CHANNELS:
                data[channel] = True
    for channel in CHANNELS:
        if channel in payload and payload[channel] is not None:
            data[channel] = bool(payload[channel])
            changed = True
            if data[channel]:
                data["enabled"] = True
    if not changed:
        raise ValueError("No hay cambios para el asistente virtual.")
    if not any(bool(data[channel]) for channel in CHANNELS):
        data["enabled"] = False
    _save(data)
    return snapshot()
