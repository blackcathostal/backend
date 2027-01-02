"""Weekly linen inventory difference report for administrators."""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.models.linen_inventory import LinenInventoryCounts, LinenItems
from app.schemas.linen_inventory import (
    LinenInventoryItemDiffOut,
    LinenInventoryReportOut,
    LinenInventoryWeekDiffOut,
)
from app.services.linen_inventory import ensure_linen_inventory_catalog


def _trend(difference: int | None) -> str:
    if difference is None:
        return "none"
    if difference > 0:
        return "up"
    if difference < 0:
        return "down"
    return "same"


def _inventory_dates(db: Session) -> list[date]:
    rows = (
        db.query(LinenInventoryCounts.counted_on)
        .distinct()
        .order_by(LinenInventoryCounts.counted_on.asc())
        .all()
    )
    return [row[0] for row in rows if row[0] is not None]


def _quantities_by_date(db: Session) -> dict[date, dict[int, int]]:
    grouped: dict[date, dict[int, int]] = {}
    rows = db.query(LinenInventoryCounts).all()
    for row in rows:
        if row.counted_on is None:
            continue
        grouped.setdefault(row.counted_on, {})[int(row.linen_item_id)] = int(row.quantity or 0)
    return grouped


def _week_summary(
    counted_on: date,
    previous_counted_on: date | None,
    current: dict[int, int],
    previous: dict[int, int] | None,
) -> LinenInventoryWeekDiffOut:
    total_quantity = sum(current.values())
    previous_total = sum(previous.values()) if previous is not None else None
    difference = None if previous_total is None else total_quantity - previous_total
    increased = decreased = unchanged = 0
    if previous is not None:
        item_ids = set(current) | set(previous)
        for item_id in item_ids:
            delta = int(current.get(item_id, 0)) - int(previous.get(item_id, 0))
            if delta > 0:
                increased += 1
            elif delta < 0:
                decreased += 1
            else:
                unchanged += 1
    return LinenInventoryWeekDiffOut(
        counted_on=counted_on,
        previous_counted_on=previous_counted_on,
        item_count=len(current),
        total_quantity=total_quantity,
        previous_total_quantity=previous_total,
        difference=difference,
        trend=_trend(difference),
        increased_count=increased,
        decreased_count=decreased,
        unchanged_count=unchanged,
    )


def build_linen_inventory_report(
    db: Session,
    counted_on: date | None = None,
) -> LinenInventoryReportOut:
    ensure_linen_inventory_catalog(db)
    db.commit()

    dates = _inventory_dates(db)
    quantities = _quantities_by_date(db)
    weeks: list[LinenInventoryWeekDiffOut] = []
    previous_date: date | None = None
    for day in dates:
        weeks.append(
            _week_summary(
                day,
                previous_date,
                quantities.get(day, {}),
                quantities.get(previous_date) if previous_date is not None else None,
            )
        )
        previous_date = day
    weeks.reverse()

    selected = counted_on if counted_on in quantities else (dates[-1] if dates else None)
    if selected is None:
        return LinenInventoryReportOut()

    selected_index = dates.index(selected)
    previous_selected = dates[selected_index - 1] if selected_index > 0 else None
    current_map = quantities.get(selected, {})
    previous_map = quantities.get(previous_selected, {}) if previous_selected is not None else None

    item_ids = set(current_map)
    if previous_map is not None:
        item_ids |= set(previous_map)
    items = (
        db.query(LinenItems)
        .filter(LinenItems.id.in_(item_ids) if item_ids else LinenItems.id == -1)
        .order_by(LinenItems.sort_order.asc(), LinenItems.id.asc())
        .all()
    )

    lines: list[LinenInventoryItemDiffOut] = []
    increased = decreased = unchanged = 0
    for item in items:
        quantity = current_map.get(int(item.id))
        previous_quantity = previous_map.get(int(item.id)) if previous_map is not None else None
        if previous_map is None:
            difference = None
        else:
            difference = int(quantity or 0) - int(previous_quantity or 0)
            if difference > 0:
                increased += 1
            elif difference < 0:
                decreased += 1
            else:
                unchanged += 1
        lines.append(
            LinenInventoryItemDiffOut(
                linen_item_id=int(item.id),
                name=str(item.name or ""),
                category=str(item.category or ""),
                previous_quantity=previous_quantity,
                quantity=quantity,
                difference=difference,
                trend=_trend(difference),
            )
        )

    total_quantity = sum(current_map.values())
    previous_total = sum(previous_map.values()) if previous_map is not None else None
    difference = None if previous_total is None else total_quantity - previous_total
    return LinenInventoryReportOut(
        counted_on=selected,
        previous_counted_on=previous_selected,
        weeks=weeks,
        lines=lines,
        total_quantity=total_quantity,
        previous_total_quantity=previous_total,
        difference=difference,
        trend=_trend(difference),
        increased_count=increased,
        decreased_count=decreased,
        unchanged_count=unchanged,
    )
