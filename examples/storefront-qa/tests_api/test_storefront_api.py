"""Sample pytest API tests using QAMesh's auto-traced qamesh_httpx_client fixture."""

from __future__ import annotations

from typing import Any


def test_storefront_health_and_catalog(qamesh_httpx_client: Any) -> None:
    health = qamesh_httpx_client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    catalog = qamesh_httpx_client.get("/api/products")
    assert catalog.status_code == 200
    items = catalog.json()["items"]
    assert len(items) >= 2
    assert items[0]["name"] == "Mesh Router Pro"


def test_storefront_order_lifecycle_and_support(qamesh_httpx_client: Any) -> None:
    order_res = qamesh_httpx_client.post(
        "/api/orders",
        json={"item_id": "sku-router-1", "qty": 1, "coupon": "SAVE20"},
    )
    assert order_res.status_code == 201
    order_data = order_res.json()
    assert order_data["status"] == "confirmed"
    assert order_data["total"] == 119.2

    fetched = qamesh_httpx_client.get(f"/api/orders/{order_data['order_id']}")
    assert fetched.status_code == 200
    assert fetched.json()["order_id"] == order_data["order_id"]

    faq = qamesh_httpx_client.get("/api/support-answer", params={"q": "warranty"})
    assert faq.status_code == 200
    assert "3-year hardware warranty" in faq.json()["answer"]
