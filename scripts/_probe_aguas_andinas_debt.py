"""Local probe: Aguas Andinas debt — search account then select it."""

from __future__ import annotations

import json
import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

CLIENT = "2808159"
OUT = r"C:\Users\jesus\Downloads\aguas_andinas_debt_result.html"
PAY_URL = "https://www.aguasandinas.cl/web/aguasandinas/pagar-mi-cuenta"


def money_hits(text: str) -> list[str]:
    return re.findall(r"\$\s*[\d\.]+(?:\,\d+)?", text)[:40]


def parse_page(html: str) -> None:
    text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    print("money", money_hits(text))
    for needle in (
        "2808159",
        "Total",
        "total a pagar",
        "monto",
        "deuda",
        "venc",
        "boleta",
        "No se encontr",
        "pago autom",
        "HOSTERIA",
        "COMPA",
    ):
        if needle.lower() in text.lower():
            idx = text.lower().find(needle.lower())
            print("ctx", needle, "=>", text[max(0, idx - 60) : idx + 180])


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1400,1100")
    opts.add_argument("--lang=es-CL")
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(180)
    try:
        driver.get("https://www.aguasandinas.cl/")
        time.sleep(5)
        driver.get(PAY_URL)
        WebDriverWait(driver, 120).until(
            lambda d: d.find_elements(By.ID, "buscador_cuenta")
        )
        time.sleep(1)

        # Step 1: search by account number
        driver.execute_script(
            """
            const client = arguments[0];
            const radio = document.getElementById('busqueda_n_cuenta');
            if (radio) radio.click();
            const field = document.getElementById('buscador_cuenta');
            field.value = client;
            const form = document.getElementById('buscar_cuenta');
            form.submit();
            """,
            CLIENT,
        )
        WebDriverWait(driver, 60).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "#tabla_cuentas input.radio, #radio1")
        )
        time.sleep(2)
        print("step1_ok", driver.current_url[:120])

        # Step 2: select found account and submit
        driver.execute_script(
            """
            const radio = document.querySelector('#tabla_cuentas input.radio, #radio1');
            if (radio) {
              radio.checked = true;
              radio.click();
            }
            const form = document.getElementById('agregar_cuentas');
            form.submit();
            """
        )
        time.sleep(8)
        html = driver.page_source
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(html)
        print("step2_len", len(html), "title", driver.title)
        parse_page(html)

        # Prefer visible amounts from DOM inputs if present
        for sel in (
            "#valorTotal_v",
            "#valorTotal",
            "#montoPagoSum",
            "#pago1",
            "#pago2",
            "input[id*='valor']",
            "input[id*='monto']",
            "td",
            ".monto",
        ):
            els = driver.find_elements(By.CSS_SELECTOR, sel)
            for el in els[:12]:
                val = (el.get_attribute("value") or el.text or "").strip()
                if val:
                    print("dom", sel, repr(val[:120]))
        print("saved", OUT)
        time.sleep(2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
