from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.accounting_accounts import AccountingAccounts
from app.models.issued_document_account_mappings import IssuedDocumentAccountMappings
from app.models.users import Users
from app.schemas.issued_document_account_mappings import (
    IssuedDocumentAccountMappingsCreate,
    IssuedDocumentAccountMappingsOut,
    IssuedDocumentAccountMappingsUpdate,
)
from app.services.issued_document_account_map import (
    get_mapping_with_account,
    serialize_mapping_row,
)
from app.services.received_document_account_map import normalize_identification_number

router = APIRouter(
    prefix="/issued-document-account-mappings",
    tags=["issued-document-account-mappings"],
)


def _require_active_account(db: Session, account_id: int) -> AccountingAccounts:
    account = (
        db.query(AccountingAccounts)
        .filter(AccountingAccounts.id == account_id)
        .first()
    )
    if not account:
        raise HTTPException(status_code=400, detail="Cuenta contable no encontrada")
    if not account.is_active:
        raise HTTPException(status_code=400, detail="La cuenta contable está inactiva")
    return account


def _validate_high_amount_rule(
    db: Session,
    threshold: float | None,
    high_amount_account_id: int | None,
) -> None:
    if threshold is None and high_amount_account_id is None:
        return
    if threshold is None or high_amount_account_id is None:
        raise HTTPException(
            status_code=400,
            detail="La regla por monto requiere umbral y cuenta contable",
        )
    if float(threshold) <= 0:
        raise HTTPException(status_code=400, detail="El umbral debe ser mayor a 0")
    _require_active_account(db, int(high_amount_account_id))


def _ensure_unique_rut(
    db: Session, identification_number: str, *, exclude_id: int | None = None
) -> None:
    query = db.query(IssuedDocumentAccountMappings).filter(
        IssuedDocumentAccountMappings.identification_number == identification_number
    )
    if exclude_id is not None:
        query = query.filter(IssuedDocumentAccountMappings.id != exclude_id)
    if query.first():
        raise HTTPException(
            status_code=400,
            detail="Ya existe un mapeo para ese RUT / identificador",
        )


@router.get("/", response_model=list[IssuedDocumentAccountMappingsOut])
def list_issued_document_account_mappings(
    active_only: bool = False,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> list[dict]:
    query = db.query(IssuedDocumentAccountMappings).options(
        joinedload(IssuedDocumentAccountMappings.accounting_account),
        joinedload(IssuedDocumentAccountMappings.high_amount_accounting_account),
    )
    if active_only:
        query = query.filter(IssuedDocumentAccountMappings.is_active.is_(True))
    rows = query.order_by(
        IssuedDocumentAccountMappings.company_name.asc(),
        IssuedDocumentAccountMappings.identification_number.asc(),
        IssuedDocumentAccountMappings.id.asc(),
    ).all()
    return [serialize_mapping_row(row) for row in rows]


@router.get("/{mapping_id}", response_model=IssuedDocumentAccountMappingsOut)
def get_issued_document_account_mapping(
    mapping_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict:
    row = get_mapping_with_account(db, mapping_id)
    if not row:
        raise HTTPException(status_code=404, detail="Mapeo no encontrado")
    return serialize_mapping_row(row)


@router.post(
    "/",
    response_model=IssuedDocumentAccountMappingsOut,
    status_code=status.HTTP_201_CREATED,
)
def create_issued_document_account_mapping(
    payload: IssuedDocumentAccountMappingsCreate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict:
    identification_number = normalize_identification_number(payload.identification_number)
    if not identification_number:
        raise HTTPException(status_code=400, detail="El RUT / identificador es obligatorio")
    _require_active_account(db, int(payload.accounting_account_id))
    _validate_high_amount_rule(
        db,
        payload.high_amount_threshold,
        payload.high_amount_accounting_account_id,
    )
    _ensure_unique_rut(db, identification_number)

    row = IssuedDocumentAccountMappings(
        identification_number=identification_number,
        company_name=str(payload.company_name or "").strip()[:180],
        accounting_account_id=int(payload.accounting_account_id),
        high_amount_threshold=payload.high_amount_threshold,
        high_amount_accounting_account_id=payload.high_amount_accounting_account_id,
        notes=(str(payload.notes).strip() if payload.notes else None) or None,
        is_active=bool(payload.is_active),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Ya existe un mapeo para ese RUT / identificador",
        ) from exc
    db.refresh(row)
    row = get_mapping_with_account(db, row.id)
    return serialize_mapping_row(row)


@router.put("/{mapping_id}", response_model=IssuedDocumentAccountMappingsOut)
def update_issued_document_account_mapping(
    mapping_id: int,
    payload: IssuedDocumentAccountMappingsUpdate,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> dict:
    row = (
        db.query(IssuedDocumentAccountMappings)
        .filter(IssuedDocumentAccountMappings.id == mapping_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Mapeo no encontrado")

    data = payload.model_dump(exclude_unset=True)
    next_threshold = (
        data["high_amount_threshold"]
        if "high_amount_threshold" in data
        else row.high_amount_threshold
    )
    next_high_amount_account_id = (
        data["high_amount_accounting_account_id"]
        if "high_amount_accounting_account_id" in data
        else row.high_amount_accounting_account_id
    )
    _validate_high_amount_rule(db, next_threshold, next_high_amount_account_id)
    if "identification_number" in data:
        identification_number = normalize_identification_number(
            data.get("identification_number")
        )
        if not identification_number:
            raise HTTPException(status_code=400, detail="El RUT / identificador es obligatorio")
        _ensure_unique_rut(db, identification_number, exclude_id=row.id)
        row.identification_number = identification_number
    if "company_name" in data:
        row.company_name = str(data.get("company_name") or "").strip()[:180]
    if "accounting_account_id" in data and data.get("accounting_account_id") is not None:
        account_id = int(data["accounting_account_id"])
        _require_active_account(db, account_id)
        row.accounting_account_id = account_id
    if "high_amount_threshold" in data:
        row.high_amount_threshold = data.get("high_amount_threshold")
    if "high_amount_accounting_account_id" in data:
        value = data.get("high_amount_accounting_account_id")
        row.high_amount_accounting_account_id = int(value) if value is not None else None
    if "notes" in data:
        notes = data.get("notes")
        row.notes = (str(notes).strip() if notes is not None else None) or None
    if "is_active" in data and data.get("is_active") is not None:
        row.is_active = bool(data["is_active"])

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Ya existe un mapeo para ese RUT / identificador",
        ) from exc
    row = get_mapping_with_account(db, mapping_id)
    return serialize_mapping_row(row)


@router.delete("/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_issued_document_account_mapping(
    mapping_id: int,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> None:
    row = (
        db.query(IssuedDocumentAccountMappings)
        .filter(IssuedDocumentAccountMappings.id == mapping_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Mapeo no encontrado")
    db.delete(row)
    db.commit()
