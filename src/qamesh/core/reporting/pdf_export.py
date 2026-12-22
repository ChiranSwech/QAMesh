"""Optional browser-backed, searchable PDF export for standalone QAMesh reports."""

from __future__ import annotations


def render_html_pdf(html: str) -> bytes:
    """Render self-contained report HTML to a searchable PDF with optional Playwright."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Install qamesh[pdf] to export direct PDF reports.") from exc

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_default_timeout(10_000)
                page.set_content(html, wait_until="load")
                page.emulate_media(media="print")
                page.evaluate("document.fonts.ready")
                return page.pdf(format="A4", print_background=True, prefer_css_page_size=True)
            finally:
                browser.close()
    except PlaywrightError as exc:
        raise RuntimeError(
            "The PDF renderer could not start. Install the Playwright Chromium browser with "
            "`playwright install chromium` after installing qamesh[pdf]."
        ) from exc
