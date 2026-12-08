"""Probe Servipag for Enel bill detail / monthly breakdown endpoints."""

from __future__ import annotations

import json
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

CLIENT = "812522-8"
URL = "https://portal.servipag.com/paymentexpress/category/luz/company/enel"
OUT = r"C:\Users\jesus\Downloads\servipag_enel_detail_probe.json"
ENEL_VALUE = "107"


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1600,1200")
    opts.add_argument("--lang=es-CL")
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(120)
    try:
        driver.execute_cdp_cmd(
            "Network.enable",
            {"maxTotalBufferSize": 100000000, "maxResourceBufferSize": 50000000},
        )
        driver.get(URL)
        time.sleep(8)

        select_el = driver.find_element(By.ID, "card-lib-selectCompany-change")
        Select(select_el).select_by_value(ENEL_VALUE)
        driver.execute_script(
            "arguments[0].value=arguments[1];"
            "arguments[0].dispatchEvent(new Event('input',{bubbles:true}));"
            "arguments[0].dispatchEvent(new Event('change',{bubbles:true}));",
            select_el,
            ENEL_VALUE,
        )
        time.sleep(1)
        ident = driver.find_element(By.ID, "card-lib-identifier-change")
        driver.execute_script("arguments[0].focus(); arguments[0].click();", ident)
        driver.execute_cdp_cmd("Input.insertText", {"text": CLIENT})
        time.sleep(0.4)
        ActionChains(driver).move_to_element(
            driver.find_element(By.ID, "card-lib-btnContinue-click")
        ).click().perform()
        time.sleep(12)

        # Click the resulting bill card / amount area to open detail if any
        clicked = driver.execute_script(
            """
            const texts = [];
            const nodes = [...document.querySelectorAll('lib-payment-card, .card, button, a, div, span')];
            for (const el of nodes) {
              const t = (el.innerText || '').replace(/\\s+/g,' ').trim();
              if (!t) continue;
              if (t.includes('1.755.148') || t.includes('Fec.Venc') || t.includes('deseas pagar')) {
                el.click();
                texts.push(t.slice(0,120));
              }
            }
            return texts.slice(0,10);
            """
        )
        print("clicked_nodes", clicked)
        time.sleep(5)

        # Try likely detail endpoints using queryId/signature from last successful bill payload
        # First harvest latest bill payload from performance logs
        bill = None
        query_id = None
        req_meta = {}
        for entry in driver.get_log("performance"):
            try:
                msg = json.loads(entry["message"])["message"]
            except Exception:
                continue
            method = msg.get("method")
            params = msg.get("params", {})
            rid = params.get("requestId")
            if method == "Network.requestWillBeSent":
                url = (params.get("request") or {}).get("url") or ""
                if "/portal/bill/" in url:
                    req_meta[rid] = {
                        "url": url,
                        "http": (params.get("request") or {}).get("method"),
                        "postData": (params.get("request") or {}).get("postData"),
                    }
            elif method == "Network.responseReceived":
                url = (params.get("response") or {}).get("url") or ""
                if "/portal/bill/" in url:
                    req_meta.setdefault(rid, {})["url"] = url
                    req_meta[rid]["status"] = (params.get("response") or {}).get("status")

        bodies = []
        for rid, meta in req_meta.items():
            try:
                body = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
                raw = body.get("body") or ""
                parsed = json.loads(raw) if raw.startswith("{") or raw.startswith("[") else raw
            except Exception as exc:  # noqa: BLE001
                bodies.append({"meta": meta, "error": str(exc)})
                continue
            bodies.append({"meta": meta, "body": parsed})
            if isinstance(parsed, dict) and isinstance(parsed.get("data"), list) and parsed["data"]:
                row = parsed["data"][0]
                if row.get("totalAmount"):
                    bill = row
                    query_id = row.get("queryId")

        print("bill_keys", sorted(bill.keys()) if bill else None)
        print(
            "bill_summary",
            {
                k: bill.get(k)
                for k in [
                    "identifier",
                    "documentNumber",
                    "documentType",
                    "expirationDate",
                    "totalAmount",
                    "showDetail",
                    "showSeeDetails",
                    "installmentNumber",
                    "invoiceMessage",
                    "invoiceAddress",
                    "queryId",
                    "signature",
                ]
            }
            if bill
            else None,
        )

        detail_tries = []
        if bill:
            qid = bill.get("queryId") or query_id
            sig = bill.get("signature")
            candidates = [
                ("GET", f"https://portal.servipag.com/portal/bill/v3/query/{qid}/detail"),
                ("GET", f"https://portal.servipag.com/portal/bill/v3/query/{qid}/details"),
                ("GET", f"https://portal.servipag.com/portal/bill/v3/detail/{qid}"),
                ("GET", f"https://portal.servipag.com/portal/bill/v3/query/{qid}/lastcall/true"),
                (
                    "POST",
                    "https://portal.servipag.com/portal/bill/v3/detail/",
                    {"queryId": qid, "signature": sig},
                ),
                (
                    "POST",
                    "https://portal.servipag.com/portal/bill/v3/details/",
                    {"bill": bill},
                ),
                (
                    "POST",
                    "https://portal.servipag.com/portal/bill/v3/query/detail/",
                    {"queryId": qid, "signature": sig, "company": {"id": 107}},
                ),
            ]
            for item in candidates:
                method = item[0]
                url = item[1]
                payload = item[2] if len(item) > 2 else None
                js = """
                const method = arguments[0];
                const url = arguments[1];
                const payload = arguments[2];
                const done = arguments[arguments.length - 1];
                const opts = {
                  method,
                  credentials: 'include',
                  headers: { 'accept': 'application/json, text/plain, */*' }
                };
                if (payload != null) {
                  opts.headers['content-type'] = 'application/json';
                  opts.body = JSON.stringify(payload);
                }
                fetch(url, opts).then(async r => {
                  const text = await r.text();
                  let body = text;
                  try { body = JSON.parse(text); } catch (e) {}
                  done({status: r.status, url, method, body});
                }).catch(err => done({error: String(err), url, method}));
                """
                # Avoid Cloudflare by using XHR through page after UI session established;
                # if CF HTML comes back, record it briefly.
                try:
                    resp = driver.execute_async_script(js, method, url, payload)
                except Exception as exc:  # noqa: BLE001
                    resp = {"error": str(exc), "url": url, "method": method}
                # Truncate huge CF pages
                if isinstance(resp.get("body"), str) and len(resp["body"]) > 500:
                    resp["body"] = resp["body"][:200] + "...<truncated>"
                detail_tries.append(resp)
                print(
                    "TRY",
                    method,
                    resp.get("status"),
                    url,
                    str(resp.get("body"))[:300] if resp.get("body") is not None else resp.get("error"),
                )
                time.sleep(0.5)

        # Search JS bundles for detail endpoint strings
        bundle_hits = driver.execute_async_script(
            """
            const done = arguments[arguments.length - 1];
            (async () => {
              const scripts = [...document.querySelectorAll('script[src]')].map(s => s.src)
                .filter(u => u.includes('portal.servipag.com') && (u.includes('main') || u.includes('chunk') || u.includes('payment')));
              const hits = [];
              for (const src of scripts.slice(0, 20)) {
                try {
                  const txt = await (await fetch(src, {credentials:'include'})).text();
                  for (const needle of ['showSeeDetails','showDetail','/detail','desglose','installment','bill/v3']) {
                    if (txt.includes(needle)) {
                      const idx = txt.indexOf(needle);
                      hits.push({src: src.split('/').pop(), needle, ctx: txt.slice(Math.max(0,idx-80), idx+160)});
                    }
                  }
                } catch (e) {}
              }
              done({scripts: scripts.map(s => s.split('/').pop()), hits: hits.slice(0, 40)});
            })();
            """
        )
        print("bundle_scripts", bundle_hits.get("scripts"))
        for h in bundle_hits.get("hits") or []:
            print("HIT", h.get("needle"), h.get("src"), h.get("ctx"))

        out = {"bill": bill, "detail_tries": detail_tries, "bundle_hits": bundle_hits, "bodies": bodies}
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print("saved", OUT)
        time.sleep(1)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
