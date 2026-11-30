"""Resolve accounting accounts for issued tax documents from DB catalog."""

from __future__ import annotations

import calendar
import json
import logging
import re
from datetime import date
from pathlib import Path

from sqlalchemy.orm import Session, joinedload

from app.models.accounting_accounts import AccountingAccounts
from app.models.issued_document_account_mappings import IssuedDocumentAccountMappings
from app.models.tax_documents import TaxDocuments
from app.services import dte_catalog
from app.services.received_document_account_map import normalize_identification_number

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parents[2]
CATALOG_PATH = BASE_DIR / "app" / "data" / "issued_document_account_mappings.json"
_PERIOD_KEY_RE = re.compile(r"^(\d{2})-(\d{4})$")


def _load_catalog_rows() -> list[dict]:
    if not CATALOG_PATH.exists():
        return []
    try:
        rows = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("issued account mapping catalog unreadable: %s", exc)
        return []
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def ensure_issued_document_account_mappings_from_catalog(db: Session) -> int:
    """
    Upsert customer RUT→account mappings from issued_document_account_mappings.json.
    Also applies mapped accounts to issued docs for those RUTs.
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
        for row in db.query(IssuedDocumentAccountMappings).all()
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
                "issued mapping skip %s: account code %s missing/inactive",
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
                    "issued mapping skip high-amount override %s: account code %s missing/inactive",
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
            row = IssuedDocumentAccountMappings(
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
        if int(row.high_amount_accounting_account_id or 0) != int(
            high_amount_account_id or 0
        ):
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

    changed += _apply_issued_accounts_from_map(db)
    changed += apply_issued_folio_period_overrides(db)
    return changed


def parse_period_key(period_key: str | None) -> date | None:
    """Parse MM-YYYY into the last calendar day of that month."""
    text = str(period_key or "").strip()
    match = _PERIOD_KEY_RE.match(text)
    if not match:
        return None
    month = int(match.group(1))
    year = int(match.group(2))
    if month < 1 or month > 12:
        return None
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, last_day)


def period_key_from_date(day: date | None) -> str:
    if day is None:
        return ""
    return f"{day.month:02d}-{day.year}"


def load_folio_period_keys() -> dict[str, dict[str, str]]:
    """Customer RUT → {folio → MM-YYYY} from catalog (EERR attribution overrides)."""
    out: dict[str, dict[str, str]] = {}
    for item in _load_catalog_rows():
        if not bool(item.get("active", True)):
            continue
        key = normalize_identification_number(item.get("identification_number"))
        raw = item.get("folio_period_keys")
        if not key or not isinstance(raw, dict) or not raw:
            continue
        folio_periods: dict[str, str] = {}
        for folio_raw, period_raw in raw.items():
            folio = str(folio_raw or "").strip()
            period = str(period_raw or "").strip()
            if not folio or parse_period_key(period) is None:
                continue
            folio_periods[folio] = period
        if folio_periods:
            out[key] = folio_periods
    return out


def resolve_issued_period_override(
    identification_number: str | None,
    folio: str | None,
    *,
    folio_period_keys: dict[str, dict[str, str]] | None = None,
) -> tuple[str, date] | None:
    """
    Return (period_key, issued_at) when catalog forces a folio into another month.
    issued_at is the last day of that month so EERR month filters still work.
    """
    key = normalize_identification_number(identification_number)
    folio_key = str(folio or "").strip()
    if not key or not folio_key:
        return None
    table = folio_period_keys if folio_period_keys is not None else load_folio_period_keys()
    period = (table.get(key) or {}).get(folio_key)
    day = parse_period_key(period)
    if not period or day is None:
        return None
    return period, day


def apply_issued_folio_period_overrides(db: Session) -> int:
    """Stamp catalog folio→period overrides onto matching issued tax documents."""
    folio_periods = load_folio_period_keys()
    if not folio_periods:
        return 0
    issued_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_ISSUED)
    if issued_id is None:
        return 0
    updated = 0
    rows = (
        db.query(TaxDocuments)
        .filter(TaxDocuments.dte_version_id == int(issued_id))
        .all()
    )
    for row in rows:
        override = resolve_issued_period_override(
            row.identification_number,
            row.folio,
            folio_period_keys=folio_periods,
        )
        if override is None:
            continue
        period_key, issued_at = override
        if row.period == period_key and row.issued_at == issued_at:
            continue
        row.period = period_key
        row.issued_at = issued_at
        updated += 1
    if updated:
        db.commit()
    return updated


def _folio_account_ids_from_catalog(db: Session) -> dict[str, dict[str, int]]:
    """Customer RUT → {folio → accounting_account_id} from catalog."""
    accounts_by_code = {
        str(row.code or "").strip(): int(row.id)
        for row in db.query(AccountingAccounts).filter(AccountingAccounts.is_active.is_(True)).all()
        if str(row.code or "").strip()
    }
    out: dict[str, dict[str, int]] = {}
    for item in _load_catalog_rows():
        if not bool(item.get("active", True)):
            continue
        key = normalize_identification_number(item.get("identification_number"))
        raw_folios = item.get("folio_account_codes")
        if not key or not isinstance(raw_folios, dict) or not raw_folios:
            continue
        folio_ids: dict[str, int] = {}
        for folio_raw, code_raw in raw_folios.items():
            folio = str(folio_raw or "").strip()
            code = str(code_raw or "").strip()
            account_id = accounts_by_code.get(code)
            if not folio or not account_id:
                continue
            folio_ids[folio] = int(account_id)
        if folio_ids:
            out[key] = folio_ids
    return out


def _apply_issued_accounts_from_map(db: Session) -> int:
    """Assign mapped accounts to issued docs for mapped customer RUTs."""
    mapping = load_active_issued_account_map(db)
    if not mapping:
        return 0
    issued_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_ISSUED)
    if issued_id is None:
        return 0

    updated = 0
    rows = (
        db.query(TaxDocuments)
        .filter(TaxDocuments.dte_version_id == int(issued_id))
        .all()
    )
    for row in rows:
        account_id = resolve_issued_accounting_account_id(
            db,
            row.identification_number,
            total_amount=float(row.total_amount or 0),
            folio=row.folio,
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


def load_active_issued_account_map(db: Session) -> dict[str, dict]:
    """Return active issued-account rules keyed by normalized customer id."""
    rows = (
        db.query(IssuedDocumentAccountMappings)
        .filter(IssuedDocumentAccountMappings.is_active.is_(True))
        .all()
    )
    mapping: dict[str, dict] = {}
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
                "folio_account_ids": {},
            }
    folio_overrides = _folio_account_ids_from_catalog(db)
    for key, folio_ids in folio_overrides.items():
        if key not in mapping:
            continue
        mapping[key]["folio_account_ids"] = folio_ids
    return mapping


def resolve_issued_accounting_account_id(
    db: Session,
    identification_number: str | None,
    *,
    total_amount: float | None = None,
    folio: str | None = None,
    mapping: dict | None = None,
) -> int | None:
    key = normalize_identification_number(identification_number)
    if not key:
        return None
    table = mapping if mapping is not None else load_active_issued_account_map(db)
    rule = table.get(key)
    if not rule:
        return None
    account_id = int(rule.get("accounting_account_id") or 0)
    folio_key = str(folio or "").strip()
    folio_account_ids = rule.get("folio_account_ids") or {}
    if folio_key and isinstance(folio_account_ids, dict) and folio_key in folio_account_ids:
        account_id = int(folio_account_ids.get(folio_key) or 0)
    else:
        threshold = rule.get("high_amount_threshold")
        high_amount_account_id = int(rule.get("high_amount_accounting_account_id") or 0)
        # >= threshold → high account (e.g. Iplacex < 1M Hospedaje, >= 1M Estacionamiento).
        if (
            total_amount is not None
            and threshold is not None
            and float(total_amount) >= float(threshold)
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


def serialize_mapping_row(row: IssuedDocumentAccountMappings) -> dict:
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
) -> IssuedDocumentAccountMappings | None:
    return (
        db.query(IssuedDocumentAccountMappings)
        .options(
            joinedload(IssuedDocumentAccountMappings.accounting_account),
            joinedload(IssuedDocumentAccountMappings.high_amount_accounting_account),
        )
        .filter(IssuedDocumentAccountMappings.id == mapping_id)
        .first()
    )
