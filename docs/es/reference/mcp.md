# Servidor MCP (plano de control de IA para IDE)

Instala el extra opcional de MCP (`qamesh[mcp]`) para exponer a los asistentes de IA del IDE el descubrimiento determinista, la ejecución, la investigación de fallos y la correlación entre capas.

## Inicia el servidor

=== "stdio local"

    ```bash
    uv run qamesh mcp serve
    ```

=== "HTTP compartido (con lista de hosts permitidos y token Bearer)"

    ```bash
    uv run qamesh mcp serve --transport streamable-http --host 0.0.0.0 --port 8765 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
    ```

## Ejemplo de `.mcp.json`

```json
{
  "mcpServers": {
    "qamesh": {
      "command": "uv",
      "args": ["run", "qamesh", "mcp", "serve", "--config", "qamesh.yaml"]
    }
  }
}
```

## Perfiles de permisos

Define `mcp.permission_profile` en `qamesh.yaml`:

- **`read_only`:** solo inspección, tendencias, inestabilidad de pruebas, descubrimiento de rutas y agrupación de fallos.
- **`execute`:** ejecuta suites, pruebas, accesibilidad, `k6`, evaluaciones y exploración, y genera informes sin sobrescribir.
- **`author`:** permite escribir borradores de pruebas compiladas en directorios de pruebas aprobados y aplicar propuestas de reparación con un `approval_token` fuera de banda.
