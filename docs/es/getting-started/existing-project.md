# Configuración en un proyecto existente

**No** necesitas reescribir tus pruebas existentes. Conserva tus suites y envuélvelas con un único `qamesh.yaml`.

## 1. Instala QAMesh

=== "Instalación completa (todos los extras)"

    ```bash
    git clone https://github.com/ChiranSwech/QAMesh.git
    cd QAMesh
    uv sync --all-extras --group dev
    uv run playwright install --only-shell chromium
    ```

=== "Solo el núcleo (ligera)"

    ```bash
    uv pip install .
    ```

    El núcleo ya incluye ejecución de YAML, persistencia en SQLite, informes HTML independientes y compatibilidad nativa con RPC por WebSocket para `mobile`.

## 2. Añade `qamesh.yaml` a la raíz de tu proyecto

Elige la pestaña que corresponda a tu suite de pruebas existente:

=== "Suites de pytest existentes"

    ```yaml
    version: "1"
    project_name: "my-service-qa"
    environment: "qa"

    engines:
      api:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_api"]

      playwright:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_web"]
    ```

=== "Playwright (TypeScript) existente"

    ```yaml
    version: "1"
    project_name: "my-web-qa"
    environment: "qa"

    engines:
      playwright:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "."
    ```

=== "Mobilewright (TypeScript) existente"

    ```yaml
    version: "1"
    project_name: "my-mobile-qa"
    environment: "qa"

    engines:
      mobile:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "./mobile-e2e"
          mobilewright_config: "mobilewright.config.ts"
          ts_args: ["--workers=1"]
    ```

=== "Scripts de k6 existentes"

    ```yaml
    version: "1"
    project_name: "my-load-qa"
    environment: "staging"

    engines:
      k6:
        enabled: true
        options:
          base_url: "https://staging.example.com"
          profiles:
            - name: "smoke_load"
              script_path: "k6/smoke.js"
              vus: 5
              duration: "30s"
    ```

## 3. Valida y ejecuta

```bash
uv run qamesh validate-config --config qamesh.yaml
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

Abre `.qamesh/report.html` directamente en cualquier navegador.
