"""Accounting reports: EERR (income statement) and consolidated by month."""

from __future__ import annotations

import logging
import re
from calendar import monthrange
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.accounting_accounts import AccountingAccounts
from app.models.customers import Customers
from app.models.hr_period_amounts import HrPeriodAmounts
from app.models.suppliers import Suppliers
from app.models.tax_documents import TaxDocuments
from app.models.users import Users
from app.services.commission_fees import (
    load_commission_amounts_by_account_id,
    load_commission_detail_lines,
)
from app.schemas.reports import (
    EerrAccountRow,
    EerrConsolidatedOut,
    EerrConsolidatedRow,
    EerrDetailLine,
    EerrDetailOut,
    EerrReportOut,
    OccupancyDayRow,
    OccupancyReportOut,
    OccupancyRoomTypeMonthRow,
    OccupancyRoomTypeRow,
    OccupancyRoomTypesByMonthOut,
    ReceivedDocumentReportOut,
)
from app.schemas.linen_inventory import LinenInventoryReportOut
from app.services.linen_inventory_report import build_linen_inventory_report
from app.services.eerr_snapshots import (
    empty_eerr_month_report,
    load_eerr_month_snapshots,
    save_eerr_month_snapshot,
)
from app.services import dte_catalog
from app.services.accounting_concept_map import (
    load_expense_accounts,
    load_fixed_asset_accounts,
    load_income_accounts,
)
from app.api.tax_documents import (
    _has_pdf,
)
from app.services.extranet_web_client import ExtranetWebError
from app.services.manual_received_boletas import (
    is_retired_manual_seed,
)
from app.services.occupancy_store import (
    load_occupancy_report,
    load_occupancy_room_types_by_month,
    refresh_occupancy_period,
)
from app.services.tax_documents_fetch import TaxDocumentsFetchClient, _split_cl_iva

router = APIRouter(prefix="/reports", tags=["reports"])
logger = logging.getLogger(__name__)

_MONTH_LABELS_ES = (
    "",
    "Ene",
    "Feb",
    "Mar",
    "Abr",
    "May",
    "Jun",
    "Jul",
    "Ago",
    "Sep",
    "Oct",
    "Nov",
    "Dic",
)


def _parse_period(value: str | None, *, fallback: date | None = None) -> date:
    """Parse YYYY-MM or MM-YYYY into the first day of that month."""
    text = str(value or "").strip()
    if not text and fallback is not None:
        return date(fallback.year, fallback.month, 1)
    if not text:
        today = date.today()
        return date(today.year, today.month, 1)
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})", text)
    if match:
        year, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            return date(year, month, 1)
    match = re.fullmatch(r"(\d{1,2})[-/](\d{4})", text)
    if match:
        month, year = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            return date(year, month, 1)
    try:
        parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        return date(parsed.year, parsed.month, 1)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Periodo inválido (usa YYYY-MM)") from exc


def _period_key(day: date) -> str:
    """Canonical period key for UI/API: MM-YYYY (same as issued Track)."""
    return f"{day.month:02d}-{day.year:04d}"


def _period_label(day: date) -> str:
    return f"{_MONTH_LABELS_ES[day.month]} {day.year}"


def _month_end(day: date) -> date:
    return date(day.year, day.month, monthrange(day.year, day.month)[1])


def _iter_months(start: date, end: date) -> list[date]:
    if end < start:
        start, end = end, start
    cursor = date(start.year, start.month, 1)
    last = date(end.year, end.month, 1)
    months: list[date] = []
    while cursor <= last:
        months.append(cursor)
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return months


def _issued_version_id(db: Session) -> int:
    version_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_ISSUED)
    if version_id is None:
        raise HTTPException(status_code=500, detail="Catálogo dte_versions incompleto")
    return int(version_id)


def _rows_from_code_totals(
    accounts: list[AccountingAccounts],
    by_code: dict[str, float],
    *,
    extra_by_account_id: dict[int, float] | None = None,
) -> list[EerrAccountRow]:
    extras = extra_by_account_id or {}
    return [
        EerrAccountRow(
            account_id=int(account.id),
            code=account.code or "",
            name=account.name or "",
            total=float(by_code.get(str(account.code or ""), 0.0))
            + float(extras.get(int(account.id), 0.0)),
            row_kind="account",
            category=str(account.category or ""),
        )
        for account in accounts
    ]


def _hr_amounts_by_account_id(db: Session, period_key: str) -> dict[int, float]:
    """Monthly Remuneraciones amounts keyed by accounting_account_id."""
    return {
        int(row.accounting_account_id): float(row.amount or 0)
        for row in db.query(HrPeriodAmounts)
        .filter(HrPeriodAmounts.period == period_key)
        .all()
    }


def _normalize_category_key(value: object) -> str:
    text = str(value or "").strip().lower()
    return (
        text.replace("ó", "o")
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ú", "u")
    )


def _expense_category_uses_net(category: object) -> bool:
    """Servicios / Mantenimiento / Materiales / Comisiones use líquido in egresos."""
    key = _normalize_category_key(category)
    if key.startswith("materiales"):
        return True
    return key in {
        "servicios",
        "mantenimiento",
        "mantencion",
        "comisiones",
    }


def _doc_liquid_amount(row: TaxDocuments) -> float:
    """Líquido = net + exempt; fall back to backing IVA out of total."""
    type_code = ""
    dte_type = getattr(row, "dte_type", None)
    if dte_type is not None:
        type_code = str(getattr(dte_type, "code", "") or getattr(dte_type, "name", "") or "")
    net, exempt, _tax = _split_cl_iva(
        float(row.total_amount or 0),
        doc_type=type_code,
        net_amount=float(row.net_amount or 0),
        exempt_amount=float(row.exempt_amount or 0),
        tax_amount=float(row.tax_amount or 0),
    )
    return float(net + exempt)


