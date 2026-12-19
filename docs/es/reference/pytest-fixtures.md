# Fixtures de `pytest` integrados

Cuando `api` o `playwright` se ejecutan con `mode: "pytest"`, QAMesh carga automáticamente `qamesh.engines.pytest_plugin`.

| Fixture | Propósito |
| :--- | :--- |
| `qamesh_base_url` | URL base de destino configurada |
| `qamesh_httpx_client` | Cliente HTTPX con cabeceras `traceparent` automáticas y ocultación de secretos |
| `qamesh_page` | `Page` de Playwright conectada a las capturas de pantalla, trazas y registros de QAMesh |
| `qamesh_browser_context` | Contexto de navegador de Playwright subyacente |
| `qamesh_audit_accessibility` | Ejecuta comprobaciones de WCAG y geometría del DOM en la sesión sobre una página activa |
| `qamesh_run_id` | ID de la ejecución actual |
| `qamesh_trace_id` | `trace_id` de W3C actual de 32 caracteres hexadecimales |
| `qamesh_span_id` | `span_id` de la prueba actual |
| `qamesh_traceparent` | Valor de la cabecera `traceparent` de W3C con formato |
| `qamesh_trace_headers` | Diccionario de cabeceras de traza listo para pasar a clientes HTTP |
| `qamesh_artifacts_dir` | Ruta del directorio de artefactos de la ejecución y el motor |
