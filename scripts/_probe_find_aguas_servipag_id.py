from __future__ import annotations

import re
from pathlib import Path

downloads = Path.home() / "Downloads"
for path in downloads.glob("*"):
    name = path.name.lower()
    if "servipag" not in name and "aguas" not in name:
        continue
    if path.suffix.lower() not in {".html", ".json", ".txt"}:
        continue
    text = path.read_text(encoding="utf-8", errors="ignore")
    hits = re.findall(r'value="(\d+)"[^>]*>\s*([^<]*Aguas[^<]*)', text, flags=re.I)
    if hits:
        print(path.name, hits[:20])
    if "aguasandinas" in text.lower() and "company" in text.lower():
        for m in re.finditer(r".{0,40}aguasandinas.{0,80}", text, flags=re.I):
            print("CTX", path.name, re.sub(r"\s+", " ", m.group(0))[:160])
