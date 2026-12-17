"""Sample pytest Playwright Web + Accessibility tests for the Storefront demo."""

from __future__ import annotations

from typing import Any


def test_storefront_ui_checkout_and_in_session_a11y(
    qamesh_page: Any,
    qamesh_audit_accessibility: Any,
) -> None:
    from playwright.sync_api import expect

    qamesh_page.goto("/", wait_until="networkidle")
    expect(qamesh_page).to_have_title("QAMesh Storefront Demo")

    qamesh_page.fill("#coupon-input", "SAVE20")
    qamesh_page.click("#add-cart-btn")
    expect(qamesh_page.locator("#cart-status")).to_contain_text("confirmed ($119.2)")

    report = qamesh_audit_accessibility(qamesh_page, assert_clean=True)
    assert report["counts"]["violations"] == 0
