"""Seed linen inventory catalog and historical counts from JSON files."""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import BASE_DIR
from app.models.linen_inventory import LinenInventoryCounts, LinenItems

logger = logging.getLogger(__name__)

ITEMS_PATH = BASE_DIR / "app" / "data" / "linen_inventory_items.json"
COUNTS_PATH = BASE_DIR / "app" / "data" / "linen_inventory_seed_counts.json"


def _load_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("linen inventory catalog unreadable: %s (%s)", path.name, exc)
        return None


def ensure_linen_inventory_catalog(db: Session) -> None:
    rows = _load_json(ITEMS_PATH)
    if not isinstance(rows, list):
        return
    for item in rows:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or "").strip()
        if not code or not name:
            continue
        row = db.query(LinenItems).filter(LinenItems.code == code).first()
        if row is not None:
            continue
        try:
            sort_order = int(item.get("sort_order") or 0)
        except (TypeError, ValueError):
            sort_order = 0
        db.add(
            LinenItems(
                code=code,
                name=name[:160],
                category=str(item.get("category") or "").strip()[:80],
                sort_order=sort_order,
                is_active=bool(item.get("is_active", True)),
            )
        )
    db.flush()

    if db.query(LinenInventoryCounts).count() > 0:
        return

    payload = _load_json(COUNTS_PATH)
    counts = payload.get("counts") if isinstance(payload, dict) else None
    if not isinstance(counts, list):
        return
    items_by_code = {row.code: row for row in db.query(LinenItems).all()}
    for block in counts:
        if not isinstance(block, dict):
            continue
        try:
            counted_on = date.fromisoformat(str(block.get("counted_on") or ""))
        except ValueError:
            continue
        quantities = block.get("quantities")
        if not isinstance(quantities, dict):
            continue
        for code, raw_qty in quantities.items():
            item = items_by_code.get(str(code))
            if item is None:
                continue
            try:
                quantity = max(0, int(raw_qty))
            except (TypeError, ValueError):
                continue
            db.add(
                LinenInventoryCounts(
                    counted_on=counted_on,
                    linen_item_id=int(item.id),
                    quantity=quantity,
                )
            )
    db.flush()
