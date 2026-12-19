# Comandos de la CLI

| Comando | Propósito |
| :--- | :--- |
| `qamesh version` | Muestra la versión de QAMesh instalada |
| `qamesh doctor` | Comprueba Python, la configuración, el almacén SQLite y los entornos de ejecución opcionales |
| `qamesh validate-config` | Valida `qamesh.yaml` y oculta los secretos |
| `qamesh engines list` | Lista los adaptadores de motor registrados |
| `qamesh notifiers list` | Lista los plugins de notificación registrados |
| `qamesh run` | Ejecuta uno o más motores y guarda los eventos en SQLite |
| `qamesh runs list` | Lista las ejecuciones recientes almacenadas |
| `qamesh runs show <run_id>` | Inspecciona el resumen y los fallos de una ejecución |
| `qamesh runs recover` | Recupera registros `running` huérfanos y obsoletos |
| `qamesh runs report <run_id>` | Genera un informe en formato `text`, `markdown`, `json` o `html` |
| `qamesh runs trace <trace_id>` | Muestra el informe de correlación de trazas W3C entre capas |
| `qamesh runs flakes` | Analiza las transiciones cronológicas de superado, fallido y error |
| `qamesh plan risk` | Clasifica y selecciona pruebas según los archivos modificados |
| `qamesh report serve` | Inicia un servidor de panel interactivo local o remoto |
| `qamesh report export` | Exporta un paquete estático de varios archivos o HTML en un solo archivo con `--single-file` |
| `qamesh explore approve` | Revisa, aprueba o aplica una propuesta de reparación |
| `qamesh mcp serve` | Inicia el servidor MCP (`stdio` o `streamable-http`) |
| `qamesh plugin scaffold` | Genera la estructura base de un plugin de motor o notificador de terceros |

## Opciones habituales de `qamesh run`

| Opción | Abreviatura | Propósito |
| :--- | :--- | :--- |
| `--engine` | `-e` | Nombre del motor que se ejecutará (repetible) |
| `--suite` | `-s` | Etiqueta lógica de la suite (por defecto: `default`) |
| `--filter` | `-k` | Filtro por subcadena del nombre de la prueba, sin distinguir mayúsculas |
| `--option` | `-o` | Sobrescribe una opción del motor (`engine.key=value`, repetible) |
| `--trace-id` | | ID de traza W3C de 32 caracteres hexadecimales para correlacionar ejecuciones separadas |
| `--timeout` | | Tiempo de espera global en segundos |
| `--report-format` | | `text` \| `markdown` \| `json` \| `html` |
| `--report-out` | | Escribe el informe directamente en un archivo |
| `--config` | `-c` | Ruta a `qamesh.yaml` |
| `--json` | | Emite la ejecución y los eventos normalizados como JSON |
