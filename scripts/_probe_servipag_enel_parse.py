from __future__ import annotations

import re
from pathlib import Path

html = Path(r"C:\Users\jesus\Downloads\servipag_enel_debt.html").read_text(
    encoding="utf-8", errors="ignore"
)
text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
text = re.sub(r"<[^>]+>", " ", text)
text = re.sub(r"\s+", " ", text)
idx = text.lower().find("deseas pagar")
print(text[max(0, idx - 100) : idx + 500] if idx >= 0 else text[:1500])
print("---")
for m in re.finditer(r".{0,40}1\.755\.148.{0,40}", text):
    print("AMT", m.group(0))
for m in re.finditer(r".{0,40}812522.{0,60}", text):
    print("CLI", m.group(0))
for m in re.finditer(r".{0,40}09/12/2026.{0,40}", text):
    print("VEN", m.group(0))
