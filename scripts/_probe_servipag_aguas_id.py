"""Resolve Aguas Andinas Servipag company id from the agua category page."""

from __future__ import annotations

import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By

URL = "https://portal.servipag.com/paymentexpress/category/agua/company/aguasandinas"


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1200,900")
    driver = uc.Chrome(options=opts, headless=False)
    try:
        driver.get(URL)
        time.sleep(8)
        html = driver.page_source
        for m in re.finditer(r'value="(\d+)"[^>]*>\s*([^<]+)', html):
            value, label = m.group(1), m.group(2).strip()
            if "agua" in label.lower() or "andinas" in label.lower():
                print("OPTION", value, label)
        sel = driver.find_elements(By.ID, "card-lib-selectCompany-change")
        if sel:
            print("selected", sel[0].get_attribute("value"))
        print("url", driver.current_url)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
