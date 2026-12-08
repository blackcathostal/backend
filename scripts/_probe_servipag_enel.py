"""Local probe: Servipag paymentexpress for Enel debt by client number."""

from __future__ import annotations

import json
import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select

CLIENT = "812522-8"
URL = "https://portal.servipag.com/paymentexpress/category/luz/company/enel"
OUT = r"C:\Users\jesus\Downloads\servipag_enel_debt.html"
NET = r"C:\Users\jesus\Downloads\servipag_enel_network.json"
ENEL_VALUE = "107"


def money_hits(text: str) -> list[str]:
    return re.findall(r"\$\s*[\d\.]+(?:\,\d+)?", text)[:80]


def page_text(driver: uc.Chrome) -> str:
    html = driver.page_source
    text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text)


def dump_ctx(text: str) -> None:
    for needle in (
        "812522",
        "deuda",
        "total",
        "monto",
        "vencim",
        "boleta",
        "factura",
        "identificador",
        "no encontr",
        "incorrect",
        "válido",
        "valido",
        "error",
        "pagar",
        "enel",
    ):
        low = text.lower()
        start = 0
        hits = 0
        while hits < 2:
            idx = low.find(needle.lower(), start)
            if idx < 0:
                break
            print("ctx", needle, "=>", text[max(0, idx - 90) : idx + 220])
            start = idx + len(needle)
            hits += 1


def enable_cdp_network(driver: uc.Chrome) -> None:
    driver.execute_cdp_cmd("Network.enable", {})
    driver.execute_cdp_cmd("Network.setCacheDisabled", {"cacheDisabled": True})


def grab_network(driver: uc.Chrome) -> list[dict]:
    # Pull performance log if available; also scan page resources via JS fetch history fallback
    logs = []
    try:
        for entry in driver.get_log("performance"):
            try:
                msg = json.loads(entry["message"])["message"]
            except Exception:
                continue
            method = msg.get("method", "")
            params = msg.get("params", {})
            if method in {
                "Network.responseReceived",
                "Network.requestWillBeSent",
            }:
                logs.append({"method": method, "params": params})
    except Exception as exc:  # noqa: BLE001
        print("perf_log_err", type(exc).__name__, exc)
    return logs


def set_angular_input(driver: uc.Chrome, el, value: str) -> None:
    driver.execute_script(
        """
        const el = arguments[0];
        const value = arguments[1];
        el.scrollIntoView({block:'center'});
        el.focus();
        el.click();
        const proto = window.HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(el, value);
        el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: true, data: value, inputType: 'insertText' }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.dispatchEvent(new Event('blur', { bubbles: true }));
        """,
        el,
        value,
    )


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1600,1200")
    opts.add_argument("--lang=es-CL")
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(120)
    try:
        enable_cdp_network(driver)
        driver.get(URL)
        time.sleep(8)
        print("url", driver.current_url)

        select_el = driver.find_element(By.ID, "card-lib-selectCompany-change")
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", select_el)
        time.sleep(0.5)

        # Human-like select
        ActionChains(driver).move_to_element(select_el).click().perform()
        time.sleep(0.3)
        Select(select_el).select_by_value(ENEL_VALUE)
        driver.execute_script(
            """
            const sel = arguments[0];
            sel.value = arguments[1];
            sel.dispatchEvent(new Event('input', {bubbles:true}));
            sel.dispatchEvent(new Event('change', {bubbles:true}));
            """,
            select_el,
            ENEL_VALUE,
        )
        time.sleep(1.5)

        ident = driver.find_element(By.ID, "card-lib-identifier-change")
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", ident)
        time.sleep(0.3)

        # Try ActionChains typing first
        ActionChains(driver).move_to_element(ident).click().pause(0.2).send_keys(Keys.CONTROL, "a").send_keys(
            Keys.BACKSPACE
        ).pause(0.1).send_keys(CLIENT).perform()
        time.sleep(0.5)
        val = ident.get_attribute("value")
        print("after_actions value=", repr(val))
        if not val:
            set_angular_input(driver, ident, CLIENT)
            time.sleep(0.3)
            try:
                ident.clear()
            except Exception:
                pass
            ident.send_keys(CLIENT)
            time.sleep(0.3)
            val = ident.get_attribute("value")
            print("after_js_sendkeys value=", repr(val))

        # If still empty, type via CDP
        if not val:
            driver.execute_script("arguments[0].focus(); arguments[0].click();", ident)
            driver.execute_cdp_cmd(
                "Input.insertText",
                {"text": CLIENT},
            )
            time.sleep(0.3)
            val = ident.get_attribute("value")
            print("after_cdp value=", repr(val))

        print("form_state company=", select_el.get_attribute("value"), "ident=", repr(ident.get_attribute("value")))

        btn = driver.find_element(By.ID, "card-lib-btnContinue-click")
        # Wait until button becomes primary/enabled if Angular validates
        for _ in range(10):
            cls = btn.get_attribute("class") or ""
            disabled = btn.get_attribute("disabled")
            print("btn", cls, "disabled=", disabled)
            if "btn-primary" in cls or disabled in (None, "false", False):
                break
            time.sleep(0.5)

        ActionChains(driver).move_to_element(btn).pause(0.2).click().perform()
        print("clicked_actions")
        time.sleep(3)
        # Also force JS click as backup
        driver.execute_script("arguments[0].click();", btn)
        print("clicked_js")
        time.sleep(12)

        text = page_text(driver)
        print("money", money_hits(text))
        dump_ctx(text)
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(driver.page_source)

        logs = grab_network(driver)
        interesting = []
        for item in logs:
            params = item.get("params", {})
            req = params.get("request", {}) or {}
            resp = params.get("response", {}) or {}
            url = req.get("url") or resp.get("url") or ""
            if any(
                k in url.lower()
                for k in (
                    "servipag",
                    "debt",
                    "deuda",
                    "bill",
                    "boleta",
                    "payment",
                    "express",
                    "identifier",
                    "enel",
                    "company",
                    "account",
                    "consulta",
                    "invoice",
                )
            ):
                interesting.append(
                    {
                        "method": item.get("method"),
                        "url": url,
                        "http": req.get("method"),
                        "status": resp.get("status"),
                        "type": params.get("type"),
                        "postData": (req.get("postData") or "")[:500],
                    }
                )
        with open(NET, "w", encoding="utf-8") as f:
            json.dump(interesting[-200:], f, ensure_ascii=False, indent=2)
        print("net_hits", len(interesting))
        for row in interesting[-30:]:
            print("NET", row.get("http"), row.get("status"), row.get("url")[:160], row.get("postData", "")[:120])

        print("saved", OUT)
        time.sleep(2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
