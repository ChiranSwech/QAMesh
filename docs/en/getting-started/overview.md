# Overview & Language Support

## Does QAMesh Support Only Python Projects?

**No.** QAMesh itself runs on **Python 3.11–3.14**, but you can test **applications written in any language**:

- Java / Spring Boot
- C# / .NET
- Node.js / Express / Next.js / React
- Go, Rust, PHP, Ruby
- Python / FastAPI / Django
- Native Android and iOS apps

### Test Authoring Support

| Test Style | Supported Out of the Box? | Engine |
| :--- | :--- | :--- |
| Declarative YAML steps (no code) | Yes | `api`, `playwright`, `mobile`, `accessibility`, `k6`, `evals` |
| Python `pytest` suites | Yes | `api`, `playwright` |
| TypeScript Playwright (`npx playwright test`) | Yes (`ts_bridge`) | `playwright` |
| TypeScript Mobilewright (`npx mobilewright test`) | Yes (`ts_bridge`) | `mobile` |
| JavaScript Grafana `k6` load scripts | Yes | `k6` |
| Java Selenium, Cypress, RestAssured, etc. | Via custom plugin | `qamesh plugin scaffold` |

## Prerequisites

- **Python `>=3.11` (`3.11`–`3.14`)**
- **[`uv`](https://docs.astral.sh/uv/)** (recommended)

Optional external runtimes (install only what you use):

- **Playwright Web, Accessibility & Explore:** Chromium headless shell (`uv run playwright install --only-shell chromium`)
- **Mobilewright (`mobile`):**
    - *Native RPC mode:* `mobilecli` daemon on `ws://127.0.0.1:9321` (pure stdlib Python, no Node.js required)
    - *TypeScript bridge mode:* Node.js `20+` and an existing Mobilewright TS project
- **Performance (`k6`):** Grafana `k6` CLI on `PATH`
- **Optional React Dashboard (`dashboard/`):** Node.js `20+` and `pnpm`

## Check Your Environment

```bash
uv run qamesh doctor
uv run qamesh engines list
uv run qamesh notifiers list
```
