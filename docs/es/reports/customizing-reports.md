# Personalizar informes

## Qué puedes personalizar hoy

Sin cambiar nada del código fuente, puedes adaptar los informes a tu proyecto con:

| Ajuste | Cómo |
| :--- | :--- |
| Etiqueta del proyecto | `project_name` en `qamesh.yaml` (o `QAMESH_PROJECT`) |
| Etiqueta del entorno | `environment` en `qamesh.yaml` (o `QAMESH_ENV`) |
| Formato del informe | `--report-format html\|markdown\|json\|text` o `--format` |
| Archivo o carpeta de salida | `--report-out <path>` o `--out <path>` |
| Ventana de historial | `--limit <N>` en `qamesh report export` |
| Alcance de las pruebas | `--engine <name>`, `--suite <name>`, `--filter <text>` |
| Canales de alerta | `notifiers:` para Slack, MS Teams, Jira y PR de GitHub |
| Seguridad remota | `--allowed-host` y `--auth-token` en `qamesh report serve` |

## Limitaciones actuales

`qamesh.yaml` usa validación estricta (`extra="forbid"`). Hoy **no** tiene claves de configuración integradas para:

- Logotipos o colores de marca personalizados
- Columnas personalizadas u ocultar pestañas concretas
- Exportación directa a PDF

## Crear un informe totalmente personalizado

Si necesitas un informe ejecutivo personalizado (PDF, Excel, Confluence o HTML a medida):

1. Exporta los datos estructurados:

    ```bash
    uv run qamesh runs report <run_id> --format json --output summary.json
    ```

2. Lee `summary.json` (o consulta `.qamesh/qamesh.db` directamente) con tu propio script.
3. Para modificar el estilo del HTML en una bifurcación, edita `src/qamesh/core/reporting/templates/standalone_report.html` o la interfaz opcional de React en `dashboard/`.
