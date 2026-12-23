"""Take the README's pictures of the demo. Needs Chrome and Playwright.

uv run --with playwright python scripts/screenshots.py
"""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Browser, Locator, Page, sync_playwright

PORT = 8099
DOCS = Path(__file__).parent.parent / "docs"


class Chat:
    def __init__(self, page: Page, number: int) -> None:
        self.page = page
        self.phone: Locator = page.locator(".phone").nth(number)

    def tap(self, *labels: str) -> None:
        for label in labels:
            self.phone.locator(".keys button").filter(has_text=label).last.click()
            self.page.wait_for_timeout(900)

    def say(self, text: str) -> None:
        self.phone.locator("form input").fill(text)
        self.phone.locator("form button").click()
        self.page.wait_for_timeout(900)


def wait_for_demo() -> None:
    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/state").close()
            return
        except OSError:
            time.sleep(0.5)
    raise SystemExit("The demo didn't start.")


def take_pictures(browser: Browser) -> None:
    page = browser.new_page(viewport={"width": 960, "height": 800}, device_scale_factor=2)
    page.goto(f"http://127.0.0.1:{PORT}")
    page.wait_for_timeout(2500)
    customer, owner = Chat(page, 0), Chat(page, 1)

    def picture(name: str) -> None:
        page.wait_for_timeout(2500)  # Let the brief notices fade.
        page.screenshot(path=DOCS / f"{name}.png")

    customer.tap("See the menu", "Bowls", "Slow lamb shank", "Add to cart", "+")
    customer.tap("Back", "Back to the menu", "Flatbreads", "Garlic flatbread", "Add to cart")
    owner.tap("Owner's panel", "Edit the menu", "Bowls", "Slow lamb shank")
    picture("menu")

    customer.tap("Cart", "Check out", "Delivery")
    customer.say("5 Sample Road, Flat 2")
    customer.tap("As soon as possible")
    customer.phone.locator(".contact button").click()
    page.wait_for_timeout(900)
    customer.tap("Add a note")
    customer.say("The bell is broken, please call")
    customer.tap("Place order")
    picture("order")

    owner.tap("Accept", "45 min", "Start preparing", "Mark as ready", "Out for delivery")
    picture("on-the-way")

    owner.tap("Paid and handed over")
    customer.say("/orders")
    customer.tap("#1", "Order this again", "Check out", "Pickup", "As soon as possible", "Use")
    customer.tap("Place order")
    owner.tap("Accept", "20 min", "Start preparing", "Mark as ready", "Paid and handed over")
    owner.say("/today")
    picture("totals")


def main() -> None:
    DOCS.mkdir(exist_ok=True)
    demo = subprocess.Popen([sys.executable, "-m", "orderbot", "demo", "--port", str(PORT)])  # noqa: S603
    try:
        wait_for_demo()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome")
            take_pictures(browser)
            browser.close()
    finally:
        demo.terminate()
        demo.wait(10)


if __name__ == "__main__":
    main()
