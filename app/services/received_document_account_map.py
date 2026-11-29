"""Resolve accounting accounts for received tax documents from DB catalog."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from sqlalchemy.orm import Session, joinedload

from app.models.accounting_accounts import AccountingAccounts
from app.models.received_document_account_mappings import ReceivedDocumentAccountMappings
from app.models.tax_documents import TaxDocuments
from app.services import dte_catalog

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[2]
CATALOG_PATH = BASE_DIR / "app" / "data" / "received_document_account_mappings.json"


def normalize_identification_number(value: str | None) -> str:
    """Normalize Chilean RUT / supplier id for stable matching."""
    raw = str(value or "").strip().upper()
    if not raw:
        return ""
    # Keep digits, K, and a single dash before the check digit when present.
    cleaned = re.sub(r"[^0-9K\-]", "", raw)
    cleaned = cleaned.replace("--", "-")
    return cleaned[:80]


def _load_catalog_rows() -> list[dict]:
    if not CATALOG_PATH.exists():
        return []
    try:
        rows = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("received account mapping catalog unreadable: %s", exc)
        return []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def ensure_received_document_account_mappings_from_catalog(db: Session) -> int:
    """
    Upsert RUT→account mappings from app/data/received_document_account_mappings.json.
    Also assigns the mapped account to received docs that still lack one.
    """
    catalog = _load_catalog_rows()
    if not catalog:
        return 0

    accounts_by_code = {
        str(row.code or "").strip(): row
        for row in db.query(AccountingAccounts).all()
        if str(row.code or "").strip()
    }
    existing = {
        normalize_identification_number(row.identification_number): row
        for row in db.query(ReceivedDocumentAccountMappings).all()
        if normalize_identification_number(row.identification_number)
    }

    changed = 0
    for item in catalog:
        key = normalize_identification_number(item.get("identification_number"))
        account_code = str(item.get("accounting_account_code") or "").strip()
        if not key or not account_code:
            continue
        account = accounts_by_code.get(account_code)
        if account is None or not account.is_active:
            logger.warning(
                "received mapping skip %s: account code %s missing/inactive",
                key,
                account_code,
            )
            continue

        company_name = str(item.get("company_name") or "").strip()[:180]
        high_amount_account_code = str(item.get("high_amount_account_code") or "").strip()
        high_amount_threshold_raw = item.get("high_amount_threshold")
        try:
            high_amount_threshold = (
                float(high_amount_threshold_raw)
                if high_amount_threshold_raw not in (None, "")
                else None
            )
        except (TypeError, ValueError):
            high_amount_threshold = None
        high_amount_account = None
        if high_amount_account_code:
            high_amount_account = accounts_by_code.get(high_amount_account_code)
            if high_amount_account is None or not high_amount_account.is_active:
                logger.warning(
                    "received mapping skip high-amount override %s: account code %s missing/inactive",
                    key,
                    high_amount_account_code,
                )
                high_amount_account = None
        notes = str(item.get("notes") or "").strip() or None
        is_active = bool(item.get("active", True))
        account_id = int(account.id)
        high_amount_account_id = (
            int(high_amount_account.id) if high_amount_account is not None else None
        )
        row = existing.get(key)
        if row is None:
            row = ReceivedDocumentAccountMappings(
                identification_number=key,
                company_name=company_name,
                accounting_account_id=account_id,
                high_amount_threshold=high_amount_threshold,
                high_amount_accounting_account_id=high_amount_account_id,
                notes=notes,
                is_active=is_active,
            )
            db.add(row)
            existing[key] = row
            changed += 1
            continue

        row_changed = False
        if row.identification_number != key:
            row.identification_number = key
            row_changed = True
        if company_name and (row.company_name or "") != company_name:
            row.company_name = company_name
            row_changed = True
        if int(row.accounting_account_id or 0) != account_id:
            row.accounting_account_id = account_id
            row_changed = True
        current_threshold = (
            float(row.high_amount_threshold)
            if row.high_amount_threshold is not None
            else None
        )
        if current_threshold != high_amount_threshold:
            row.high_amount_threshold = high_amount_threshold
            row_changed = True
        if int(row.high_amount_accounting_account_id or 0) != int(high_amount_account_id or 0):
            row.high_amount_accounting_account_id = high_amount_account_id
            row_changed = True
        if (row.notes or None) != notes:
            row.notes = notes
            row_changed = True
        if bool(row.is_active) != is_active:
            row.is_active = is_active
            row_changed = True
        if row_changed:
            changed += 1

    if changed:
        db.commit()

    changed += _backfill_received_accounts_from_map(db)
    return changed


def _backfill_received_accounts_from_map(db: Session) -> int:
    """Assign mapped accounts to received docs for mapped supplier RUTs."""
    mapping = load_active_received_account_map(db)
    if not mapping:
        return 0
    received_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_RECEIVED)
    if received_id is None:
        return 0

    updated = 0
    rows = (
        db.query(TaxDocuments)
        .filter(TaxDocuments.dte_version_id == int(received_id))
        .all()
    )
    for row in rows:
        key = normalize_identification_number(row.identification_number)
        if key not in mapping:
            continue
        account_id = resolve_received_accounting_account_id(
            db,
            row.identification_number,
            total_amount=float(row.total_amount or 0),
            mapping=mapping,
        )
        if not account_id:
            continue
        if int(row.accounting_account_id or 0) == int(account_id):
            continue
        row.accounting_account_id = int(account_id)
        updated += 1
    if updated:
        db.commit()
    return updated


def load_active_received_account_map(db: Session) -> dict[str, dict[str, float | int | None]]:
    """Return active received-account rules keyed by normalized supplier id."""
    rows = (
        db.query(ReceivedDocumentAccountMappings)
        .filter(ReceivedDocumentAccountMappings.is_active.is_(True))
        .all()
    )
    mapping: dict[str, dict[str, float | int | None]] = {}
    for row in rows:
        key = normalize_identification_number(row.identification_number)
        if not key:
            continue
        account_id = int(row.accounting_account_id or 0)
        if account_id > 0:
            mapping[key] = {
                "accounting_account_id": account_id,
                "high_amount_threshold": (
                    float(row.high_amount_threshold)
                    if row.high_amount_threshold is not None
                    else None
                ),
                "high_amount_accounting_account_id": (
                    int(row.high_amount_accounting_account_id)
                    if row.high_amount_accounting_account_id
                    else None
                ),
            }
    return mapping


def resolve_received_accounting_account_id(
    db: Session,
    identification_number: str | None,
    *,
    total_amount: float | None = None,
    mapping: dict[str, dict[str, float | int | None]] | None = None,
) -> int | None:
    key = normalize_identification_number(identification_number)
    if not key:
        return None
    table = mapping if mapping is not None else load_active_received_account_map(db)
    rule = table.get(key)
    if not rule:
        return None
    account_id = int(rule.get("accounting_account_id") or 0)
    threshold = rule.get("high_amount_threshold")
    high_amount_account_id = int(rule.get("high_amount_accounting_account_id") or 0)
    if (
        total_amount is not None
        and threshold is not None
        and float(total_amount) > float(threshold)
        and high_amount_account_id > 0
    ):
        account_id = high_amount_account_id
    if not account_id:
        return None
    active = (
        db.query(AccountingAccounts.id)
        .filter(
            AccountingAccounts.id == account_id,
            AccountingAccounts.is_active.is_(True),
        )
        .first()
    )
    return int(account_id) if active else None


def serialize_mapping_row(row: ReceivedDocumentAccountMappings) -> dict:
    account = row.accounting_account
    high_amount_account = row.high_amount_accounting_account
    return {
        "id": row.id,
        "identification_number": row.identification_number,
        "company_name": row.company_name or "",
        "accounting_account_id": row.accounting_account_id,
        "account_code": (account.code if account else "") or "",
        "account_name": (account.name if account else "") or "",
        "high_amount_threshold": (
            float(row.high_amount_threshold)
            if row.high_amount_threshold is not None
            else None
        ),
        "high_amount_accounting_account_id": row.high_amount_accounting_account_id,
        "high_amount_account_code": (
            (high_amount_account.code if high_amount_account else "") or ""
        ),
        "high_amount_account_name": (
            (high_amount_account.name if high_amount_account else "") or ""
        ),
        "notes": row.notes,
        "is_active": bool(row.is_active),
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def get_mapping_with_account(
    db: Session, mapping_id: int
) -> ReceivedDocumentAccountMappings | None:
    return (
        db.query(ReceivedDocumentAccountMappings)
        .options(
            joinedload(ReceivedDocumentAccountMappings.accounting_account),
            joinedload(ReceivedDocumentAccountMappings.high_amount_accounting_account),
        )
        .filter(ReceivedDocumentAccountMappings.id == mapping_id)
        .first()
    )
