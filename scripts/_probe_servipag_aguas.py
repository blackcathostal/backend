"""Local probe: Servipag portal for Aguas Andinas debt lookup."""

from __future__ import annotations

import re
import time

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

CLIENT = "2808159"
OUT = r"C:\Users\jesus\Downloads\servipag_aguas_probe.html"


def main() -> None:
    opts = uc.ChromeOptions()
    opts.add_argument("--window-size=1400,1100")
    opts.add_argument("--lang=es-CL")
    driver = uc.Chrome(options=opts, headless=False)
    driver.set_page_load_timeout(120)
    try:
        driver.get("https://portal.servipag.com/")
        time.sleep(8)
        print("url", driver.current_url, "title", driver.title, "len", len(driver.page_source))

        # Dump useful controls
        for el in driver.find_elements(By.CSS_SELECTOR, "input,button,a,select")[:120]:
            tag = el.tag_name
            text = (el.text or "").strip()[:50]
            name = el.get_attribute("name") or ""
            iid = el.get_attribute("id") or ""
            ph = el.get_attribute("placeholder") or ""
            href = el.get_attribute("href") or ""
            blob = f"{text} {name} {iid} {ph} {href}".lower()
            if any(
                k in blob
                for k in (
                    "agua",
                    "andinas",
                    "buscar",
                    "cuenta",
                    "pago",
                    "servicio",
                    "empresa",
                )
            ):
                print(
                    f"{tag} id={iid!r} name={name!r} ph={ph!r} text={text!r} href={href[:120]!r}"
                )

        # Try search box for Aguas Andinas
        search_candidates = driver.find_elements(
            By.CSS_SELECTOR,
            "input[type='search'],input[type='text'],input[placeholder*='Buscar'],input[placeholder*='buscar']",
        )
        print("search_candidates", len(search_candidates))
        for box in search_candidates[:3]:
            try:
                if not box.is_displayed():
                    continue
                box.clear()
                box.send_keys("Aguas Andinas")
                box.send_keys(Keys.ENTER)
                time.sleep(5)
                print("after_search", driver.current_url, len(driver.page_source))
                break
            except Exception as exc:  # noqa: BLE001
                print("search_err", type(exc).__name__, exc)

        html = driver.page_source
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(html)
        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        print("has_aguas", "aguas" in text.lower())
        print("saved", OUT)
        time.sleep(2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
