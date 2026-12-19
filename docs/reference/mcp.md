# MCP Server (IDE AI Control Plane)

Install the optional MCP extra (`qamesh[mcp]`) to expose deterministic discovery, execution, failure investigation, and cross-layer correlation to IDE AI assistants.

## Start the Server

=== "Local stdio"

    ```bash
    uv run qamesh mcp serve
    ```

=== "Shared HTTP (with Host allowlist & Bearer token)"

    ```bash
    uv run qamesh mcp serve --transport streamable-http --host 0.0.0.0 --port 8765 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
    ```

## Example `.mcp.json`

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

## Permission Profiles

Set `mcp.permission_profile` in `qamesh.yaml`:

- **`read_only`:** Inspection, trends, flakiness, route discovery, and failure clustering only.
- **`execute`:** Runs suites/tests/a11y/`k6`/evals/exploration and non-overwriting report generation.
- **`author`:** Allows writing compiled test drafts to approved test directories and applying healing proposals with an out-of-band `approval_token`.
