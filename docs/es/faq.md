# Preguntas frecuentes (guía sencilla para ingenieros de QA)

Esta página usa frases cortas y palabras sencillas. Ayuda a los equipos de QA a empezar rápido.

## 1. ¿Qué es QAMesh?

QAMesh es una sola herramienta para muchos tipos de pruebas.
Ejecuta pruebas web, de API, de móvil, de velocidad y de IA.
Guarda todos los resultados en un solo archivo.
Crea un informe fácil de leer para tu equipo.

## 2. ¿Funciona solo con Python o con cualquier lenguaje?

Prueba aplicaciones en **cualquier** lenguaje (Java, C#, Node, Go, PHP, Ruby, Python, Android, iOS).

QAMesh en sí necesita Python 3.11 o superior para funcionar.
Para escribir pruebas, funciona de serie con:

- **Archivos YAML** (sin necesidad de código)
- **Python** (pruebas de `pytest`)
- **TypeScript** (pruebas web de Playwright)
- **TypeScript** (pruebas móviles de Mobilewright)
- **JavaScript** (pruebas de carga de `k6`)

Para otras herramientas como Java Selenium, Cypress o RestAssured, añade un plugin pequeño con `qamesh plugin scaffold`.

## 3. ¿Cómo lo configuro hoy en mi propio proyecto?

No borres tus pruebas antiguas. Consérvalas.

1. Instala QAMesh (`uv pip install .` o `uv sync --all-extras --group dev`).
2. Añade un archivo `qamesh.yaml` en la carpeta de tu proyecto.
3. Apúntalo a la URL de tu aplicación y a las carpetas de tus pruebas antiguas.
4. Comprueba el archivo con `uv run qamesh validate-config --config qamesh.yaml`.
5. Ejecútalo con `uv run qamesh run`.

Consulta [Configuración en un proyecto existente](getting-started/existing-project.md) para ver ejemplos listos para copiar y pegar.

## 4. ¿Cómo lo configuro en un proyecto completamente nuevo?

Empieza con poco. Añade una comprobación de estado de la API en `qamesh.yaml`. Ejecuta `uv run qamesh run --report-format html --report-out .qamesh/report.html`. Abre el archivo HTML en tu navegador.

Consulta [Empieza un proyecto nuevo](getting-started/new-project.md).

## 5. ¿Cómo genero un informe de pruebas?

- **Un solo archivo HTML:** `uv run qamesh run --report-format html --report-out .qamesh/report.html`
- **Archivo HTML de varias ejecuciones:** `uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html`
- **Vista web en vivo:** `uv run qamesh report serve --port 8780`
- **Paquete en carpeta:** `uv run qamesh report export --out .qamesh/report-bundle`
- **Texto / Markdown / JSON:** `uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md`

## 6. ¿Cómo cambio el informe según las necesidades de mi proyecto?

Puedes definir `project_name`, `environment`, el formato, la ruta de salida, el historial de ejecuciones con `--limit`, los filtros por motor o nombre, y las alertas de Slack, Teams, Jira y GitHub.

`qamesh.yaml` todavía no tiene claves para logotipos, colores o columnas personalizados. Para un aspecto personalizado, exporta JSON con `--format json` y crea tu propia vista.

Consulta [Personalizar informes](reports/customizing-reports.md).

## 7. ¿Necesito una clave de API de IA?

**No.** El núcleo de QAMesh funciona sin ninguna clave de IA. Ejecutar pruebas, guardar datos y crear informes HTML funciona sin conexión.

## 8. ¿Están seguras mis contraseñas y claves en los registros y los informes?

Sí. QAMesh oculta los secretos (tokens, contraseñas, cabeceras `Bearer` y rutas secretas) como `***REDACTED***` antes de guardarlos en SQLite o en los informes.

## 9. ¿Cómo encuentro pruebas inestables?

Ejecuta:

```bash
uv run qamesh runs flakes --limit 30
```

Cuenta cuántas veces cada prueba alternó entre superada y fallida.

## 10. ¿Cómo soluciono rápido los errores de configuración más comunes?

1. Ejecuta `uv run qamesh doctor` para detectar herramientas que faltan.
2. Ejecuta `uv run qamesh validate-config --config qamesh.yaml` para detectar claves YAML incorrectas.
3. Ejecuta `uv run qamesh engines list` para ver los motores cargados.
4. Revisa el código de salida: `0` superado, `1` fallo de prueba, `2` error de configuración, `130` detenido por el usuario.
