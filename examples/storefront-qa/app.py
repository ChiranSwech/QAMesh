"""Self-contained QAMesh Storefront demo server (HTML UI + REST API + W3C trace log)."""

from __future__ import annotations

import argparse
import json
import threading
import urllib.parse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_CATALOG: list[dict[str, Any]] = [
    {"id": "sku-router-1", "name": "Mesh Router Pro", "price": 149.0},
    {"id": "sku-sensor-2", "name": "Edge Telemetry Sensor", "price": 79.0},
]


@dataclass
class StorefrontState:
    """In-memory storefront state and observed W3C traceparent request log."""

    base_url: str = ""
    requests: list[dict[str, str]] = field(default_factory=list)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    _order_seq: int = 1000
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def record_request(self, method: str, path: str, traceparent: str) -> None:
        with self._lock:
            self.requests.append(
                {
                    "method": method,
                    "path": path,
                    "traceparent": traceparent,
                }
            )

    def create_order(self, item_id: str, qty: int, coupon: str | None) -> dict[str, Any]:
        product = next((p for p in _CATALOG if p["id"] == item_id), _CATALOG[0])
        subtotal = float(product["price"]) * max(1, qty)
        discount = round(subtotal * 0.2, 2) if (coupon or "").strip().upper() == "SAVE20" else 0.0
        total = round(subtotal - discount, 2)
        with self._lock:
            self._order_seq += 1
            order_id = f"ord-{self._order_seq}"
            record = {
                "order_id": order_id,
                "item_id": product["id"],
                "item_name": product["name"],
                "qty": max(1, qty),
                "discount": discount,
                "total": total,
                "status": "confirmed",
            }
            self.orders[order_id] = record
            return record


@dataclass
class RunningStorefront:
    """Handle to a background ThreadingHTTPServer running the demo storefront."""

    server: ThreadingHTTPServer
    thread: threading.Thread
    state: StorefrontState
    host: str
    port: int

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)


def _home_html() -> bytes:
    return b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>QAMesh Storefront Demo</title>
  <style>
    body {
      margin: 0;
      padding: 24px;
      background: #ffffff;
      color: #111827;
      font-family: system-ui, -apple-system, sans-serif;
      line-height: 1.5;
    }
    main { max-width: 820px; margin: 0 auto; }
    .card {
      border: 1px solid #d1d5db;
      border-radius: 8px;
      padding: 16px;
      margin: 16px 0;
    }
    label { display: block; font-weight: 600; margin-bottom: 6px; }
    input {
      min-height: 44px;
      padding: 8px 12px;
      font-size: 16px;
      border: 1px solid #6b7280;
      border-radius: 6px;
      box-sizing: border-box;
    }
    .btn {
      display: inline-block;
      min-width: 120px;
      min-height: 44px;
      padding: 10px 18px;
      margin: 8px 12px 8px 0;
      background: #1d4ed8;
      color: #ffffff;
      border: none;
      border-radius: 6px;
      font-size: 15px;
      font-weight: 600;
      cursor: pointer;
    }
    nav a {
      display: inline-block;
      min-width: 48px;
      min-height: 44px;
      line-height: 20px;
      padding: 12px 16px;
      color: #1d4ed8;
      font-weight: 600;
      box-sizing: border-box;
    }
  </style>
</head>
<body>
  <main>
    <nav aria-label="Primary">
      <a id="nav-home" href="/">Home</a>
      <a id="nav-details" href="/details">Product Specs</a>
      <a id="nav-checkout" href="/checkout">Checkout</a>
    </nav>
    <h1>QAMesh Storefront Demo</h1>
    <p>Multi-layer sample app for Playwright, HTTPX, Accessibility, k6, Explore, and MCP.</p>

    <section class="card" aria-labelledby="catalog-heading">
      <h2 id="catalog-heading">Featured Catalog</h2>
      <div id="catalog-status">Loading catalog...</div>
      <div style="margin-top: 12px;">
        <label for="coupon-input">Promo Code</label>
        <input id="coupon-input" name="coupon" type="text" placeholder="SAVE20" />
      </div>
      <div style="margin-top: 12px;">
        <button id="add-cart-btn" class="btn" type="button">Add Mesh Router to Cart</button>
        <button id="checkout-btn" class="btn" type="button">Continue Checkout</button>
      </div>
      <div id="cart-status" role="status">Cart: empty</div>
    </section>
  </main>

  <script>
    async function loadCatalog() {
      const resp = await fetch("/api/products");
      const data = await resp.json();
      const first = data.items[0];
      document.getElementById("catalog-status").textContent =
        first.name + " ($" + first.price + ") | traceparent=" + (data.traceparent || "none");
    }

    document.getElementById("add-cart-btn").addEventListener("click", async () => {
      const coupon = document.getElementById("coupon-input").value;
      const resp = await fetch("/api/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ item_id: "sku-router-1", qty: 1, coupon })
      });
      const order = await resp.json();
      document.getElementById("cart-status").textContent =
        "Order " + order.order_id + " confirmed ($" + order.total + ")";
    });

    document.getElementById("checkout-btn").addEventListener("click", () => {
      window.location.href = "/checkout";
    });

    loadCatalog();
  </script>
