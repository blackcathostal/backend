"""Local probe: FNS Informes occupancy HTML shapes. Do not commit."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from app.services.tax_documents_fetch import TaxDocumentsFetchClient

OUT = Path(__file__).resolve().parent
ACTIONS = [
    "ocupacionmensual",
    "ocupacionanual",
    "personasdia",
    "habitaciones.personas.dia",
    "ocupacionypreciomedio_th",
]


def _strip(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def main() -> None:
    client = TaxDocumentsFetchClient()
    d0, d1 = date(2026, 10, 1), date(2026, 10, 31)
    try:
        for action in ACTIONS:
            safe = action.replace(".", "_").replace(" ", "")
            try:
                html = client._post_report(
                    module="Informes",
                    action=action,
                    date_from=d0,
                    date_to=d1,
                )
            except Exception as exc:  # noqa: BLE001
                print(action, "ERR", exc)
                continue
            path = OUT / f"_probe_ocup_{safe}.html"
            path.write_text(html, encoding="utf-8")
            print("===", action, "len", len(html), "->", path.name)
            print(" json_tablas", "json_tablas" in html)
            tables = re.findall(r"<table[^>]*>([\s\S]*?)</table>", html, flags=re.I)
            print(" tables", len(tables))
            for i, table in enumerate(tables[:4]):
                rows = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", table, flags=re.I)[:6]
                for row in rows:
                    cells = [
                        _strip(cell)
                        for cell in re.findall(
                            r"<t[hd][^>]*>([\s\S]*?)</t[hd]>", row, flags=re.I
                        )
                    ]
                    if any(cells):
                        print(f"  T{i}:", cells[:14])
            idx = html.lower().find("ocupaci")
            if idx >= 0:
                print(" snip:", _strip(html[idx : idx + 400])[:180])
    finally:
        client.close()


if __name__ == "__main__":
    main()
