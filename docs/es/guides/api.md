# Pruebas de API (HTTPX y pytest)

El motor `api` ejecuta cadenas declarativas de solicitudes HTTPX o suites de `pytest` existentes, con cabeceras `traceparent` de W3C automáticas y ocultación de secretos.

=== "YAML (httpx)"

    Extrae valores de una respuesta y verifícalos en la siguiente llamada con la sintaxis `{var}`:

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

    Configura `qamesh.yaml`:

    ```yaml
    engines:
      api:
        enabled: true
        options:
          mode: "pytest"
          base_url: "http://127.0.0.1:8090"
          pytest_paths: ["tests_api"]
    ```

## Ejecuta solo las pruebas de API

```bash
uv run qamesh run --engine api
```
