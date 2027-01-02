"""Weekly linen inventory counts for reception."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.linen_inventory import LinenInventoryCounts, LinenItems
from app.models.permissions import RolePermissions
from app.models.users import Users
from app.schemas.linen_inventory import LinenInventoryOut, LinenInventoryUpdate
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
    if "linen_inventory" not in _permission_codes_for_user(db, user):
        raise HTTPException(status_code=403, detail="No autorizado")
    return user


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
