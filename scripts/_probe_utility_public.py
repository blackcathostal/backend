"""Local probe: public debt/payment pages for Enel / Aguas Andinas (not committed)."""

from __future__ import annotations

import re

import requests

UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}


def main() -> None:
    s = requests.Session()
    s.headers.update(UA)

    enel_urls = [
        "https://www.enel.cl/es/clientes/servicios-en-linea/pago-de-cuenta.html",
        "https://www.enel.cl/es/clientes/servicios-en-linea/consultar-y-pagar.html",
        "https://www.enel.cl/content/enel-cl/es/clientes/servicios-en-linea/pago-de-cuenta.html",
    ]
    for url in enel_urls:
        try:
            r = s.get(url, timeout=25, allow_redirects=True)
            print("enel", r.status_code, r.url[:100], "len", len(r.text))
            hits = sorted(
                set(
                    re.findall(
                        r"https?://[^\"']+(?:api|pago|deuda|boleta|account|cliente)[^\"']*",
                        r.text,
                        flags=re.I,
                    )
                )
            )[:20]
            print(" hits", hits)
        except Exception as exc:  # noqa: BLE001
            print("enel_err", url, type(exc).__name__, exc)

    aguas_urls = [
        "https://www.aguasandinas.cl/",
        "https://www.aguasandinas.cl/pagar",
        "https://web.e-gestion.aguasandinas.cl/es/access",
    ]
    for url in aguas_urls:
        try:
            r = s.get(url, timeout=25, allow_redirects=True)
            print("aguas", r.status_code, r.url[:100], "len", len(r.text))
            hits = sorted(
                set(
                    re.findall(
                        r"https?://[^\"']+(?:api|pago|deuda|boleta|cliente)[^\"']*",
                        r.text,
                        flags=re.I,
                    )
                )
            )[:20]
            print(" hits", hits)
        except Exception as exc:  # noqa: BLE001
            print("aguas_err", url, type(exc).__name__, exc)


if __name__ == "__main__":
    main()
