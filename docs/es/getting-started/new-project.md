# Empieza un proyecto nuevo

Empieza con poco, con comprobaciones YAML declarativas, y añade más capas o suites de `pytest` a medida que tu aplicación crezca.

## 1. Instala QAMesh y verifica

```bash
uv pip install .
uv run qamesh doctor
```

Si piensas ejecutar comprobaciones de navegador o de accesibilidad, instala Chromium:

```bash
uv run playwright install --only-shell chromium
```

## 2. Crea `qamesh.yaml`

Crea este archivo en la raíz de tu proyecto:

```yaml
version: "1"
project_name: "new-shop-app"
environment: "local"

storage:
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 120.0
  fail_fast: false

engines:
  api:
    enabled: true
    options:
      mode: "httpx"
      base_url: "http://127.0.0.1:8080"
      requests:
        - name: "health_check"
          method: "GET"
          url: "/api/health"
          expected_status: 200
```

## 3. Valida tu configuración

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## 4. Ejecuta y abre tu primer informe

```bash
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

Haz doble clic en `.qamesh/report.html` para inspeccionar los resultados, los tiempos y las cargas útiles HTTP con datos sensibles ocultos.

## Próximos pasos

- Añade comprobaciones de navegador con [Web (Playwright)](../guides/web-playwright.md).
- Añade comprobaciones móviles con [Mobile (Mobilewright)](../guides/mobile-mobilewright.md).
- Añade auditorías WCAG con [Accesibilidad](../guides/accessibility.md).
- Conecta Slack, Teams, Jira o los comentarios de PR de GitHub en [CI/CD y notificadores](../reports/ci-and-notifiers.md).
