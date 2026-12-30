"""Load payment methods and banks from JSON catalogs into DB tables."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import BASE_DIR
from app.models.banks import Banks
from app.models.payment_methods import PaymentMethods

logger = logging.getLogger(__name__)

PAYMENT_METHODS_PATH = BASE_DIR / "app" / "data" / "payment_methods.json"
BANKS_PATH = BASE_DIR / "app" / "data" / "banks.json"


def _load_json_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("payment catalog unreadable: %s (%s)", path.name, exc)
        return []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def ensure_payment_catalogs(db: Session) -> None:
    """Upsert active payment methods and banks from app/data catalogs."""
    for item in _load_json_rows(PAYMENT_METHODS_PATH):
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or "").strip()
        if not code or not name:
            continue
        row = db.query(PaymentMethods).filter(PaymentMethods.code == code).first()
        if row is None:
            row = PaymentMethods(code=code)
            db.add(row)
        row.name = name[:120]
        row.requires_bank = bool(item.get("requires_bank", True))
        try:
            row.sort_order = int(item.get("sort_order") or 0)
        except (TypeError, ValueError):
            row.sort_order = 0
        row.is_active = bool(item.get("active", True))

    for item in _load_json_rows(BANKS_PATH):
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or "").strip()
        if not code or not name:
            continue
        row = db.query(Banks).filter(Banks.code == code).first()
        if row is None:
            row = Banks(code=code)
            db.add(row)
        row.name = name[:160]
        try:
            row.sort_order = int(item.get("sort_order") or 0)
        except (TypeError, ValueError):
            row.sort_order = 0
        row.is_active = bool(item.get("active", True))

    db.commit()


def list_active_payment_methods(db: Session) -> list[PaymentMethods]:
    return (
        db.query(PaymentMethods)
        .filter(PaymentMethods.is_active.is_(True))
        .order_by(PaymentMethods.sort_order.asc(), PaymentMethods.name.asc())
        .all()
    )


def list_active_banks(db: Session) -> list[Banks]:
    return (
        db.query(Banks)
        .filter(Banks.is_active.is_(True))
        .order_by(Banks.sort_order.asc(), Banks.name.asc())
        .all()
    )


def get_active_payment_method(db: Session, code: str) -> PaymentMethods | None:
    key = str(code or "").strip()
    if not key:
        return None
    return (
        db.query(PaymentMethods)
        .filter(PaymentMethods.code == key, PaymentMethods.is_active.is_(True))
        .first()
    )


def get_active_bank(db: Session, code: str) -> Banks | None:
    key = str(code or "").strip()
    if not key:
        return None
    return (
        db.query(Banks)
        .filter(Banks.code == key, Banks.is_active.is_(True))
        .first()
    )
