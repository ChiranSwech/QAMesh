# Inestabilidad, riesgo y trazabilidad

## Análisis de inestabilidad

Detecta las pruebas que alternan entre superado, fallido y error en las ejecuciones recientes:

```bash
uv run qamesh runs flakes --limit 30
```

## Selección de pruebas basada en el riesgo

Clasifica y selecciona las pruebas relevantes según los archivos modificados y el riesgo histórico:

```bash
uv run qamesh plan risk --changed src/checkout.py --changed examples/storefront-qa/app.py
```

## Correlación de trazas W3C entre capas

Cada ejecución genera un `trace_id` de W3C de 32 caracteres hexadecimales y un `span_id` por evento, y propaga automáticamente las cabeceras `traceparent` entre Playwright, Mobilewright, HTTPX/`pytest` y `k6`.

Para correlacionar ejecuciones o procesos **separados** bajo la misma traza:

```bash
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444
uv run qamesh runs trace 11111111222222223333333344444444
```
