"""Seed manual issued income for parking bank transfers (Transferido)."""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.accounting_accounts import AccountingAccounts
from app.models.customers import Customers
from app.models.tax_documents import TaxDocuments
from app.services import dte_catalog
from app.services.received_document_account_map import normalize_identification_number
from app.services.tax_documents_fetch import _split_cl_iva

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[2]
CATALOG_PATH = BASE_DIR / "app" / "data" / "manual_issued_parking_transfers.json"
SEED_MARK = "manual_issued_parking_transfers"


def _load_catalog() -> dict | None:
    if not CATALOG_PATH.exists():
        return None
    try:
        payload = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("manual parking transfers catalog unreadable: %s", exc)
        return None
    if not isinstance(payload, dict) or not payload.get("active", True):
        return None
    return payload


def ensure_manual_issued_parking_transfers(db: Session) -> int:
    """
    Upsert issued boletas for catalog parking transfers → Estacionamiento.

    Folio = prefix + MM + II (e.g. 4103T0101). force_paid → Imputada Pagada.
    """
    catalog = _load_catalog()
    if not catalog:
        return 0

    try:
        from app.services.accounting_concept_map import ensure_concept_labels_from_coa

        ensure_concept_labels_from_coa(db)
    except Exception:  # noqa: BLE001
        logger.warning("manual parking transfers: CoA sync skipped", exc_info=True)

    issued_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_ISSUED)
    receipt_type_id = dte_catalog.type_id_by_code(db, dte_catalog.TYPE_CODE_RECEIPT)
    paid_id = dte_catalog.paid_status_id(db)
    waiting_id = dte_catalog.waiting_status_id(db)
    if issued_id is None or receipt_type_id is None or paid_id is None:
        return 0

    rut = normalize_identification_number(catalog.get("identification_number"))
    company_name = str(catalog.get("company_name") or "").strip()[:180]
    prefix = str(catalog.get("folio_prefix") or "").strip()
    account_code = str(catalog.get("accounting_account_code") or "").strip()
    type_code = str(catalog.get("dte_type_code") or "39").strip() or "39"
    force_paid = bool(catalog.get("force_paid", True))
    try:
        year = int(catalog.get("year") or date.today().year)
    except (TypeError, ValueError):
        year = date.today().year

    transfers = catalog.get("transfers")
    if not rut or not prefix or not isinstance(transfers, list) or not transfers:
        return 0

    type_id = dte_catalog.type_id_by_code(db, type_code) or receipt_type_id
    account = (
        db.query(AccountingAccounts)
        .filter(
            AccountingAccounts.code == account_code,
            AccountingAccounts.is_active.is_(True),
        )
        .first()
    )
    account_id = int(account.id) if account is not None else None
    if account_id is None:
        logger.warning(
            "manual parking transfers: account %s missing",
            account_code,
        )
        return 0

    if company_name:
        _ensure_customer(db, rut, company_name)

    keep_keys: set[tuple[str, str]] = set()
    changed = 0
    for item in transfers:
        if not isinstance(item, dict):
            continue
        try:
            month = int(item.get("month") or 0)
            index = int(item.get("index") or 1)
            total_amount = float(item.get("total_amount") or 0)
        except (TypeError, ValueError):
            continue
        if month < 1 or month > 12 or index < 1 or total_amount <= 0:
            continue

        folio = f"{prefix}{month:02d}{index:02d}"[:40]
        keep_keys.add((rut, folio))
        issued_at = date(year, month, 1)
        period = f"{month:02d}-{year}"
        status_id = int(paid_id) if force_paid else int(waiting_id or paid_id)
        net_amount, exempt_amount, tax_amount = _split_cl_iva(
            total_amount,
            doc_type=type_code,
        )

        row = (
            db.query(TaxDocuments)
            .filter(
                TaxDocuments.dte_version_id == int(issued_id),
                TaxDocuments.dte_type_id == int(type_id),
                TaxDocuments.folio == folio,
                TaxDocuments.identification_number == rut,
            )
            .first()
        )
        if row is None:
            db.add(
                TaxDocuments(
                    dte_version_id=int(issued_id),
                    dte_type_id=int(type_id),
                    folio=folio,
                    identification_number=rut,
                    status_id=status_id,
                    accounting_account_id=account_id,
                    period=period,
                    issued_at=issued_at,
                    net_amount=net_amount,
                    exempt_amount=exempt_amount,
                    tax_amount=tax_amount,
                    total_amount=total_amount,
                    branch="",
                    pms_class="Manual",
                    pms_ref="",
                    source="manual",
                    comment="",
                    raw_json=json.dumps(
                        {
                            "manual": True,
                            "seed": SEED_MARK,
                            "company_name": company_name,
                            "dte_type_code": type_code,
                            "note": "Incorporar a Ingreso estacionamiento (Transferido)",
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            changed += 1
            continue

        row_changed = False
        if row.status_id != status_id:
            row.status_id = status_id
            row_changed = True
        if row.accounting_account_id != account_id:
            row.accounting_account_id = account_id
            row_changed = True
        if abs(float(row.total_amount or 0) - total_amount) > 0.5:
            row.total_amount = total_amount
            row.net_amount = net_amount
            row.exempt_amount = exempt_amount
            row.tax_amount = tax_amount
            row_changed = True
        if row.period != period:
            row.period = period
            row_changed = True
        if row.issued_at != issued_at:
            row.issued_at = issued_at
            row_changed = True
        if str(row.source or "") != "manual":
            row.source = "manual"
            row_changed = True
        if row_changed:
            changed += 1

    changed += _purge_stale_seeds(
        db,
        issued_id=int(issued_id),
        keep_keys=keep_keys,
    )

    if changed:
        db.commit()
    return changed


def _purge_stale_seeds(
    db: Session,
    *,
    issued_id: int,
    keep_keys: set[tuple[str, str]],
) -> int:
    rows = (
        db.query(TaxDocuments)
        .filter(
            TaxDocuments.dte_version_id == int(issued_id),
            TaxDocuments.source == "manual",
        )
        .all()
    )
    deleted = 0
    for row in rows:
        raw = str(row.raw_json or "")
        if SEED_MARK not in raw:
            continue
        key = (
            normalize_identification_number(row.identification_number),
            str(row.folio or "").strip(),
        )
        if key in keep_keys:
            continue
        db.delete(row)
        deleted += 1
    return deleted


def _ensure_customer(db: Session, identification_number: str, company_name: str) -> None:
    row = (
        db.query(Customers)
        .filter(Customers.identification_number == identification_number)
        .first()
    )
    if row is None:
        try:
            with db.begin_nested():
                db.add(
                    Customers(
                        identification_number=identification_number,
                        company_name=company_name,
                    )
                )
                db.flush()
        except IntegrityError:
            row = (
                db.query(Customers)
                .filter(Customers.identification_number == identification_number)
                .first()
            )
    if row is not None and company_name and row.company_name != company_name:
        row.company_name = company_name
