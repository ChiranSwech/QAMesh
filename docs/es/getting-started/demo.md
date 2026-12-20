# Ejecuta la demo en 10 segundos

QAMesh incluye un espacio de trabajo de demostración completo y ejecutable de una tienda en `examples/storefront-qa/`, con interfaz HTTP, API REST y las suites `playwright`, `api`, `accessibility`, `k6`, `evals`, `explore` y `pytest`.

## Ejecútala

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

## Inspecciona el informe

Abre directamente en cualquier navegador el informe HTML independiente que se ha generado:

```text
examples/storefront-qa/.qamesh/report-bundle/report.html
```

Verás:

- Una franja de KPI de salud de la versión y gráficos de desglose por estado
- Capturas de pantalla web integradas e intercambios HTTP de solicitud/respuesta con datos sensibles ocultos
- Carriles de correlación por `trace_id` de W3C entre las distintas capas
- Tarjetas de información por dominio para Accesibilidad, Rendimiento y Evaluaciones de IA
