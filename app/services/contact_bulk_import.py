"""Build and parse contact bulk-import Excel workbooks."""

from __future__ import annotations

import io
import re
from typing import Any

# Spanish headers shown to users; English aliases accepted on import.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "full_name": ("nombre", "full_name", "name", "nombre completo"),
    "email": ("correo", "email", "e-mail", "mail"),
    "group_name": ("grupo", "group", "group_name", "grupo nombre"),
    "is_active": ("activo", "is_active", "active", "estado"),
}

SAMPLE_ROWS: tuple[tuple[str, str, str, str], ...] = (
    ("María Pérez", "maria.perez@ejemplo.com", "Huéspedes", "Sí"),
    ("Juan Soto", "juan.soto@ejemplo.com", "", "Sí"),
    ("Ana López", "ana.lopez@ejemplo.com", "Newsletter", "No"),
)


def _load_openpyxl():
    try:
        from openpyxl import Workbook, load_workbook
    except ImportError as exc:
        raise RuntimeError(
            "Falta openpyxl en el servidor. Ejecuta: pip install openpyxl==3.1.5"
        ) from exc
    return Workbook, load_workbook


def _normalize_header(value: object) -> str:
    text = str(value or "").strip().lower()
    text = text.replace("_", " ")
    text = re.sub(r"\s+", " ", text)
    return text


def build_contacts_bulk_template() -> bytes:
    """Return an .xlsx sample matching the bulk-import columns."""
    Workbook, _ = _load_openpyxl()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Destinatarios"
    sheet.append(["Nombre", "Correo", "Grupo", "Activo"])
    for row in SAMPLE_ROWS:
        sheet.append(list(row))
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 32
    sheet.column_dimensions["C"].width = 18
    sheet.column_dimensions["D"].width = 10
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _map_headers(header_row: list[object]) -> dict[str, int]:
    mapped: dict[str, int] = {}
    for index, raw in enumerate(header_row):
        label = _normalize_header(raw)
        if not label:
            continue
        for field, aliases in HEADER_ALIASES.items():
            if label in aliases and field not in mapped:
                mapped[field] = index
                break
    return mapped


def _parse_active(value: object) -> bool | None:
    if value is None or str(value).strip() == "":
        return True
    text = str(value).strip().lower()
    if text in {"1", "true", "si", "sí", "yes", "y", "activo", "active"}:
        return True
    if text in {"0", "false", "no", "n", "inactivo", "inactive"}:
        return False
    return None


def parse_contacts_bulk_workbook(content: bytes) -> list[dict[str, Any]]:
    """
    Parse uploaded workbook into row dicts.

    Each item: {row_number, full_name, email, group_name, is_active, error?}
    """
    _, load_workbook = _load_openpyxl()
    try:
        workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001 — surface as import error
        raise ValueError("No se pudo leer el Excel. Usa el archivo de ejemplo.") from exc

    sheet = workbook.active
    rows_iter = sheet.iter_rows(values_only=True)
    try:
        header = list(next(rows_iter))
    except StopIteration as exc:
        raise ValueError("El Excel está vacío") from exc

    columns = _map_headers(header)
    if "full_name" not in columns or "email" not in columns:
        raise ValueError(
            "Faltan columnas obligatorias. Usa Nombre y Correo (ver Excel de ejemplo)."
        )

    parsed: list[dict[str, Any]] = []
    for offset, raw_row in enumerate(rows_iter, start=2):
        values = list(raw_row or [])
        full_name = str(values[columns["full_name"]] or "").strip() if columns["full_name"] < len(values) else ""
        email = str(values[columns["email"]] or "").strip() if columns["email"] < len(values) else ""
        group_name = ""
        if "group_name" in columns and columns["group_name"] < len(values):
            group_name = str(values[columns["group_name"]] or "").strip()
        active_raw = None
        if "is_active" in columns and columns["is_active"] < len(values):
            active_raw = values[columns["is_active"]]

        if not full_name and not email and not group_name and (
            active_raw is None or str(active_raw).strip() == ""
        ):
            continue

        row: dict[str, Any] = {
            "row_number": offset,
            "full_name": full_name,
            "email": email.lower(),
            "group_name": group_name,
            "is_active": True,
        }
        if not full_name:
            row["error"] = "Nombre vacío"
            parsed.append(row)
            continue
        if not email or "@" not in email:
            row["error"] = "Correo inválido"
            parsed.append(row)
            continue
        active = _parse_active(active_raw)
        if active is None:
            row["error"] = "Activo debe ser Sí o No"
            parsed.append(row)
            continue
        row["is_active"] = active
        parsed.append(row)
    return parsed
