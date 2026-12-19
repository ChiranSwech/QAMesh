# Resumen y compatibilidad de lenguajes

## ¿QAMesh solo admite proyectos en Python?

**No.** QAMesh en sí se ejecuta en **Python 3.11–3.14**, pero puedes probar **aplicaciones escritas en cualquier lenguaje**:

- Java / Spring Boot
- C# / .NET
- Node.js / Express / Next.js / React
- Go, Rust, PHP, Ruby
- Python / FastAPI / Django
- Aplicaciones nativas de Android e iOS

### Compatibilidad para escribir pruebas

| Estilo de prueba | ¿Compatible de serie? | Motor |
| :--- | :--- | :--- |
| Pasos YAML declarativos (sin código) | Sí | `api`, `playwright`, `mobile`, `accessibility`, `k6`, `evals` |
| Suites de Python `pytest` | Sí | `api`, `playwright` |
| Playwright con TypeScript (`npx playwright test`) | Sí (`ts_bridge`) | `playwright` |
| Mobilewright con TypeScript (`npx mobilewright test`) | Sí (`ts_bridge`) | `mobile` |
| Scripts de carga de Grafana `k6` en JavaScript | Sí | `k6` |
| Java Selenium, Cypress, RestAssured, etc. | Mediante un plugin personalizado | `qamesh plugin scaffold` |

## Requisitos previos

- **Python `>=3.11` (`3.11`–`3.14`)**
- **[`uv`](https://docs.astral.sh/uv/)** (recomendado)

Entornos de ejecución externos opcionales (instala solo lo que uses):

- **Playwright Web, Accesibilidad y Explore:** shell headless de Chromium (`uv run playwright install --only-shell chromium`)
- **Mobilewright (`mobile`):**
    - *Modo RPC nativo:* demonio `mobilecli` en `ws://127.0.0.1:9321` (Python puro con biblioteca estándar, sin necesidad de Node.js)
    - *Modo puente TypeScript:* Node.js `20+` y un proyecto TypeScript de Mobilewright existente
- **Rendimiento (`k6`):** CLI de Grafana `k6` en el `PATH`
- **Panel de React opcional (`dashboard/`):** Node.js `20+` y `pnpm`

## Comprueba tu entorno

```bash
uv run qamesh doctor
uv run qamesh engines list
uv run qamesh notifiers list
```