</body>
</html>"""


def _details_html() -> bytes:
    return b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Mesh Router Pro - Product Specs</title>
  <style>
    body { margin: 0; padding: 24px; background: #fff; color: #111827; font-family: sans-serif; }
    main { max-width: 820px; margin: 0 auto; }
    a {
      display: inline-block;
      min-width: 48px;
      min-height: 44px;
      line-height: 20px;
      padding: 12px 16px;
      color: #1d4ed8;
      font-weight: 600;
      box-sizing: border-box;
    }
  </style>
</head>
<body>
  <main>
    <h1>Mesh Router Pro Specifications</h1>
    <p>Includes 3-year hardware warranty and 30-day no-questions return policy.</p>
    <a id="back-home-link" href="/">Back to Storefront</a>
  </main>
</body>
</html>"""


def _checkout_html() -> bytes:
    return b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Storefront Checkout</title>
  <style>
    body { margin: 0; padding: 24px; background: #fff; color: #111827; font-family: sans-serif; }
    main { max-width: 820px; margin: 0 auto; }
    label { display: block; font-weight: 600; margin-bottom: 6px; }
    input { min-height: 44px; padding: 8px 12px; font-size: 16px; }
    button {
      min-width: 140px; min-height: 44px; padding: 10px 18px;
      background: #1d4ed8; color: #fff; border: none; border-radius: 6px; font-weight: 600;
    }
  </style>
</head>
<body>
  <main>
    <h1>Express Checkout</h1>
    <label for="customer-email">Receipt Email</label>
    <input id="customer-email" type="email" value="qa@example.com" />
    <div style="margin-top: 12px;">
      <button id="place-order-btn" type="button">Place Order</button>
    </div>
    <div id="order-confirmation" style="margin-top: 12px;">Awaiting submission</div>
  </main>
  <script>
    document.getElementById("place-order-btn").addEventListener("click", async () => {
      const resp = await fetch("/api/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ item_id: "sku-router-1", qty: 1, coupon: "SAVE20" })
      });
      const order = await resp.json();
      document.getElementById("order-confirmation").textContent =
        "Confirmed " + order.order_id + " ($" + order.total + ")";
    });
  </script>
</body>
</html>"""


def _drifted_checkout_html() -> bytes:
    return b"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>QAMesh Storefront v2 (Drifted Selectors)</title>
</head>
<body style="background:#fff;color:#111827;margin:24px;font-family:sans-serif;">
  <main>
    <h1>QAMesh Storefront v2</h1>
    <label for="coupon-input">Promo Code</label>
    <input id="coupon-input" type="text" style="min-height:44px;padding:8px 12px;" />
    <button id="renamed-checkout-v2" data-testid="checkout-cta" type="button"
      style="min-width:140px;min-height:44px;background:#1d4ed8;color:#fff;border:none;"
      onclick="document.getElementById('cart-status').textContent='Navigated v2';">
      Continue Checkout
    </button>
    <div id="cart-status">Cart: ready</div>
  </main>
</body>
</html>"""


def _visual_defects_html() -> bytes:
    return b"""<!doctype html>
<html>
<head><meta charset="utf-8" /></head>
<body style="background:#ffffff;margin:0;padding:16px;">
  <p style="color:#d1d5db;background:#ffffff;font-size:14px;">Low contrast disclaimer</p>
  <img id="broken-hero" src="/missing-banner.png" />
  <input id="unlabeled-promo" type="text" />
  <button id="covered-pay-btn" type="button" style="position:relative;width:120px;height:40px;">
    Pay Now
  </button>
  <div style="position:relative;margin-top:-40px;width:140px;height:44px;background:#111827;">
    Overlay Banner
  </div>
</body>
</html>"""


