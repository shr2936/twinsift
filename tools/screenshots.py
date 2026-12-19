"""Drive the real UI in headless Chromium against sample_data and save screenshots.

Needs the dev requirement `playwright`. Only ever points the app at sample_data.
"""
from __future__ import annotations

import shutil
import sys
import threading
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from playwright.sync_api import sync_playwright  # noqa: E402

from twinsift import server  # noqa: E402

OUT = PROJECT / "docs"
SAMPLE = PROJECT / "sample_data"


def main() -> None:
    shutil.rmtree(PROJECT / "data" / "screenshots", ignore_errors=True)  # our own cache
    app = server.App(PROJECT / "data" / "screenshots")
    httpd = server.make_server(8180, app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900}, color_scheme="light")
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8180/")
        page.fill("#folders", str(SAMPLE))
        page.get_by_role("button", name="Scan", exact=True).click()
        page.wait_for_selector(".group", timeout=300_000)
        page.fill("#folders", r"D:\Samples\sample_data")  # keep the local user name out of images
        page.click("#tick-suggested")
        page.select_option("#filter-kind", "image")
        page.select_option("#filter-category", "similar")
        page.wait_for_timeout(2500)  # lazy thumbnails
        page.screenshot(path=OUT / "screenshot.png")
        page.locator(".file:not(.is-keeper) .preview").first.click()
        page.wait_for_timeout(1500)
        page.screenshot(path=OUT / "compare.png")
        page.click("#dialog-close")
        page.select_option("#filter-kind", "document")
        page.get_by_role("button", name="Text diff").nth(1).click()
        page.wait_for_selector("table.diff")
        page.screenshot(path=OUT / "diff.png")
        page.click("#dialog-close")
        page.click("#apply")
        page.screenshot(path=OUT / "confirm.png")
        page.get_by_role("button", name="Confirm").click()
        page.wait_for_selector("#message:has-text('Moved')")
        page.click("#history-button")
        page.wait_for_selector(".batches")
        page.screenshot(path=OUT / "undo.png")
        page.get_by_role("button", name="Undo", exact=True).first.click()
        page.wait_for_selector("#message:has-text('restored')")
        print("after undo:", page.text_content("#message"))
        page.click("#dialog-close")
        narrow = browser.new_page(viewport={"width": 390, "height": 800}, color_scheme="dark")
        narrow.on("pageerror", lambda e: errors.append(str(e)))
        narrow.goto("http://127.0.0.1:8180/")
        narrow.wait_for_selector(".group")
        narrow.screenshot(path=OUT / "narrow-dark.png")
        print("horizontal overflow:", narrow.evaluate("document.body.scrollWidth > innerWidth"))
        browser.close()
    httpd.shutdown()
    print("browser errors:", errors or "none")


if __name__ == "__main__":
    main()
