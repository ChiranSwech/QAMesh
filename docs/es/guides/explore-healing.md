# Explorar y autorreparación

El motor `explore` implementa `Explorar -> Capturar -> Compilar -> Reproducir`:

- Exploración multidispositivo por personas y comprobaciones de QA visual
- Compila los flujos visitados en borradores de pruebas `pytest` o YAML
- Genera propuestas de reparación de selectores transparentes y **nunca silenciosas** (`- original_selector` / `+ proposed_selector` con puntuaciones de confianza)

## Flujo de aprobación de reparaciones

QAMesh **nunca** oculta en silencio un selector roto ni modifica tus pruebas automáticamente. Las propuestas de reparación siguen una máquina de estados estricta de dos pasos:

```text
pending_approval -> approved -> applied | rejected
```

Revisa y aprueba una propuesta desde la CLI:

```bash
uv run qamesh explore approve <proposal_file>
```

Para aplicar una propuesta aprobada, pasa `--apply` y `--target-file` apuntando a un archivo de pruebas permitido (dentro de `tests/`, `test/`, `e2e/`, `qa/`, `suites/`, `drafts/` o `generated/`). Los archivos originales se respaldan automáticamente en `.qamesh/healing-backups/`.

En CI o en flujos MCP automatizados, la aprobación requiere un token fuera de banda que coincida con `QAMESH_APPROVAL_TOKEN` o `mcp.approval_token`.
