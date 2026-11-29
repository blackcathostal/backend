"""Download FNS OTA commissions into commission_period_amounts (DB)."""

from __future__ import annotations

import logging
from calendar import monthrange
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.models.commission_period_amounts import CommissionPeriodAmounts
from app.services.accounting_concept_map import (
    account_code_for_concept,
    ensure_concept_labels_from_coa,
    load_expense_accounts,
)
from app.services.extranet_web_client import ExtranetWebError
from app.services.tax_documents_fetch import TaxDocumentsFetchClient

logger = logging.getLogger(__name__)


def _period_key(day: date) -> str:
    return f"{day.month:02d}-{day.year:04d}"


def _month_end(day: date) -> date:
    return date(day.year, day.month, monthrange(day.year, day.month)[1])


def _iter_month_starts(date_from: date, date_to: date) -> list[date]:
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    cursor = date(date_from.year, date_from.month, 1)
    last = date(date_to.year, date_to.month, 1)
    months: list[date] = []
    while cursor <= last:
        months.append(cursor)
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return months


def scrape_commission_fee_rows(
    date_from: date,
    date_to: date,
) -> tuple[list[dict[str, Any]], list[str], str]:
    """
    Blocking FNS Informes/Comisiones scrape for each month in range.

    Returns (rows, scraped_periods, warning). Each row:
      {period, accounting_account_id, channel, amount}
    scraped_periods = months that FNS answered (even if fee totals were 0).
    Loads expense accounts via a short-lived DB session for concept mapping.
    """
    from app.core.database import SessionLocal

    db = SessionLocal()
    try:
        ensure_concept_labels_from_coa(db)
        accounts = load_expense_accounts(db)
    finally:
        db.close()

    if not accounts:
        return [], [], "Sin cuentas de egreso para mapear comisiones FNS."

    code_to_id = {
        str(account.code or "").strip(): int(account.id)
        for account in accounts
        if str(account.code or "").strip()
    }

    rows: list[dict[str, Any]] = []
    scraped_periods: list[str] = []
    errors: list[str] = []
    unmapped: set[str] = set()

    with TaxDocumentsFetchClient() as client:
        for month_start in _iter_month_starts(date_from, date_to):
            month_finish = _month_end(month_start)
            period = _period_key(month_start)
            try:
                by_channel = client.fetch_commission_fees_by_channel(
                    month_start, month_finish
                )
            except ExtranetWebError as exc:
                logger.warning(
                    "FNS commissions scrape failed for %s: %s", period, exc
                )
                errors.append(f"{period}: {exc}")
                continue
            scraped_periods.append(period)
            for channel, fee in (by_channel or {}).items():
                amount = int(round(float(fee or 0)))
                if abs(amount) <= 0:
                    continue
                label = str(channel or "").strip()
                if not label:
                    continue
                code = account_code_for_concept(
                    label, accounts, allow_catch_all=False
                )
                if not code:
                    unmapped.add(label)
                    continue
                account_id = code_to_id.get(str(code))
                if account_id is None:
                    unmapped.add(label)
                    continue
                rows.append(
                    {
                        "period": period,
                        "accounting_account_id": int(account_id),
                        "channel": label[:120],
                        "amount": amount,
                    }
                )

    warning_parts: list[str] = []
    if errors:
        warning_parts.append(
            "Comisiones FNS con error en: " + "; ".join(errors[:4])
        )
    if unmapped:
        warning_parts.append(
            "Canales sin cuenta (concept_labels): "
            + ", ".join(sorted(unmapped)[:8])
        )
    return rows, scraped_periods, " · ".join(warning_parts)


def replace_commission_period_amounts(
    db: Session,
    rows: list[dict[str, Any]],
    *,
    periods: list[str] | None = None,
) -> int:
    """
    Replace stored commission rows for the given periods (or periods present in rows).

    Deletes existing rows for those periods, then inserts the new scrape.
    """
    period_keys = {
        str(p).strip()
        for p in (periods or [])
        if str(p).strip()
    }
    if not period_keys:
        period_keys = {
            str(row.get("period") or "").strip()
            for row in rows
            if str(row.get("period") or "").strip()
        }
    if not period_keys:
        return 0

    (
        db.query(CommissionPeriodAmounts)
        .filter(CommissionPeriodAmounts.period.in_(sorted(period_keys)))
        .delete(synchronize_session=False)
    )

    inserted = 0
    for row in rows:
        period = str(row.get("period") or "").strip()
        channel = str(row.get("channel") or "").strip()[:120]
        account_id = row.get("accounting_account_id")
        if not period or not channel or account_id is None:
            continue
        amount = int(round(float(row.get("amount") or 0)))
        db.add(
            CommissionPeriodAmounts(
                period=period,
                accounting_account_id=int(account_id),
                channel=channel,
                amount=amount,
            )
        )
        inserted += 1
    db.commit()
    return inserted


def load_commission_amounts_by_account_id(
    db: Session, period_key: str
) -> dict[int, float]:
    """Σ commission fees for one period keyed by accounting_account_id."""
    totals: dict[int, float] = {}
    for row in (
        db.query(CommissionPeriodAmounts)
        .filter(CommissionPeriodAmounts.period == period_key)
        .all()
    ):
        account_id = int(row.accounting_account_id)
        totals[account_id] = float(
            totals.get(account_id, 0.0) + float(row.amount or 0)
        )
    return totals


def load_commission_detail_lines(
    db: Session,
    *,
    period_key: str,
    account_id: int,
) -> list[dict[str, Any]]:
    """Channel-level commission lines for EERR expense drill-down."""
    lines: list[dict[str, Any]] = []
    for row in (
        db.query(CommissionPeriodAmounts)
        .filter(
            CommissionPeriodAmounts.period == period_key,
            CommissionPeriodAmounts.accounting_account_id == int(account_id),
        )
        .order_by(CommissionPeriodAmounts.channel.asc())
        .all()
    ):
        amount = float(row.amount or 0)
        if abs(amount) <= 0.5:
            continue
        channel = str(row.channel or "").strip()
        lines.append(
            {
                "issued_at": None,
                "folio": "",
                "doc_type": "Comisión",
                "company_name": channel[:220],
                "locator": "",
                "concept": f"Comisión {channel}".strip(),
                "amount": amount,
            }
        )
    return lines
