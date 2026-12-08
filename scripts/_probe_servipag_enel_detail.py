"""Local probe: Servipag Enel UI query + CDP response body capture."""

from __future__ import annotations

import json
import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

CLIENT = "812522-8"
URL = "https://portal.servipag.com/paymentexpress/category/luz/company/enel"
OUT_HTML = r"C:\Users\jesus\Downloads\servipag_enel_debt.html"
OUT_JSON = r"C:\Users\jesus\Downloads\servipag_enel_bills.json"
ENEL_VALUE = "107"


def page_text(driver: uc.Chrome) -> str:
    html = driver.page_source
    text = re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text)


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1600,1200")
    opts.add_argument("--lang=es-CL")
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(120)
    try:
        driver.execute_cdp_cmd("Network.enable", {"maxTotalBufferSize": 100000000, "maxResourceBufferSize": 50000000})
        driver.get(URL)
        time.sleep(8)

        select_el = driver.find_element(By.ID, "card-lib-selectCompany-change")
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", select_el)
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
        time.sleep(1)

        ident = driver.find_element(By.ID, "card-lib-identifier-change")
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'}); arguments[0].focus(); arguments[0].click();",
            ident,
        )
        time.sleep(0.2)
        driver.execute_cdp_cmd("Input.insertText", {"text": CLIENT})
        time.sleep(0.5)
        print("ident", ident.get_attribute("value"))

        # Clear performance log before submit
        try:
            driver.get_log("performance")
        except Exception:
            pass

        btn = driver.find_element(By.ID, "card-lib-btnContinue-click")
        ActionChains(driver).move_to_element(btn).click().perform()
        time.sleep(15)

        with open(OUT_HTML, "w", encoding="utf-8") as f:
            f.write(driver.page_source)
        text = page_text(driver)
        print("TEXT_SNIP", text[text.lower().find("deseas pagar") : text.lower().find("deseas pagar") + 600] if "deseas pagar" in text.lower() else text[:800])

        # Try expand / open detail buttons
        for el in driver.find_elements(By.CSS_SELECTOR, "button,a,div,span"):
            try:
                if not el.is_displayed():
                    continue
            except Exception:
                continue
            t = (el.text or "").strip().lower()
            if any(k in t for k in ("detalle", "ver más", "ver mas", "desglose", "cuotas", "boleta")):
                print("click_ui", t[:80])
                try:
                    driver.execute_script("arguments[0].click();", el)
                    time.sleep(2)
                except Exception as exc:  # noqa: BLE001
                    print("ui_click_err", type(exc).__name__, exc)

        # Parse performance logs for bill endpoints and fetch bodies
        req_meta = {}
        for entry in driver.get_log("performance"):
            try:
                msg = json.loads(entry["message"])["message"]
            except Exception:
                continue
            method = msg.get("method")
            params = msg.get("params", {})
            rid = params.get("requestId")
            if not rid:
                continue
            if method == "Network.requestWillBeSent":
                url = (params.get("request") or {}).get("url") or ""
                if "/portal/bill/" in url or "/bill/" in url:
                    req_meta[rid] = {
                        "url": url,
                        "http": (params.get("request") or {}).get("method"),
                        "postData": (params.get("request") or {}).get("postData"),
                    }
            elif method == "Network.responseReceived":
                url = (params.get("response") or {}).get("url") or ""
                if "/portal/bill/" in url or "/bill/" in url:
                    req_meta.setdefault(rid, {})["url"] = url
                    req_meta[rid]["status"] = (params.get("response") or {}).get("status")
                    req_meta[rid]["mime"] = (params.get("response") or {}).get("mimeType")

        bodies = []
        for rid, meta in req_meta.items():
            try:
                body = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
            except Exception as exc:  # noqa: BLE001
                bodies.append({"meta": meta, "error": str(exc)})
                continue
            raw = body.get("body") or ""
            if body.get("base64Encoded"):
                bodies.append({"meta": meta, "base64": True, "len": len(raw)})
                continue
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = raw[:5000]
            bodies.append({"meta": meta, "body": parsed})
            print("GOT", meta.get("http"), meta.get("status"), meta.get("url"))
            print(json.dumps(parsed, ensure_ascii=False)[:3000] if not isinstance(parsed, str) else parsed[:3000])

        with open(OUT_JSON, "w", encoding="utf-8") as f:
            json.dump(bodies, f, ensure_ascii=False, indent=2)
        print("saved", OUT_JSON, "count", len(bodies))

        # Also dump visible bill-like DOM snippets
        snippets = driver.execute_script(
            """
            const out = [];
            for (const el of document.querySelectorAll('lib-payment-card, app-select-company, .card, [class*=bill], [class*=debt], [class*=account]')) {
              const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
              if (t && t.length < 2000) out.push({tag: el.tagName, cls: el.className, text: t});
            }
            return out.slice(0, 40);
            """
        )
        print("DOM", json.dumps(snippets, ensure_ascii=False)[:4000])
        time.sleep(2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