def _received_gross_and_net_by_account_id(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> dict[int, tuple[float, float]]:
    """Σ recibidas Imputada Pagada → account_id → (bruto, líquido)."""
    received_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_RECEIVED)
    paid_id = dte_catalog.paid_status_id(db)
    if received_id is None or paid_id is None:
        return {}
    rows = (
        db.query(TaxDocuments)
        .options(joinedload(TaxDocuments.dte_type))
        .filter(
            TaxDocuments.dte_version_id == int(received_id),
            TaxDocuments.status_id == int(paid_id),
            TaxDocuments.accounting_account_id.isnot(None),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .all()
    )
    totals: dict[int, tuple[float, float]] = {}
    for row in rows:
        if is_retired_manual_seed(
            identification_number=row.identification_number,
            folio=row.folio,
            source=row.source,
            raw_json=row.raw_json,
            pms_class=row.pms_class,
        ):
            continue
        account_id = int(row.accounting_account_id)
        gross = float(row.total_amount or 0)
        liquid = _doc_liquid_amount(row)
        type_code = ""
        if row.dte_type is not None:
            type_code = str(row.dte_type.code or "").strip()
        # Received credit notes reduce expenses in the hostel's favor.
        if type_code == dte_catalog.TYPE_CODE_CREDIT_NOTE and abs(gross) > 0.5:
            gross = -abs(gross)
            liquid = -abs(liquid)
        prev_gross, prev_liquid = totals.get(account_id, (0.0, 0.0))
        totals[account_id] = (prev_gross + gross, prev_liquid + liquid)
    return totals


def _received_totals_by_account_id(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> dict[int, float]:
    """Σ recibidas Imputada Pagada bruto by assigned accounting account."""
    paired = _received_gross_and_net_by_account_id(
        db, date_from=date_from, date_to=date_to
    )
    return {account_id: float(gross) for account_id, (gross, _net) in paired.items()}


def _expense_rows_for_period(
    db: Session,
    *,
    period_key: str,
    date_from: date,
    date_to: date,
    use_remote: bool = False,
) -> list[EerrAccountRow]:
    """
    Egresos for ROP: active gasto accounts (DB only).
    Remuneraciones ← hr_period_amounts (bruto = líquido) plus recibidas on the
    same account (e.g. Uniformes bought by invoice);
    OTA commissions ← commission_period_amounts (downloaded on Actualizar Recibidas);
    other categories ← recibidas Imputada Pagada.
    Servicios / Mantenimiento / Materiales / Comisiones expose bruto + líquido;
    Total egresos / ROP uses líquido for those + full Arriendos + Remuneraciones.
    """
    accounts = load_expense_accounts(db)
    if not accounts:
        return []
    hr_amounts = _hr_amounts_by_account_id(db, period_key)
    received_amounts = _received_gross_and_net_by_account_id(
        db, date_from=date_from, date_to=date_to
    )
    commission_amounts = load_commission_amounts_by_account_id(db, period_key)
    del use_remote  # income path is DB-only; param kept for call-site compatibility
    rows: list[EerrAccountRow] = []
    for account in accounts:
        category = str(account.category or "").strip()
        account_id = int(account.id)
        recv_gross, recv_liquid = received_amounts.get(account_id, (0.0, 0.0))
        if _normalize_category_key(category) == "remuneraciones":
            hr_amount = float(hr_amounts.get(account_id, 0.0))
            # Payroll from HR; invoice purchases under Remuneraciones (Uniformes, etc.).
            gross = hr_amount + float(recv_gross)
            liquid = hr_amount + float(recv_liquid)
        elif account_id in commission_amounts and abs(
            float(commission_amounts.get(account_id, 0.0))
        ) > 0.5:
            # Prefer downloaded FNS commissions; keep recibidas if higher.
            commission_gross = float(commission_amounts.get(account_id, 0.0))
            if abs(commission_gross) >= abs(float(recv_gross)):
                gross = commission_gross
                net, exempt, _tax = _split_cl_iva(commission_gross)
                liquid = float(net + exempt)
            else:
                gross = float(recv_gross)
                liquid = float(recv_liquid)
        else:
            gross = float(recv_gross)
            liquid = float(recv_liquid)
        if not _expense_category_uses_net(category):
            # Arriendos (and any other non-VAT egreso): egresos uses bruto.
            liquid = gross
        rows.append(
            EerrAccountRow(
                account_id=account_id,
                code=str(account.code or ""),
                name=str(account.name or ""),
                total=liquid,
                gross=gross,
                row_kind="expense",
                category=category,
            )
        )
    return rows


def _fixed_asset_rows_for_period(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> list[EerrAccountRow]:
    """Activo Fijo purchase accounts; always listed (amounts from recibidas when paid)."""
    accounts = load_fixed_asset_accounts(db)
    if not accounts:
        return []
    received_amounts = _received_gross_and_net_by_account_id(
        db, date_from=date_from, date_to=date_to
    )
    rows: list[EerrAccountRow] = []
    for account in accounts:
        account_id = int(account.id)
        gross, _liquid = received_amounts.get(account_id, (0.0, 0.0))
        rows.append(
            EerrAccountRow(
                account_id=account_id,
                code=str(account.code or ""),
                name=str(account.name or ""),
                # Single total (bruto); fixed assets are outside ROP egresos.
                total=float(gross),
                gross=float(gross),
                row_kind="fixed_asset",
                category=str(account.category or "Activo Fijo").strip() or "Activo Fijo",
            )
        )
    return rows


def _issued_doc_signed_amount(db: Session, *, type_id: int | None, amount: float) -> float:
    """Apply NC sign so credit notes reduce issued income totals."""
    value = float(amount or 0)
    if abs(value) <= 0.5:
        return 0.0
    credit_id = dte_catalog.type_id_by_code(db, dte_catalog.TYPE_CODE_CREDIT_NOTE)
    if credit_id is not None and type_id is not None and int(type_id) == int(credit_id):
        return -abs(value)
    return value


def _issued_totals_by_account_id(
    db: Session,
    *,
    date_from: date,
    date_to: date,
    exclude_invoice_types: bool = False,
) -> dict[int, float]:
    """
    Σ issued docs by assigned accounting account for the month.

    Only Imputada Pagada counts in EERR income (unpaid issued stay out).
    When exclude_invoice_types=True, skip 33/34/61 so EERR income rows use
    Cobros/Track lines and Facturado stays a separate KPI (no double count).
    """
    issued_id = _issued_version_id(db)
    paid_id = dte_catalog.paid_status_id(db)
    if issued_id is None or paid_id is None:
        return {}
    invoice_type_ids = set(_invoice_type_ids(db)) if exclude_invoice_types else set()
    rows = (
        db.query(
            TaxDocuments.accounting_account_id,
            TaxDocuments.dte_type_id,
            TaxDocuments.total_amount,
        )
        .filter(
            TaxDocuments.dte_version_id == issued_id,
            TaxDocuments.status_id == int(paid_id),
            TaxDocuments.accounting_account_id.isnot(None),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .all()
    )
    totals: dict[int, float] = {}
    for account_id, type_id, amount in rows:
        if account_id is None:
            continue
        if invoice_type_ids and type_id is not None and int(type_id) in invoice_type_ids:
            continue
        value = _issued_doc_signed_amount(db, type_id=type_id, amount=float(amount or 0))
        if abs(value) <= 0.5:
            continue
        key = int(account_id)
        totals[key] = float(totals.get(key, 0.0) + value)
    return totals


def _issued_payment_kpis_from_db(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> tuple[float, float, float]:
    """
    Emitido / Cobrado / Pendiente from issued Track in DB.

    Includes FNS Cobros and facturacion.cl invoices (same universe as income rows).
    Facturado remains an informational invoice-only KPI.
    """
    issued_id = _issued_version_id(db)
    if issued_id is None:
        return 0.0, 0.0, 0.0
    paid_id = dte_catalog.paid_status_id(db)
    rows = (
        db.query(
            TaxDocuments.dte_type_id,
            TaxDocuments.status_id,
            TaxDocuments.total_amount,
        )
        .filter(
            TaxDocuments.dte_version_id == int(issued_id),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .all()
    )
    sold = 0.0
    collected = 0.0
    pending = 0.0
    for type_id, status_id, amount in rows:
        value = _issued_doc_signed_amount(
            db, type_id=type_id, amount=float(amount or 0)
        )
        if abs(value) <= 0.5:
            continue
        sold += value
        if paid_id is not None and status_id is not None and int(status_id) == int(paid_id):
            collected += value
        else:
            pending += value
    return float(sold), float(collected), float(pending)


def _invoice_totals_by_account_id(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> dict[int, float]:
    """Σ facturas/NC emitidas (33/34/61) grouped by assigned accounting account."""
    issued_id = _issued_version_id(db)
    type_ids = _invoice_type_ids(db)
    if not type_ids:
        return {}
    rows = (
        db.query(
            TaxDocuments.accounting_account_id,
            TaxDocuments.dte_type_id,
            TaxDocuments.total_amount,
        )
        .filter(
            TaxDocuments.dte_version_id == issued_id,
            TaxDocuments.dte_type_id.in_(type_ids),
            TaxDocuments.accounting_account_id.isnot(None),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .all()
    )
    totals: dict[int, float] = {}
    for account_id, type_id, amount in rows:
        if account_id is None:
            continue
        value = _issued_doc_signed_amount(db, type_id=type_id, amount=float(amount or 0))
        if abs(value) <= 0.5:
            continue
        key = int(account_id)
        totals[key] = float(totals.get(key, 0.0) + value)
    return totals


def _unassigned_issued_total(
    db: Session,
    *,
    date_from: date,
    date_to: date,
    exclude_invoice_types: bool = False,
) -> float:
    """Σ issued docs still without accounting_account_id (NC negative)."""
    issued_id = _issued_version_id(db)
    paid_id = dte_catalog.paid_status_id(db)
    if issued_id is None or paid_id is None:
        return 0.0
    invoice_type_ids = set(_invoice_type_ids(db)) if exclude_invoice_types else set()
    rows = (
        db.query(TaxDocuments.dte_type_id, TaxDocuments.total_amount)
        .filter(
            TaxDocuments.dte_version_id == issued_id,
            TaxDocuments.status_id == int(paid_id),
            TaxDocuments.accounting_account_id.is_(None),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .all()
    )
    total = 0.0
    for type_id, amount in rows:
        if invoice_type_ids and type_id is not None and int(type_id) in invoice_type_ids:
            continue
        total += _issued_doc_signed_amount(db, type_id=type_id, amount=float(amount or 0))
    return float(total)


def _income_rows_from_issued(
    accounts: list[AccountingAccounts],
    issued_by_account_id: dict[int, float],
    *,
    unassigned_total: float = 0.0,
) -> list[EerrAccountRow]:
    """Build income rows from issued assigned totals (mirror of received expenses)."""
    rows: list[EerrAccountRow] = [
        EerrAccountRow(
            account_id=int(account.id),
            code=str(account.code or ""),
            name=str(account.name or ""),
            total=float(issued_by_account_id.get(int(account.id), 0.0)),
            row_kind="account",
            category=str(account.category or ""),
        )
        for account in accounts
    ]
    if abs(unassigned_total) > 0.5:
        rows.append(
            EerrAccountRow(
                account_id=None,
                code="",
                name="Emitidas sin clasificar",
                total=float(unassigned_total),
                row_kind="unclassified",
            )
        )
    return rows


def _tax_document_code_totals(
    db: Session,
    *,
    date_from: date,
    date_to: date,
) -> dict[str, float]:
    """Fallback: sum issued document totals by accounting account code."""
    issued_id = _issued_version_id(db)
    sums = (
        db.query(
            AccountingAccounts.code,
            func.coalesce(func.sum(TaxDocuments.total_amount), 0.0),
        )
        .join(
            AccountingAccounts,
            AccountingAccounts.id == TaxDocuments.accounting_account_id,
        )
        .filter(
            TaxDocuments.dte_version_id == issued_id,
            TaxDocuments.accounting_account_id.isnot(None),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
        .group_by(AccountingAccounts.code)
        .all()
    )
    return {str(code or ""): float(total or 0) for code, total in sums if code}


def _invoice_type_ids(db: Session) -> list[int]:
    ids: list[int] = []
    for code in (
        dte_catalog.TYPE_CODE_INVOICE,
        dte_catalog.TYPE_CODE_EXEMPT_INVOICE,
        dte_catalog.TYPE_CODE_CREDIT_NOTE,
    ):
        type_id = dte_catalog.type_id_by_code(db, code)
        if type_id is not None:
            ids.append(int(type_id))
    return ids


def _customer_names_for(db: Session, identification_numbers: list[str]) -> dict[str, str]:
    ids = sorted({str(x or "").strip() for x in identification_numbers if str(x or "").strip()})
    if not ids:
        return {}
    rows = (
        db.query(Customers)
        .filter(Customers.identification_number.in_(ids))
        .all()
    )
    return {
        str(row.identification_number or ""): str(row.company_name or "")
        for row in rows
    }


def _supplier_names_for(db: Session, identification_numbers: list[str]) -> dict[str, str]:
    ids = sorted({str(x or "").strip() for x in identification_numbers if str(x or "").strip()})
    if not ids:
        return {}
    rows = (
        db.query(Suppliers)
        .filter(Suppliers.identification_number.in_(ids))
        .all()
    )
    return {
        str(row.identification_number or ""): str(row.company_name or "")
        for row in rows
    }


def _received_tax_document_lines(
    db: Session,
    *,
    date_from: date,
    date_to: date,
    account_id: int | None = None,
) -> list[dict]:
    """Detail lines from received tax_documents Imputada Pagada for an expense account."""
    received_id = dte_catalog.version_id_by_code(db, dte_catalog.VERSION_CODE_RECEIVED)
    paid_id = dte_catalog.paid_status_id(db)
    if received_id is None or paid_id is None:
        return []
    query = (
        db.query(TaxDocuments)
        .options(joinedload(TaxDocuments.dte_type))
        .filter(
            TaxDocuments.dte_version_id == int(received_id),
            TaxDocuments.status_id == int(paid_id),
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
    )
    if account_id is not None:
        query = query.filter(TaxDocuments.accounting_account_id == int(account_id))

    rows = query.order_by(TaxDocuments.issued_at.asc(), TaxDocuments.id.asc()).all()
    names = _supplier_names_for(db, [row.identification_number for row in rows])
    lines: list[dict] = []
    for row in rows:
        if is_retired_manual_seed(
            identification_number=row.identification_number,
            folio=row.folio,
            source=row.source,
            raw_json=row.raw_json,
            pms_class=row.pms_class,
        ):
            continue
        amount = float(row.total_amount or 0)
        if abs(amount) <= 0.5:
            continue
        type_code = ""
        type_name = ""
        if row.dte_type is not None:
            type_code = str(row.dte_type.code or "").strip()
            type_name = str(row.dte_type.name or type_code).strip()
        if type_code == dte_catalog.TYPE_CODE_CREDIT_NOTE:
            amount = -abs(amount)
        folio = str(row.folio or "").strip()
        lines.append(
            {
                "issued_at": row.issued_at.isoformat() if row.issued_at else None,
                "folio": folio[:40],
                "doc_type": type_name or "DTE",
                "company_name": names.get(str(row.identification_number or ""), "")[:220],
                "locator": str(row.pms_ref or "")[:120],
                "concept": type_name or "Documento tributario",
                "amount": amount,
                "tax_document_id": int(row.id),
                "has_pdf": bool(_has_pdf(row)),
            }
        )
    return lines


def _issued_tax_document_lines(
    db: Session,
    *,
    date_from: date,
    date_to: date,
    account_id: int | None = None,
    invoice_only: bool = False,
    unassigned_only: bool = False,
    exclude_invoice_types: bool = False,
    paid_only: bool = False,
) -> list[dict]:
    """Detail lines from issued tax_documents (includes facturas from facturacion.cl)."""
    issued_id = _issued_version_id(db)
    query = (
        db.query(TaxDocuments)
        .options(joinedload(TaxDocuments.dte_type))
        .filter(
            TaxDocuments.dte_version_id == issued_id,
            TaxDocuments.issued_at.isnot(None),
            TaxDocuments.issued_at >= date_from,
            TaxDocuments.issued_at <= date_to,
        )
    )
    if paid_only:
        paid_id = dte_catalog.paid_status_id(db)
        if paid_id is None:
            return []
        query = query.filter(TaxDocuments.status_id == int(paid_id))
    if unassigned_only:
        query = query.filter(TaxDocuments.accounting_account_id.is_(None))
    elif account_id is not None:
        query = query.filter(TaxDocuments.accounting_account_id == int(account_id))
    if invoice_only:
        type_ids = _invoice_type_ids(db)
        if not type_ids:
            return []
        query = query.filter(TaxDocuments.dte_type_id.in_(type_ids))
    elif exclude_invoice_types:
        invoice_type_ids = _invoice_type_ids(db)
        if invoice_type_ids:
            query = query.filter(
                or_(
                    TaxDocuments.dte_type_id.is_(None),
                    TaxDocuments.dte_type_id.notin_(invoice_type_ids),
                )
            )

    rows = query.order_by(TaxDocuments.issued_at.asc(), TaxDocuments.id.asc()).all()
    names = _customer_names_for(db, [row.identification_number for row in rows])
    lines: list[dict] = []
    for row in rows:
        amount = float(row.total_amount or 0)
        if abs(amount) <= 0.5:
            continue
        type_code = ""
        type_name = ""
        if row.dte_type is not None:
            type_code = str(row.dte_type.code or "").strip()
            type_name = str(row.dte_type.name or type_code).strip()
        # Portal/FNS often store NC (61) as positive; Facturado must net them out.
        if type_code == dte_catalog.TYPE_CODE_CREDIT_NOTE:
            amount = -abs(amount)
        folio = str(row.folio or "").strip()
        lines.append(
            {
                "issued_at": row.issued_at.isoformat() if row.issued_at else None,
                "folio": folio[:40],
                "doc_type": type_name or "DTE",
                "company_name": names.get(str(row.identification_number or ""), "")[:220],
                "locator": str(row.pms_ref or "")[:120],
                "concept": type_name or "Documento tributario",
                "amount": amount,
                "tax_document_id": int(row.id),
                "has_pdf": bool(_has_pdf(row)),
            }
        )
    return lines


def _merge_detail_lines(
    primary: list[dict],
    extra: list[dict],
) -> list[dict]:
    """Append extra lines; skip extras whose folio already appears in primary."""
    seen_folios: set[str] = set()
    merged: list[dict] = []
    for item in primary:
        folio = re.sub(r"\s+", "", str(item.get("folio") or ""))
        if folio:
            seen_folios.add(folio)
        merged.append(item)
    for item in extra:
        folio = re.sub(r"\s+", "", str(item.get("folio") or ""))
        if folio and folio in seen_folios:
            continue
        if folio:
            seen_folios.add(folio)
        merged.append(item)
    return merged


def _fetch_extranet_month(date_from: date, date_to: date, *, accounts: list) -> dict:
    client = TaxDocumentsFetchClient()
    return client.fetch_income_by_account(date_from, date_to, accounts=accounts)


def _build_eerr_report_for_month(
    db: Session,
    month_start: date,
    *,
    use_remote: bool = False,
) -> EerrReportOut:
    """
    Same rules as monthly EERR for one month (income + expenses + result).
    Always prefers DB (issued/received/HR). use_remote is kept for rare
    diagnostics and must stay False in the admin EERR endpoints.
    Caller should run CoA / mapping / manual boleta ensures once per request.
    """
    today = date.today()
    month_finish = (
        min(_month_end(month_start), today)
        if (month_start.year == today.year and month_start.month == today.month)
        else _month_end(month_start)
    )
    accounts = load_income_accounts(db)

    source = "tax_documents_issued" if use_remote else "tax_documents_issued_local"
    # Income / Emitido = FNS Cobros + facturacion.cl invoices (portal → Hospedaje).
    issued_by_account = _issued_totals_by_account_id(
        db,
        date_from=month_start,
        date_to=month_finish,
        exclude_invoice_types=False,
    )
    unassigned_total = _unassigned_issued_total(
        db,
        date_from=month_start,
        date_to=month_finish,
        exclude_invoice_types=False,
    )
    rows = _income_rows_from_issued(
        accounts,
        issued_by_account,
        unassigned_total=unassigned_total,
    )
    classified_total = float(sum(float(row.total or 0) for row in rows))
    concepts_total = float(sum(float(v or 0) for v in issued_by_account.values()))
    unclassified_collections = float(unassigned_total)
    pending_sales = 0.0
    # KPIs from issued Track in DB — same universe as income account rows.
    sold, collected, pending = _issued_payment_kpis_from_db(
        db, date_from=month_start, date_to=month_finish
    )
    if abs(sold) <= 0.5:
        sold = float(classified_total)
    # Bruto / Emitido = Cobros + portal invoices on income accounts.
    grand_total = float(classified_total)
    if abs(sold - classified_total) > 0.5:
        sold = float(classified_total)

    invoice_by_account = _invoice_totals_by_account_id(
        db, date_from=month_start, date_to=month_finish
    )
    invoiced = float(sum(invoice_by_account.values()))
    unassigned_invoice_lines = _issued_tax_document_lines(
        db,
        date_from=month_start,
        date_to=month_finish,
        invoice_only=True,
        unassigned_only=True,
    )
    invoiced += float(
        sum(float(item.get("amount") or 0) for item in unassigned_invoice_lines)
    )

    grand_net, _grand_exempt, grand_tax = _split_cl_iva(grand_total)
    period_key = _period_key(month_start)
    expense_rows = _expense_rows_for_period(
        db,
        period_key=period_key,
        date_from=month_start,
        date_to=month_finish,
        use_remote=use_remote,
    )
    expenses_total = float(sum(float(row.total or 0) for row in expense_rows))
    result_total = float(grand_net - expenses_total)
    fixed_asset_rows = _fixed_asset_rows_for_period(
        db,
        date_from=month_start,
        date_to=month_finish,
    )
    return EerrReportOut(
        period=period_key,
        section_title="Ingresos",
        rows=rows,
        grand_total=grand_total,
        grand_net=grand_net,
        grand_tax=grand_tax,
        expense_section_title="Egresos",
        expense_rows=expense_rows,
        expenses_total=expenses_total,
        result_section_title="ROP (Resultado Operacional)",
        result_total=result_total,
        fixed_asset_section_title="Activos fijos",
        fixed_asset_rows=fixed_asset_rows,
        sold=sold,
        collected=collected,
        pending=pending,
        invoiced=invoiced,
        concepts_total=concepts_total,
        pending_sales=pending_sales,
        unclassified_collections=unclassified_collections,
        source=source,
    )


def _consolidated_row_key(row: EerrAccountRow) -> tuple:
    kind = str(row.row_kind or "account")
    account_id = int(row.account_id) if row.account_id is not None else None
    code = str(row.code or "").strip()
    name = str(row.name or "").strip().lower()
    return (kind, account_id, code, name)


def _pivot_eerr_rows(
    period_keys: list[str],
    monthly_reports: dict[str, EerrReportOut],
    *,
    expense: bool = False,
    fixed_asset: bool = False,
) -> list[EerrConsolidatedRow]:
    """Pivot monthly EERR account rows into consolidated amount columns."""
    buckets: dict[tuple, EerrConsolidatedRow] = {}
    order: list[tuple] = []
    default_kind = (
        "fixed_asset" if fixed_asset else ("expense" if expense else "account")
    )
    for key in period_keys:
        report = monthly_reports.get(key)
        if report is None:
            continue
        if fixed_asset:
            source_rows = report.fixed_asset_rows
        elif expense:
            source_rows = report.expense_rows
        else:
            source_rows = report.rows
        for row in source_rows:
            identity = _consolidated_row_key(row)
            amount = float(row.total or 0)
            gross_amount = float(getattr(row, "gross", 0) or 0) or amount
            existing = buckets.get(identity)
            if existing is None:
                amounts = {period: 0.0 for period in period_keys}
                amounts[key] = amount
                gross_amounts = {period: 0.0 for period in period_keys}
                gross_amounts[key] = gross_amount
                existing = EerrConsolidatedRow(
                    account_id=row.account_id,
                    code=str(row.code or ""),
                    name=str(row.name or ""),
                    amounts=amounts,
                    total=amount,
                    gross_amounts=gross_amounts,
                    gross=gross_amount,
                    row_kind=str(row.row_kind or default_kind),
                    category=str(row.category or ""),
                )
                buckets[identity] = existing
                order.append(identity)
                continue
            existing.amounts[key] = float(existing.amounts.get(key, 0.0) + amount)
            existing.total = float(existing.total or 0) + amount
            existing.gross_amounts[key] = float(
                existing.gross_amounts.get(key, 0.0) + gross_amount
            )
            existing.gross = float(existing.gross or 0) + gross_amount
            if not existing.category and row.category:
                existing.category = str(row.category or "")
    rows: list[EerrConsolidatedRow] = []
    for identity in order:
        row = buckets[identity]
        total = abs(float(row.total or 0))
        if total > 0.5:
            rows.append(row)
            continue
        # Keep income chart rows, Comisiones and Mantenimiento at $0.
        kind = str(row.row_kind or default_kind)
        category = (
            str(row.category or "")
            .strip()
            .lower()
            .replace("ó", "o")
            .replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ú", "u")
        )
        name = (
            str(row.name or "")
            .strip()
            .lower()
            .replace("ó", "o")
            .replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ú", "u")
        )
        if fixed_asset or kind == "fixed_asset":
            rows.append(row)
        elif not expense and kind == "account":
            rows.append(row)
        elif expense and (
            category
            in {
                "comisiones",
                "mantenimiento",
                "mantencion",
                "servicios",
                "arriendos",
                "remuneraciones",
            }
            or category.startswith("materiales")
            or name in {"luz", "agua"}
        ):
            rows.append(row)
    return rows


@router.get("/eerr", response_model=EerrReportOut)
def get_eerr_report(
    period: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> EerrReportOut:
    """
    Income statement for one month (DB only).

    Income ← issued tax documents by account.
    Expenses ← received docs + HR amounts + commission_period_amounts.
    """
    month_start = _parse_period(period)
    # Read path only: seeding / CoA sync / paid cutoff belong to Actualizar or startup seed.
    # Running them on every EERR GET made Pagos / Recibidas / Emitidas / EERR feel stuck.
    from app.api.tax_documents import prepare_credit_notes_for_reports

    prepare_credit_notes_for_reports(db)
    report = _remap_report_categories(
        db, _build_eerr_report_for_month(db, month_start, use_remote=False)
    )
    # Cache for consolidated (also DB-only).
    try:
        save_eerr_month_snapshot(db, report)
    except Exception as exc:
        logger.warning("EERR snapshot save failed for %s: %s", report.period, exc)
    return report


@router.get("/eerr/detail", response_model=EerrDetailOut)
def get_eerr_detail(
    period: str | None = None,
    row_kind: str = "account",
    account_id: int | None = None,
    account_code: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> EerrDetailOut:
    """Drill-down lines for an EERR account or remainder row."""
    month_start = _parse_period(period)
    from app.api.tax_documents import prepare_credit_notes_for_reports

    prepare_credit_notes_for_reports(db)
    today = date.today()
    month_finish = min(_month_end(month_start), today) if (
        month_start.year == today.year and month_start.month == today.month
    ) else _month_end(month_start)

    income_accounts = load_income_accounts(db)
    expense_accounts = load_expense_accounts(db)
    fixed_asset_accounts = load_fixed_asset_accounts(db)
    kind = str(row_kind or "account").strip().lower()
    code = str(account_code or "").strip()
    account_name = ""
    resolved_id = account_id
    expense_category = ""

    if kind == "account":
        account = None
        if account_id is not None:
            account = next(
                (row for row in income_accounts if int(row.id) == int(account_id)),
                None,
            )
        if account is None and code:
            account = next(
                (row for row in income_accounts if str(row.code or "") == code),
                None,
            )
        if account is None:
            raise HTTPException(status_code=404, detail="Cuenta contable no encontrada")
        code = str(account.code or "")
        account_name = str(account.name or "")
        resolved_id = int(account.id)
        title = f"{code} · {account_name}".strip(" ·")
    elif kind == "expense":
        account = None
        if account_id is not None:
            account = next(
                (row for row in expense_accounts if int(row.id) == int(account_id)),
                None,
            )
        if account is None and code:
            account = next(
                (row for row in expense_accounts if str(row.code or "") == code),
                None,
            )
        if account is None:
            raise HTTPException(status_code=404, detail="Cuenta de egreso no encontrada")
        code = str(account.code or "")
        account_name = str(account.name or "")
        resolved_id = int(account.id)
        expense_category = str(account.category or "").strip()
        title = f"{code} · {account_name}".strip(" ·")
    elif kind in {"fixed_asset", "activo_fijo", "fixed-asset"}:
        kind = "fixed_asset"
        account = None
        if account_id is not None:
            account = next(
                (
                    row
                    for row in fixed_asset_accounts
                    if int(row.id) == int(account_id)
                ),
                None,
            )
        if account is None and code:
            account = next(
                (
                    row
                    for row in fixed_asset_accounts
                    if str(row.code or "") == code
                ),
                None,
            )
        if account is None:
            raise HTTPException(
                status_code=404, detail="Cuenta de activo fijo no encontrada"
            )
        code = str(account.code or "")
        account_name = str(account.name or "")
        resolved_id = int(account.id)
        title = f"{code} · {account_name}".strip(" ·")
    elif kind == "pending":
        title = "Pendiente por cobrar"
    elif kind == "collected":
        title = "Cobrado"
    elif kind == "unclassified":
        title = "Otros"
    elif kind in {"invoiced", "facturado"}:
        kind = "invoiced"
        title = "Facturado"
    else:
        raise HTTPException(status_code=400, detail="row_kind inválido")

    raw_lines: list[dict] = []
    if kind == "expense":
        cat_norm = (
            expense_category.lower()
            .replace("ó", "o")
            .replace("í", "i")
        )
        if expense_category.lower() == "remuneraciones" and resolved_id is not None:
            hr_amount = float(
                _hr_amounts_by_account_id(db, _period_key(month_start)).get(
                    int(resolved_id), 0.0
                )
            )
            raw_lines = []
            if abs(hr_amount) > 0.5:
                raw_lines.append(
                    {
                        "issued_at": None,
                        "folio": "",
                        "doc_type": "RRHH",
                        "company_name": "",
                        "locator": "",
                        "concept": "Remuneraciones del periodo",
                        "amount": hr_amount,
                    }
                )
            raw_lines.extend(
                _received_tax_document_lines(
                    db,
                    date_from=month_start,
                    date_to=month_finish,
                    account_id=int(resolved_id),
                )
            )
        elif "comision" in cat_norm and resolved_id is not None:
            # Downloaded FNS commissions (Actualizar Recibidas) — DB only.
            raw_lines = load_commission_detail_lines(
                db,
                period_key=_period_key(month_start),
                account_id=int(resolved_id),
            )
            if not raw_lines:
                raw_lines = _received_tax_document_lines(
                    db,
                    date_from=month_start,
                    date_to=month_finish,
                    account_id=int(resolved_id),
                )
        else:
            raw_lines = _received_tax_document_lines(
                db,
                date_from=month_start,
                date_to=month_finish,
                account_id=int(resolved_id) if resolved_id is not None else None,
            )
    elif kind == "fixed_asset":
        raw_lines = _received_tax_document_lines(
            db,
            date_from=month_start,
            date_to=month_finish,
            account_id=int(resolved_id) if resolved_id is not None else None,
        )
    elif kind == "invoiced":
        raw_lines = _issued_tax_document_lines(
            db,
            date_from=month_start,
            date_to=month_finish,
            invoice_only=True,
        )
    elif kind == "account":
        # Same scope as EERR income rows (Cobros + facturacion.cl invoices).
        raw_lines = _issued_tax_document_lines(
            db,
            date_from=month_start,
            date_to=month_finish,
            account_id=int(resolved_id) if resolved_id is not None else None,
            invoice_only=False,
            exclude_invoice_types=False,
            paid_only=True,
        )
    elif kind == "unclassified":
        raw_lines = _issued_tax_document_lines(
            db,
            date_from=month_start,
            date_to=month_finish,
            invoice_only=False,
            unassigned_only=True,
            exclude_invoice_types=False,
            paid_only=True,
        )
    elif kind in {"pending", "collected"}:
        # DB only — Cobros + portal invoices.
        raw_lines = _issued_tax_document_lines(
            db,
            date_from=month_start,
            date_to=month_finish,
            account_id=int(resolved_id) if resolved_id is not None else None,
            invoice_only=False,
            exclude_invoice_types=False,
        )
    else:
        raw_lines = []

    lines = [EerrDetailLine.model_validate(item) for item in raw_lines]
    total = float(sum(float(item.amount or 0) for item in lines))
    return EerrDetailOut(
        period=_period_key(month_start),
        row_kind=kind,
        account_id=resolved_id,
        account_code=code,
        account_name=account_name,
        title=title,
        total=total,
        lines=lines,
    )


def _is_official_eerr_snapshot(report: EerrReportOut | None) -> bool:
    """Snapshots saved by opening monthly EERR (DB build)."""
    if report is None:
        return False
    source = str(report.source or "").strip().lower()
    return source in {"tax_documents_issued", "tax_documents_issued_local"}


def _remap_report_categories(db: Session, report: EerrReportOut) -> EerrReportOut:
    """Refresh row categories from live CoA (e.g. Comisiones vs Servicios)."""
    category_by_code: dict[str, str] = {}
    for account in (
        list(load_expense_accounts(db))
        + list(load_income_accounts(db))
        + list(load_fixed_asset_accounts(db))
    ):
        code = str(account.code or "").strip()
        category = str(account.category or "").strip()
        if code and category:
            category_by_code[code] = category

    def _apply(rows: list[EerrAccountRow]) -> None:
        for row in rows:
            code = str(row.code or "").strip()
            if code and code in category_by_code:
                row.category = category_by_code[code]
                continue
            name = str(row.name or "").casefold()
            if row.row_kind == "expense" and "comision" in name.replace("ó", "o"):
                row.category = "Comisiones"

    _apply(list(report.rows or []))
    _apply(list(report.expense_rows or []))
    _apply(list(report.fixed_asset_rows or []))
    return report


@router.get("/eerr/consolidated", response_model=EerrConsolidatedOut)
def get_eerr_consolidated(
    from_period: str | None = None,
    to_period: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> EerrConsolidatedOut:
    """
    Consolidated EERR without calling FNS.
    Official months = snapshot saved when opening monthly EERR.
    Other months = ephemeral local DB build (not persisted, so EERR can replace them).
    """
    today = date.today()
    default_to = date(today.year, today.month, 1)
    default_from = date(today.year, 1, 1)

    start = _parse_period(from_period, fallback=default_from)
    end = _parse_period(to_period, fallback=default_to)
    if end < start:
        start, end = end, start

    months = _iter_months(start, end)
    period_keys = [_period_key(month) for month in months]
    period_labels = [_period_label(month) for month in months]

    # Read path only — heavy ensure_* / seed calls run on Actualizar, not every consolidated GET.
    from app.api.tax_documents import prepare_credit_notes_for_reports

    prepare_credit_notes_for_reports(db)

    cached = load_eerr_month_snapshots(db, period_keys)
    monthly_reports: dict[str, EerrReportOut] = {}
    cached_periods: list[str] = []
    missing_periods: list[str] = []

    for month in months:
        key = _period_key(month)
        snapshot = cached.get(key)
        if _is_official_eerr_snapshot(snapshot):
            monthly_reports[key] = _remap_report_categories(db, snapshot)
            cached_periods.append(key)
        else:
            # Provisional local numbers only — do not persist (avoids diverging from EERR).
            report = _build_eerr_report_for_month(db, month, use_remote=False)
            monthly_reports[key] = _remap_report_categories(db, report)
            missing_periods.append(key)
        # Keep egresos / ROP aligned with monthly EERR (bruto + líquido), even if
        # the official income snapshot was saved before that change.
        live_expenses = _expense_rows_for_period(
            db,
            period_key=key,
            date_from=month,
            date_to=_month_end(month),
            use_remote=False,
        )
        expenses_total = float(sum(float(row.total or 0) for row in live_expenses))
        monthly_reports[key].expense_rows = live_expenses
        monthly_reports[key].expense_section_title = "Egresos"
        monthly_reports[key].expenses_total = expenses_total
        monthly_reports[key].result_section_title = "ROP (Resultado Operacional)"
        monthly_reports[key].result_total = float(
            float(monthly_reports[key].grand_net or 0) - expenses_total
        )
        # Older snapshots may lack fixed-asset rows; always refresh from live CoA.
        live_fixed = _fixed_asset_rows_for_period(
            db,
            date_from=month,
            date_to=_month_end(month),
        )
        monthly_reports[key].fixed_asset_rows = live_fixed
        monthly_reports[key].fixed_asset_section_title = "Activos fijos"

    rows = _pivot_eerr_rows(period_keys, monthly_reports, expense=False)
    expense_rows = _pivot_eerr_rows(period_keys, monthly_reports, expense=True)
    fixed_asset_rows = _pivot_eerr_rows(
        period_keys, monthly_reports, fixed_asset=True
    )

    column_totals = {
        key: float(monthly_reports[key].grand_total) for key in period_keys
    }
    column_net_totals = {
        key: float(monthly_reports[key].grand_net) for key in period_keys
    }
    column_tax_totals = {
        key: float(monthly_reports[key].grand_tax) for key in period_keys
    }
    column_expense_totals = {
        key: float(monthly_reports[key].expenses_total) for key in period_keys
    }
    column_expense_gross_totals = {
        key: float(
            sum(float(getattr(row, "gross", 0) or row.total or 0) for row in monthly_reports[key].expense_rows)
        )
        for key in period_keys
    }
    column_result_totals = {
        key: float(monthly_reports[key].result_total) for key in period_keys
    }

    return EerrConsolidatedOut(
        from_period=_period_key(start),
        to_period=_period_key(end),
        periods=period_keys,
        period_labels=period_labels,
        section_title="Ingresos",
        rows=rows,
        column_totals=column_totals,
        column_net_totals=column_net_totals,
        column_tax_totals=column_tax_totals,
        grand_total=float(sum(column_totals.values())),
        grand_net=float(sum(column_net_totals.values())),
        grand_tax=float(sum(column_tax_totals.values())),
        expense_section_title="Egresos",
        expense_rows=expense_rows,
        column_expense_totals=column_expense_totals,
        column_expense_gross_totals=column_expense_gross_totals,
        expenses_total=float(sum(column_expense_totals.values())),
        expenses_gross_total=float(sum(column_expense_gross_totals.values())),
        result_section_title="ROP (Resultado Operacional)",
        column_result_totals=column_result_totals,
        result_total=float(sum(column_result_totals.values())),
        fixed_asset_section_title="Activos fijos",
        fixed_asset_rows=fixed_asset_rows,
        cached_periods=cached_periods,
        missing_periods=missing_periods,
        source="eerr_month_snapshots",
    )


def _occupancy_out(payload: dict) -> OccupancyReportOut:
    return OccupancyReportOut(
        period=str(payload.get("period") or ""),
        day=payload.get("day"),
        room_type=payload.get("room_type"),
        available_room_types=list(payload.get("available_room_types") or []),
        total_rooms=payload.get("total_rooms"),
        month_avg_occupancy_pct=payload.get("month_avg_occupancy_pct"),
        days=[OccupancyDayRow.model_validate(row) for row in payload.get("days") or []],
        room_types=[
            OccupancyRoomTypeRow.model_validate(row)
            for row in payload.get("room_types") or []
        ],
        refreshed_at=payload.get("refreshed_at"),
        has_data=bool(payload.get("has_data")),
        source=str(payload.get("source") or "occupancy_stats_db"),
    )


@router.get("/occupancy", response_model=OccupancyReportOut)
def get_occupancy_report(
    period: str | None = None,
    day: int | None = None,
    room_type: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> OccupancyReportOut:
    """
    Occupancy from local DB cache.

    period=YYYY-MM, optional day=1..31, optional room_type filter.
    Use POST /reports/occupancy/refresh to pull FNS into the DB.
    """
    month_start = _parse_period(period)
    try:
        payload = load_occupancy_report(
            db,
            period_year=month_start.year,
            period_month=month_start.month,
            day=day,
            room_type=room_type,
        )
    except ExtranetWebError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _occupancy_out(payload)


@router.get("/occupancy/room-types", response_model=OccupancyRoomTypesByMonthOut)
def get_occupancy_room_types_by_month(
    from_period: str | None = None,
    to_period: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> OccupancyRoomTypesByMonthOut:
    """Room-type occupancy % by month from local DB (most used first)."""
    today = date.today()
    default_to = f"{today.year:04d}-{today.month:02d}"
    default_from = f"{today.year:04d}-01"
    start = str(from_period or default_from).strip() or default_from
    end = str(to_period or default_to).strip() or default_to
    try:
        payload = load_occupancy_room_types_by_month(
            db,
            from_period=start,
            to_period=end,
        )
    except ExtranetWebError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return OccupancyRoomTypesByMonthOut(
        from_period=str(payload.get("from_period") or start),
        to_period=str(payload.get("to_period") or end),
        periods=list(payload.get("periods") or []),
        period_labels=list(payload.get("period_labels") or []),
        rows=[
            OccupancyRoomTypeMonthRow.model_validate(row)
            for row in payload.get("rows") or []
        ],
        has_data=bool(payload.get("has_data")),
        source=str(payload.get("source") or "occupancy_stats_db"),
    )


@router.post("/occupancy/refresh", response_model=OccupancyReportOut)
def refresh_occupancy_report(
    period: str | None = None,
    day: int | None = None,
    room_type: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> OccupancyReportOut:
    """Pull FNS Informes occupancy for the month into local DB, then return the report."""
    month_start = _parse_period(period)
    try:
        refresh_occupancy_period(
            db,
            period_year=month_start.year,
            period_month=month_start.month,
        )
        payload = load_occupancy_report(
            db,
            period_year=month_start.year,
            period_month=month_start.month,
            day=day,
            room_type=room_type,
        )
    except ExtranetWebError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("Occupancy refresh failed")
        raise HTTPException(
            status_code=502,
            detail="No se pudo actualizar ocupación desde FNS Informes.",
        ) from exc
    return _occupancy_out(payload)


@router.get("/received-documents", response_model=ReceivedDocumentReportOut)
def received_documents_report(
    supplier: str = "",
    document_kind: str = "all",
    from_date: str | None = None,
    to_date: str | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(get_current_user),
) -> ReceivedDocumentReportOut:
    from app.services.received_document_report import list_received_document_report

    try:
        payload = list_received_document_report(
            db,
            supplier=supplier,
            document_kind=document_kind,
            from_date=from_date,
            to_date=to_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ReceivedDocumentReportOut.model_validate(payload)


def require_administrator(
    user: Users = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Users:
    loaded = (
        db.query(Users)
        .options(joinedload(Users.role))
        .filter(Users.id == user.id)
        .first()
    ) or user
    role_name = str(getattr(getattr(loaded, "role", None), "name", "") or "").strip()
    allowed_role_names = {
        str(settings.admin_role_name or "").strip(),
        "Administrador",
    }
    allowed_role_names.discard("")
    if role_name not in allowed_role_names:
        raise HTTPException(status_code=403, detail="No autorizado")
    return loaded


@router.get("/linen-inventory", response_model=LinenInventoryReportOut)
def linen_inventory_report(
    counted_on: date | None = None,
    from_counted_on: date | None = None,
    to_counted_on: date | None = None,
    db: Session = Depends(get_db),
    _: Users = Depends(require_administrator),
) -> LinenInventoryReportOut:
    return build_linen_inventory_report(
        db,
        counted_on=counted_on,
        from_counted_on=from_counted_on,
        to_counted_on=to_counted_on,
    )
