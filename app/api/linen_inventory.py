"""Weekly linen inventory counts for reception."""

from __future__ import annotations

from datetime import date

import re
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.linen_inventory import LinenInventoryCounts, LinenItems
from app.models.permissions import RolePermissions
from app.models.users import Users
from app.schemas.linen_inventory import (
    LinenInventoryCountSummary,
    LinenInventoryOut,
    LinenInventoryUpdate,
    LinenItemIn,
    LinenItemOut,
)
from app.services.linen_inventory import ensure_linen_inventory_catalog

router = APIRouter(prefix="/linen-inventory", tags=["linen-inventory"])


def _permission_codes_for_user(db: Session, user: Users) -> set[str]:
    if not user.role_id:
        return set()
    rows = (
        db.query(RolePermissions)
        .options(joinedload(RolePermissions.permission))
        .filter(RolePermissions.role_id == user.role_id)
        .all()
    )
    return {
        str(link.permission.code)
        for link in rows
        if link.permission is not None and str(link.permission.code or "").strip()
    }


def require_linen_inventory(
    user: Users = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Users:
    role_name = str(getattr(user.role, "name", "") or "")
    if "linen_inventory" not in _permission_codes_for_user(db, user) and role_name != "Administrador":
        raise HTTPException(status_code=403, detail="No autorizado")
    return user


def require_linen_items(
    user: Users = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Users:
    codes = _permission_codes_for_user(db, user)
    role_name = str(getattr(user.role, "name", "") or "")
    if (
        "maintainers" not in codes
        and "linen_inventory" not in codes
        and role_name != "Administrador"
    ):
        raise HTTPException(status_code=403, detail="No autorizado")
    return user


def _slug_code(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")
    return (slug or "linen_item")[:80]


def _unique_code(db: Session, name: str, exclude_id: int | None = None) -> str:
    base = _slug_code(name)
    candidate = base
    suffix = 2
    while True:
        query = db.query(LinenItems).filter(LinenItems.code == candidate)
        if exclude_id is not None:
            query = query.filter(LinenItems.id != exclude_id)
        if query.first() is None:
            return candidate
        candidate = f"{base[:70]}_{suffix}"
        suffix += 1


def _item_out(row: LinenItems) -> LinenItemOut:
    return LinenItemOut(
        id=int(row.id),
        code=str(row.code or ""),
        name=str(row.name or ""),
        category=str(row.category or ""),
        sort_order=int(row.sort_order or 0),
        is_active=bool(row.is_active),
    )


def _inventory_dates(db: Session) -> list[date]:
    rows = (
        db.query(LinenInventoryCounts.counted_on)
        .distinct()
        .order_by(LinenInventoryCounts.counted_on.desc())
        .all()
    )
    return [row[0] for row in rows if row[0] is not None]


def _payload(db: Session, counted_on: date) -> LinenInventoryOut:
    items = (
        db.query(LinenItems)
        .filter(LinenItems.is_active.is_(True))
        .order_by(LinenItems.sort_order.asc(), LinenItems.id.asc())
        .all()
    )
    dates = _inventory_dates(db)
    previous_counted_on = next((day for day in dates if day < counted_on), None)
    current = {
        int(row.linen_item_id): int(row.quantity or 0)
        for row in db.query(LinenInventoryCounts)
        .filter(LinenInventoryCounts.counted_on == counted_on)
        .all()
    }
    previous = {}
    if previous_counted_on is not None:
        previous = {
            int(row.linen_item_id): int(row.quantity or 0)
            for row in db.query(LinenInventoryCounts)
            .filter(LinenInventoryCounts.counted_on == previous_counted_on)
            .all()
        }
    lines = [
        {
            "linen_item_id": int(item.id),
            "code": str(item.code or ""),
            "name": str(item.name or ""),
            "category": str(item.category or ""),
            "previous_quantity": previous.get(int(item.id)),
            "quantity": current.get(int(item.id)),
        }
        for item in items
    ]
    return LinenInventoryOut(
        counted_on=counted_on,
        previous_counted_on=previous_counted_on,
        dates=dates,
        lines=lines,
    )


@router.get("", response_model=LinenInventoryOut, include_in_schema=False)
@router.get("/", response_model=LinenInventoryOut)
def get_linen_inventory(
    counted_on: date | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_inventory),
) -> LinenInventoryOut:
    ensure_linen_inventory_catalog(db)
    db.commit()
    return _payload(db, counted_on or date.today())


@router.put("", response_model=LinenInventoryOut, include_in_schema=False)
@router.put("/", response_model=LinenInventoryOut)
def update_linen_inventory(
    payload: LinenInventoryUpdate,
    db: Session = Depends(get_db),
    user: Users = Depends(require_linen_inventory),
) -> LinenInventoryOut:
    ensure_linen_inventory_catalog(db)
    items = {
        int(row.id): row
        for row in db.query(LinenItems).filter(LinenItems.is_active.is_(True)).all()
    }
    if not items:
        raise HTTPException(status_code=400, detail="No hay prendas activas en el inventario")

    existing = {
        int(row.linen_item_id): row
        for row in db.query(LinenInventoryCounts)
        .filter(LinenInventoryCounts.counted_on == payload.counted_on)
        .all()
    }
    seen: set[int] = set()
    for line in payload.lines or []:
        item_id = int(line.linen_item_id)
        if item_id not in items or item_id in seen:
            continue
        seen.add(item_id)
        quantity = max(0, int(line.quantity or 0))
        row = existing.get(item_id)
        if row is None:
            row = LinenInventoryCounts(
                counted_on=payload.counted_on,
                linen_item_id=item_id,
                quantity=quantity,
                counted_by_user_id=int(user.id),
            )
            db.add(row)
            existing[item_id] = row
        else:
            row.quantity = quantity
            row.counted_by_user_id = int(user.id)

    db.commit()
    return _payload(db, payload.counted_on)


@router.get("/items", response_model=list[LinenItemOut], include_in_schema=False)
@router.get("/items/", response_model=list[LinenItemOut])
def list_linen_items(
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_items),
) -> list[LinenItemOut]:
    ensure_linen_inventory_catalog(db)
    db.commit()
    rows = (
        db.query(LinenItems)
        .order_by(LinenItems.sort_order.asc(), LinenItems.id.asc())
        .all()
    )
    return [_item_out(row) for row in rows]


@router.get("/items/{item_id}", response_model=LinenItemOut)
def get_linen_item(
    item_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_items),
) -> LinenItemOut:
    row = db.query(LinenItems).filter(LinenItems.id == item_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Prenda no encontrada")
    return _item_out(row)


@router.post("/items", response_model=LinenItemOut, include_in_schema=False)
@router.post("/items/", response_model=LinenItemOut)
def create_linen_item(
    payload: LinenItemIn,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_items),
) -> LinenItemOut:
    name = payload.name.strip()
    category = payload.category.strip()
    if not name or not category:
        raise HTTPException(status_code=400, detail="Nombre y categoría son obligatorios")
    sort_order = payload.sort_order
    if sort_order is None:
        current_max = db.query(func.max(LinenItems.sort_order)).scalar() or 0
        sort_order = int(current_max) + 10
    row = LinenItems(
        code=_unique_code(db, name),
        name=name[:160],
        category=category[:80],
        sort_order=int(sort_order),
        is_active=bool(payload.is_active),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _item_out(row)


@router.put("/items/{item_id}", response_model=LinenItemOut)
def update_linen_item(
    item_id: int,
    payload: LinenItemIn,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_items),
) -> LinenItemOut:
    row = db.query(LinenItems).filter(LinenItems.id == item_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Prenda no encontrada")
    name = payload.name.strip()
    category = payload.category.strip()
    if not name or not category:
        raise HTTPException(status_code=400, detail="Nombre y categoría son obligatorios")
    row.name = name[:160]
    row.category = category[:80]
    if payload.sort_order is not None:
        row.sort_order = int(payload.sort_order)
    row.is_active = bool(payload.is_active)
    db.commit()
    db.refresh(row)
    return _item_out(row)


@router.delete("/items/{item_id}")
def delete_linen_item(
    item_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_items),
) -> dict[str, bool]:
    row = db.query(LinenItems).filter(LinenItems.id == item_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Prenda no encontrada")
    has_counts = (
        db.query(LinenInventoryCounts.id)
        .filter(LinenInventoryCounts.linen_item_id == item_id)
        .first()
        is not None
    )
    if has_counts:
        row.is_active = False
    else:
        db.delete(row)
    db.commit()
    return {"ok": True}


@router.get("/counts", response_model=list[LinenInventoryCountSummary], include_in_schema=False)
@router.get("/counts/", response_model=list[LinenInventoryCountSummary])
def list_linen_inventory_counts(
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_inventory),
) -> list[LinenInventoryCountSummary]:
    ensure_linen_inventory_catalog(db)
    db.commit()
    rows = (
        db.query(
            LinenInventoryCounts.counted_on,
            func.count(LinenInventoryCounts.id),
            func.coalesce(func.sum(LinenInventoryCounts.quantity), 0),
        )
        .group_by(LinenInventoryCounts.counted_on)
        .order_by(LinenInventoryCounts.counted_on.desc())
        .all()
    )
    return [
        LinenInventoryCountSummary(
            counted_on=counted_on,
            item_count=int(item_count or 0),
            total_quantity=int(total_quantity or 0),
        )
        for counted_on, item_count, total_quantity in rows
        if counted_on is not None
    ]


@router.delete("/counts/{counted_on}")
def delete_linen_inventory_count(
    counted_on: date,
    db: Session = Depends(get_db),
    _: Users = Depends(require_linen_inventory),
) -> dict[str, bool]:
    deleted = (
        db.query(LinenInventoryCounts)
        .filter(LinenInventoryCounts.counted_on == counted_on)
        .delete(synchronize_session=False)
    )
    db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="Conteo no encontrado")
    return {"ok": True}
