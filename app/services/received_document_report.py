"""Received boletas and facturas report, searchable by supplier."""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy.orm import Session, joinedload

from app.models.tax_documents import TaxDocuments
from app.schemas.tax_documents import TaxDocumentOut
from app.services import dte_catalog

DOCUMENT_KIND_ALL = "all"
DOCUMENT_KIND_RECEIPT = "receipt"
DOCUMENT_KIND_INVOICE = "invoice"
ALLOWED_DOCUMENT_KINDS = {DOCUMENT_KIND_ALL, DOCUMENT_KIND_RECEIPT, DOCUMENT_KIND_INVOICE}


def normalize_rut(value: str) -> str:
    return re.sub(r"[^0-9K]", "", str(value or "").upper())


def supplier_matches(query: str, *, identification_number: str, company_name: str) -> bool:
    needle = str(query or "").strip().lower()
    if not needle:
        return True
    if needle in str(company_name or "").lower():
        return True
    rut_needle = normalize_rut(query)
    if not rut_needle:
        return False
    return rut_needle in normalize_rut(identification_number)


def document_kind_from_type(*, code: str = "", name: str = "") -> str:
    """Classify a catalog DTE type as receipt or invoice using its stored name."""
    from app.api.tax_documents import _dte_type_name_es

    label = _dte_type_name_es(code=code, name=name).lower()
    if "nota" in label and ("crédito" in label or "credito" in label):
        return "other"
    if "factura" in label:
        return DOCUMENT_KIND_INVOICE
    if "boleta" in label:
        return DOCUMENT_KIND_RECEIPT
    return "other"


def list_received_document_report(
    db: Session,
    *,
    supplier: str = "",
    document_kind: str = DOCUMENT_KIND_ALL,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict:
    kind = str(document_kind or DOCUMENT_KIND_ALL).strip().lower() or DOCUMENT_KIND_ALL
    if kind not in ALLOWED_DOCUMENT_KINDS:
        raise ValueError("Tipo de documento inválido.")
    if not str(supplier or "").strip():
        raise ValueError("Selecciona un proveedor.")

    from app.api.tax_documents import (
        _default_range,
        _parse_bound,
        _serialize_doc,
        _supplier_name_map,
        repair_received_credit_note_amounts,
    )

    repair_received_credit_note_amounts(db)
    start, end = _default_range()
    date_from = _parse_bound(from_date, fallback=start)
    date_to = _parse_bound(to_date, fallback=end)
    received_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_RECEIVED)
    if received_id is None:
        return _empty_report(date_from, date_to, supplier, kind)

    rows = (
        db.query(TaxDocuments)
        .options(
            joinedload(TaxDocuments.status),
            joinedload(TaxDocuments.dte_type),
            joinedload(TaxDocuments.dte_version),
            joinedload(TaxDocuments.accounting_account),
        )
        .filter(
            TaxDocuments.dte_version_id == int(received_id),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .order_by(TaxDocuments.issued_at.desc(), TaxDocuments.id.desc())
        .all()
    )
    names = _supplier_name_map(db, [row.identification_number for row in rows])
    items: list[TaxDocumentOut] = []
    for row in rows:
        type_code = row.dte_type.code if row.dte_type is not None else ""
        type_name = row.dte_type.name if row.dte_type is not None else ""
        row_kind = document_kind_from_type(code=type_code or "", name=type_name or "")
        if kind != DOCUMENT_KIND_ALL and row_kind != kind:
            continue
        company_name = names.get(row.identification_number or "", "")
        if not supplier_matches(
            supplier,
            identification_number=row.identification_number or "",
            company_name=company_name,
        ):
            continue
        items.append(_serialize_doc(row, company_name=company_name))

    suppliers = {
        normalize_rut(item.identification_number) or item.identification_number
        for item in items
        if item.identification_number
    }
    return {
        "items": items,
        "total": len(items),
        "supplier_count": len(suppliers),
        "net_amount": round(sum(float(item.net_amount or 0) for item in items), 2),
        "tax_amount": round(sum(float(item.tax_amount or 0) for item in items), 2),
        "total_amount": round(sum(float(item.total_amount or 0) for item in items), 2),
        "from_date": date_from,
        "to_date": date_to,
        "supplier": str(supplier or "").strip(),
        "document_kind": kind,
    }


def _empty_report(date_from: date, date_to: date, supplier: str, kind: str) -> dict:
    return {
        "items": [],
        "total": 0,
        "supplier_count": 0,
        "net_amount": 0,
        "tax_amount": 0,
        "total_amount": 0,
        "from_date": date_from,
        "to_date": date_to,
        "supplier": str(supplier or "").strip(),
        "document_kind": kind,
    }
