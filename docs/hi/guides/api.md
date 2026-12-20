# API टेस्टिंग (HTTPX और pytest)

`api` इंजन डिक्लेरेटिव HTTPX रिक्वेस्ट चेन या मौजूदा `pytest` सूट चलाता है, जिसमें W3C `traceparent` हेडर अपने-आप जुड़ते हैं और गोपनीय जानकारी छिपा दी जाती है।

=== "YAML (httpx)"

    एक रिस्पॉन्स से वैल्यू निकालें और `{var}` सिंटैक्स का उपयोग करके अगली कॉल में उन्हें असर्ट करें:

    ```yaml
    engines:
      api:
        enabled: true
        options:
          mode: "httpx"
          base_url: "http://127.0.0.1:8090"
          requests:
            - name: "create_order"
              method: "POST"
              url: "/api/orders"
              json:
                item_id: "sku-router-1"
                qty: 1
                coupon: "SAVE20"
              expected_status: 201
              extract:
                order_id: "order_id"
            - name: "fetch_order"
              method: "GET"
              url: "/api/orders/{order_id}"
              expected_status: 200
              expected_json_paths:
                order_id: "{order_id}"
                status: "confirmed"
    ```

=== "pytest"

    ```python
    from typing import Any


    def test_order_lifecycle(qamesh_httpx_client: Any) -> None:
        created = qamesh_httpx_client.post(
            "/api/orders",
            json={"item_id": "sku-router-1", "qty": 1, "coupon": "SAVE20"},
        )
        assert created.status_code == 201
        order_id = created.json()["order_id"]

        fetched = qamesh_httpx_client.get(f"/api/orders/{order_id}")
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "confirmed"
    ```

    `qamesh.yaml` को कॉन्फ़िगर करें:

    ```yaml
    engines:
      api:
        enabled: true
        options:
          mode: "pytest"
          base_url: "http://127.0.0.1:8090"
          pytest_paths: ["tests_api"]
    ```

## केवल API टेस्ट चलाएं

```bash
uv run qamesh run --engine api
```
