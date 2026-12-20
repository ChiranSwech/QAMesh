# QAMesh

**Un único plano de control unificado de ejecución y evidencias para Web, Móvil, API, Accesibilidad, Rendimiento y Evaluaciones de IA.**

*Orientado a la IA, pero sin depender de ella.* La ejecución del núcleo, la normalización de eventos, la persistencia en SQLite y los informes HTML independientes funcionan de forma determinista, **sin claves de API de IA** ni pasos de compilación con Node.js.

---

## ¿Por qué QAMesh?

Los equipos ya usan herramientas especializadas: Playwright para web, Mobilewright para Android/iOS, `httpx`/`pytest` para API, `axe-core` para WCAG, Grafana `k6` para pruebas de carga y DeepEval/Ragas/Promptfoo para evaluaciones de IA. QAMesh las ejecuta todas con una única configuración `qamesh.yaml`, las vincula mediante el `trace_id` de W3C, lo guarda todo en SQLite y genera un único informe HTML autocontenido.

```mermaid
flowchart TB
    CLI["qamesh CLI (Zero-AI Core)"] --> Runner["ExecutionRunner & SessionLock"]
    MCP["qamesh MCP Server (IDE AI)"] --> Runner
    Runner --> Layers["Web · Mobile · API · Accessibility · k6 · AI Evals · Explore"]
    Layers --> Schema["EventSchemaV1 & Error Fingerprint"]
    Schema --> Store["SQLite WAL Store (qamesh.db)"]
    Store --> Reports["Standalone HTML · Live Dashboard · Markdown/JSON"]
    Store --> Notifiers["Slack · MS Teams · Jira · GitHub PR"]
```

## Empieza ya

- **¿Tienes un proyecto existente?** Sigue [Configuración en un proyecto existente](getting-started/existing-project.md) sin reescribir tus pruebas.
- **¿Es un proyecto nuevo?** Sigue [Empieza un proyecto nuevo](getting-started/new-project.md).
- **¿Dudas sobre los lenguajes?** Lee [Resumen y compatibilidad de lenguajes](getting-started/overview.md).
- **¿Quieres echar un vistazo rápido?** Ejecuta la [demo de la tienda en 10 segundos](getting-started/demo.md).
- **¿Prefieres preguntas y respuestas sencillas?** Consulta las [Preguntas frecuentes para ingenieros de QA](faq.md).

## Motores integrados

| Motor | Capa | Qué cubre |
| :--- | :--- | :--- |
| `playwright` | `web` | Escenarios YAML, fixtures de `pytest` o puente de Playwright con TypeScript |
| `mobile` | `mobile` | RPC por WebSocket nativo de `mobilecli` (Android/iOS) o puente de Mobilewright con TypeScript |
| `api` | `api` | Ejecutor HTTPX declarativo o fixture de `pytest` (`qamesh_httpx_client`) |
| `accessibility` | `accessibility` | `axe-core` / WCAG 2.1 AA integrado y comprobaciones de geometría del DOM (`overlap`, `clipping`, `touch_target`, `rtl`) |
| `k6` | `performance` | Orquestación de Grafana `k6`, series temporales NDJSON y puertas de umbral de SLA |
| `evals` | `ai_eval` | Comprobaciones deterministas sin claves, además de normalizadores de DeepEval, Ragas y Promptfoo |
| `explore` | `exploratory` | Explorar -> Capturar -> Compilar -> Reproducir, QA visual y propuestas de reparación sujetas a aprobación |
| `dummy` | `core` | Adaptador de referencia (`pass`, `fail`, `skip`, `mixed`) para comprobaciones sin conexión |
