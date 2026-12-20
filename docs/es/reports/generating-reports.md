# Genera y consulta informes

Cada ejecución se almacena en SQLite (`.qamesh/qamesh.db` por defecto), con artefactos con hash en `.qamesh/artifacts/<run_id>/<engine>/`.

## 1. Informe HTML independiente de un solo archivo (listo para `file://`)

Genera un único archivo `.html` portátil y sin CDN, con telemetría integrada, cargas útiles HTTP con datos sensibles ocultos, gráficos SVG y capturas de pantalla incrustadas en base64.

```bash
# Genéralo justo después de una ejecución de pruebas
uv run qamesh run --engine api --engine playwright --report-format html --report-out .qamesh/report.html

# Genéralo a partir de cualquier ejecución anterior
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html

# Exporta una instantánea de varias ejecuciones (las últimas 30)
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html
```

## 2. Panel interactivo en vivo

```bash
# Servidor local
uv run qamesh report serve --port 8780

# Servidor remoto con lista de hosts permitidos y autenticación Bearer
uv run qamesh report serve --host 0.0.0.0 --port 8780 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
```

## 3. Paquete estático de varios archivos

```bash
uv run qamesh report export --out .qamesh/report-bundle
```

## 4. Terminal, Markdown y JSON

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

## Cinco vistas del informe

1. **Resumen:** veredicto de la versión, franja de KPI, latencia P95, gráfico de tendencias, pruebas más lentas, grupos de fallos e inestabilidad.
2. **Suites y explorador:** árbol filtrable `Capa -> Motor -> Suite -> Caso de prueba`, intercambios HTTP, Copiar cURL, registros y visor ampliado de capturas de pantalla.
3. **Traza y cronología:** diagrama de Gantt en tiempo real y carril de correlación W3C entre capas con insignias `MATCH`.
4. **Información por dominio:** tarjetas de resultados que se muestran automáticamente para intercambios HTTP, matriz de dispositivos y ventanas, WCAG, puertas de SLA de `k6`, evaluaciones de IA y reparaciones de explore.
5. **Comparar ejecuciones:** diferencias entre la ejecución base A y la ejecución destino B, que resaltan regresiones, correcciones, pruebas añadidas o eliminadas y variaciones de duración `> +200 ms`.
