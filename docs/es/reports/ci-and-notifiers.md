# CI/CD y notificadores

## Códigos de salida

QAMesh usa los códigos de salida estándar de CI:

| Código | Significado |
| :--- | :--- |
| `0` | Superado (`passed` / `warn` / `skipped`) |
| `1` | Fallo de aserción de prueba o de umbral de SLA |
| `2` | Error de configuración, validación o ejecución del motor |
| `130` | Interrumpido por `SIGINT` (`Ctrl+C`) o `SIGTERM` |

## Ejemplo de paso de GitHub Actions

```yaml
- name: Run QAMesh suite
  run: uv run qamesh run --report-format html --report-out .qamesh/report.html

- name: Upload HTML report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: qamesh-report
    path: .qamesh/report.html
```

## Notificadores (`qamesh.notifiers`)

Configura las notificaciones posteriores a la ejecución en `notifiers:` dentro de `qamesh.yaml`. Todos los notificadores admiten `notify_on: always | on_failure | on_error`.

| Notificador | Opciones clave | Comportamiento |
| :--- | :--- | :--- |
| `slack` | `webhook_url`, `notify_on` | Publica tarjetas de resumen con Block Kit |
| `teams` | `webhook_url`, `notify_on` | Publica Tarjetas adaptables v1.4 de MS Teams |
| `jira` | `project_key`, `email` + `api_token` (o `bearer_token`), `notify_on` | Crea incidencias sin duplicados mediante la etiqueta `error_fingerprint` |
| `github` | `token`, `notify_on` | Mantiene un comentario de resumen fijo en la PR |

Lista los notificadores registrados:

```bash
uv run qamesh notifiers list
```

!!! warning "Mantén los secretos fuera de git"
    No subas tokens ni URL de webhook reales a `qamesh.yaml`. Los valores secretos se ocultan automáticamente como `***REDACTED***` en los registros, en SQLite y en los informes.
