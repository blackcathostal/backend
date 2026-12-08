"""Capture Servipag bill query payload for Aguas Andinas."""

from __future__ import annotations

import json
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select

CLIENT = "2808159-6"
URL = "https://portal.servipag.com/paymentexpress/category/agua/company/aguasandinas"
COMPANY = "401"


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1400,1000")
    opts.set_capability("goog:loggingPrefs", {"performance": "ALL"})
    driver = uc.Chrome(options=opts, headless=False)
    try:
        driver.execute_cdp_cmd("Network.enable", {})
        driver.get(URL)
        time.sleep(7)
        Select(driver.find_element(By.ID, "card-lib-selectCompany-change")).select_by_value(COMPANY)
        time.sleep(1)
        ident = driver.find_element(By.ID, "card-lib-identifier-change")
        driver.execute_script("arguments[0].focus(); arguments[0].click();", ident)
        driver.execute_cdp_cmd("Input.insertText", {"text": CLIENT})
        time.sleep(0.4)
        ActionChains(driver).move_to_element(
            driver.find_element(By.ID, "card-lib-btnContinue-click")
        ).click().perform()
        time.sleep(12)
        for entry in driver.get_log("performance"):
            msg = json.loads(entry["message"])["message"]
            if msg.get("method") != "Network.requestWillBeSent":
                continue
            req = msg.get("params", {}).get("request", {})
            url = req.get("url") or ""
            if "/portal/bill/v3/query/" in url and req.get("method") == "POST":
                print("POST", req.get("postData"))
            rid = msg.get("params", {}).get("requestId")
            if rid and "/portal/bill/" in url:
                try:
                    body = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": rid})
                    raw = body.get("body") or ""
                    if raw.startswith("{"):
                        parsed = json.loads(raw)
                        print("BODY", url[-80:], json.dumps(parsed, ensure_ascii=False)[:1200])
                except Exception as exc:
                    print("body_err", type(exc).__name__)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
