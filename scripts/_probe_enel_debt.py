"""Local probe: Enel guest debt lookup by client number."""

from __future__ import annotations

import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

CLIENT = "812522-8"
OUT = r"C:\Users\jesus\Downloads\enel_debt_result.html"
URL = f"https://www.enel.cl/es/clientes/servicios-en-linea/pago-de-cuenta.html?ncliente={CLIENT}"


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1400,1100")
    opts.add_argument("--lang=es-CL")
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(120)
    try:
        driver.get(URL)
        time.sleep(8)
        print("url", driver.current_url[:140], "title", driver.title, "len", len(driver.page_source))

        # Prefer the guest client-number field
        filled = False
        for sel in ("#nClientLbl", "input[name='ncliente']", "input[placeholder*='9999']"):
            els = driver.find_elements(By.CSS_SELECTOR, sel)
            for el in els:
                try:
                    if not el.is_displayed():
                        continue
                    driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'});", el
                    )
                    el.clear()
                    el.send_keys(CLIENT)
                    filled = True
                    print("filled", sel)
                    break
                except Exception as exc:  # noqa: BLE001
                    print("fill_err", sel, type(exc).__name__, exc)
            if filled:
                break

        # Click pay / continue buttons that are not login
        for sel in ("#btn-pago", "button[type='submit']", "input[type='submit']", "a.btn-cta"):
            for el in driver.find_elements(By.CSS_SELECTOR, sel):
                try:
                    txt = ((el.text or "") + " " + (el.get_attribute("value") or "")).lower()
                    if any(k in txt for k in ("pag", "continuar", "consultar", "buscar")) or sel == "#btn-pago":
                        driver.execute_script("arguments[0].click();", el)
                        print("clicked", sel, txt[:60])
                        time.sleep(8)
                        break
                except Exception as exc:  # noqa: BLE001
                    print("click_err", type(exc).__name__, exc)

        # Try commonLatamAjaxCall from page if exposed
        result = driver.execute_async_script(
            """
            const client = arguments[0];
            const done = arguments[arguments.length - 1];
            try {
              if (typeof commonLatamAjaxCall !== 'function') {
                done({error: 'no_commonLatamAjaxCall'});
                return;
              }
              // probe a few command names seen in public Enel pages
              const commands = [
                'getDebtCommandCl',
                'retrieveDebtCl',
                'getBillCommandCl',
                'checkSupplyCl',
                'validateSupplyCodeCl',
              ];
              let pending = commands.length;
              const out = {};
              commands.forEach((cmd) => {
                try {
                  commonLatamAjaxCall(
                    window.location.pathname,
                    {supplyCode: client, companyCode: '1'},
                    cmd,
                    'POST',
                    function(resp) {
                      out[cmd] = resp;
                      pending -= 1;
                      if (pending <= 0) done(out);
                    }
                  );
                } catch (e) {
                  out[cmd] = {error: String(e)};
                  pending -= 1;
                  if (pending <= 0) done(out);
                }
              });
              setTimeout(() => done(out), 15000);
            } catch (e) {
              done({error: String(e)});
            }
            """,
            CLIENT,
        )
        print("ajax", result)

        html = driver.page_source
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(html)
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        print("money", re.findall(r"\$\s*[\d\.]+", text)[:40])
        for needle in ("812522", "total", "deuda", "venc", "iniciar sesión", "boleta"):
            if needle.lower() in text.lower():
                idx = text.lower().find(needle.lower())
                print("ctx", needle, text[max(0, idx - 50) : idx + 140])
        print("saved", OUT)
        time.sleep(2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
