# Pruebas de rendimiento (k6)

El motor `k6` ejecuta perfiles de carga de Grafana `k6`, inyecta `TRACEPARENT` y `QAMESH_TARGET_URL`, recopila el JSON de resumen y datos de series temporales en NDJSON, y evalúa las puertas de umbral de SLA.

## Requisito previo

Instala el binario de Grafana `k6` y asegúrate de que `k6` esté en tu `PATH`. Compruébalo con:

```bash
uv run qamesh doctor
```

## Configuración

```yaml
engines:
  k6:
    enabled: true
    options:
      base_url: "http://127.0.0.1:8090"
      profiles:
        - name: "smoke_load"
          script_path: "k6/smoke.js"
          vus: 5
          duration: "5s"
          thresholds:
            - metric: "http_req_duration_p95"
              op: "lte"
              target: 300.0
            - metric: "http_req_failed_rate"
              op: "lte"
              target: 0.01
```

## Métricas del informe

Cuando hay evidencia de `k6`, el informe activa automáticamente la tarjeta de Rendimiento y puertas de SLA, que muestra `avg`, `p90`, `p95`, el rendimiento (`RPS`), la tasa de errores, el porcentaje de comprobaciones superadas, el número de muestras NDJSON y las insignias de superado o fallido de cada puerta.
