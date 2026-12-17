"""Sample pytest Playwright Web + Accessibility tests for the Storefront demo."""

from __future__ import annotations

from typing import Any


def test_storefront_ui_checkout_and_in_session_a11y(
    qamesh_page: Any,
    qamesh_audit_accessibility: Any,
) -> None:
    qamesh_page.goto("/", wait_until="networkidle")
    assert "QAMesh Storefront Demo" in qamesh_page.title()

    qamesh_page.fill("#coupon-input", "SAVE20")
    qamesh_page.click("#add-cart-btn")
    qamesh_page.locator("#cart-status").wait_for(state="visible")
    assert "confirmed ($119.2)" in qamesh_page.locator("#cart-status").inner_text()

    report = qamesh_audit_accessibility(qamesh_page, assert_clean=True)
    assert report["counts"]["violations"] == 0