def build_storefront_handler(state: StorefrontState) -> type[BaseHTTPRequestHandler]:
    """Create a quiet HTTP request handler bound to the shared StorefrontState."""

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return None

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            traceparent: str,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            if traceparent:
                self.send_header("traceparent", traceparent)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: Any, traceparent: str) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self._send_bytes(status, raw, "application/json", traceparent)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            text = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {}
            return parsed if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            traceparent = str(self.headers.get("traceparent") or "")
            state.record_request("GET", path, traceparent)

            if path == "/":
                self._send_bytes(HTTPStatus.OK, _home_html(), "text/html; charset=utf-8", "")
                return
            if path == "/details":
                self._send_bytes(HTTPStatus.OK, _details_html(), "text/html; charset=utf-8", "")
                return
            if path == "/checkout":
                self._send_bytes(HTTPStatus.OK, _checkout_html(), "text/html; charset=utf-8", "")
                return
            if path == "/drifted-checkout":
                self._send_bytes(
                    HTTPStatus.OK,
                    _drifted_checkout_html(),
                    "text/html; charset=utf-8",
                    "",
                )
                return
            if path == "/visual-defects":
                self._send_bytes(
                    HTTPStatus.OK,
                    _visual_defects_html(),
                    "text/html; charset=utf-8",
                    "",
                )
                return

            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {"status": "ok", "service": "storefront-demo", "traceparent": traceparent},
                    traceparent,
                )
                return
            if path == "/api/products":
                self._send_json(
                    HTTPStatus.OK,
                    {"items": _CATALOG, "traceparent": traceparent},
                    traceparent,
                )
                return
            if path.startswith("/api/orders/"):
                order_id = path.rsplit("/", 1)[-1]
                order = state.orders.get(order_id)
                if order is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "order not found"}, traceparent)
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {**order, "traceparent": traceparent},
                    traceparent,
                )
                return
            if path == "/api/support-answer":
                qs = urllib.parse.parse_qs(parsed.query)
                query = (qs.get("q", [""])[0]).lower()
                answer = (
                    "All Mesh Router Pro orders include a 3-year hardware warranty "
                    "and 30-day return window."
                    if "warranty" in query or "return" in query
                    else "Use promo code SAVE20 at checkout for 20% off."
                )
                self._send_json(
                    HTTPStatus.OK,
                    {"query": query, "answer": answer, "traceparent": traceparent},
                    traceparent,
                )
                return
            if path == "/api/trace-log":
                with state._lock:
                    entries = list(state.requests)
                self._send_json(HTTPStatus.OK, {"requests": entries}, traceparent)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, traceparent)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            traceparent = str(self.headers.get("traceparent") or "")
            state.record_request("POST", path, traceparent)

            if path == "/api/orders":
                body = self._read_json_body()
                order = state.create_order(
                    item_id=str(body.get("item_id") or "sku-router-1"),
                    qty=int(body.get("qty") or 1),
                    coupon=str(body["coupon"]) if body.get("coupon") is not None else None,
                )
                self._send_json(
                    HTTPStatus.CREATED,
                    {**order, "traceparent": traceparent},
                    traceparent,
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, traceparent)

    return _Handler


def start_storefront_server(host: str = "127.0.0.1", port: int = 0) -> RunningStorefront:
    """Start the storefront demo server in a daemon thread and return its handle."""
    state = StorefrontState()
    handler_cls = build_storefront_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    actual_port = int(httpd.server_address[1])
    state.base_url = f"http://{host}:{actual_port}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return RunningStorefront(
        server=httpd,
        thread=thread,
        state=state,
        host=host,
        port=actual_port,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the QAMesh Storefront demo server.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8090, help="Bind port (default: 8090)")
    args = parser.parse_args()

    running = start_storefront_server(host=args.host, port=args.port)
    print(f"QAMesh Storefront demo serving at {running.base_url}")
    print("Press Ctrl+C to stop.")
    try:
        running.thread.join()
    except KeyboardInterrupt:
        print("\nStopping QAMesh Storefront demo server.")
    finally:
        running.stop()


if __name__ == "__main__":
    main()
