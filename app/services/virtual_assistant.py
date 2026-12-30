"""Global on/off switch for the virtual assistant across messaging channels."""

from __future__ import annotations

import json
from typing import Any

from app.core.config import settings

SETTINGS_FILE = settings.uploads_dir / "cache" / "virtual_assistant_settings.json"
LEGACY_META_FILE = settings.uploads_dir / "cache" / "deepseek_auto_reply.json"


def _read_enabled(path) -> bool | None:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "enabled" in data:
            return bool(data["enabled"])
    except (OSError, json.JSONDecodeError):
        return None
    return None


def is_enabled() -> bool:
    saved = _read_enabled(SETTINGS_FILE)
    if saved is not None:
        return saved
    legacy = _read_enabled(LEGACY_META_FILE)
    if legacy is not None:
        return legacy
    return bool(getattr(settings, "instagram_auto_reply_enabled", True)) and bool(
        getattr(settings, "whatsapp_auto_reply_enabled", True)
    )


def set_enabled(enabled: bool) -> bool:
    value = bool(enabled)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"enabled": value}
    SETTINGS_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    # Keep the previous Meta cache in sync for older readers.
    LEGACY_META_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return value
