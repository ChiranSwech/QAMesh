import http from "k6/http";
import { check } from "k6";

export const options = {
  thresholds: {
    http_req_failed: ["rate<0.05"],
    http_req_duration: ["p(95)<500"],
  },
};

export default function () {
  const baseUrl = (__ENV.QAMESH_TARGET_URL || "http://127.0.0.1:8090").replace(/\/$/, "");
  const headers = {
    Accept: "application/json",
  };
  if (__ENV.TRACEPARENT) {
    headers.traceparent = __ENV.TRACEPARENT;
  }

  const healthRes = http.get(`${baseUrl}/api/health`, { headers });
  check(healthRes, {
    "health status 200": (r) => r.status === 200,
    "health payload ok": (r) => r.json("status") === "ok",
  });

  const productsRes = http.get(`${baseUrl}/api/products`, { headers });
  check(productsRes, {
    "products status 200": (r) => r.status === 200,
    "catalog non-empty": (r) => (r.json("items") || []).length >= 2,
  });
}
