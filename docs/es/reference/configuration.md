# Configuración (`qamesh.yaml`)

QAMesh busca automáticamente `qamesh.yaml` o `qamesh.yml` en el directorio actual, o puedes pasar `--config path/to/qamesh.yaml`.

Las claves desconocidas se rechazan (`extra="forbid"`). Valida cualquier configuración con:

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## Esquema raíz

```yaml
version: "1"
project_name: "my-service-qa"
environment: "local"

storage:
  backend: "sqlite"
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 300.0
  cancel_grace_seconds: 5.0
  fail_fast: false
  worker_isolation: "thread" # thread | process
  isolated_engines: []

logging:
  level: "INFO" # DEBUG | INFO | WARNING | ERROR
  json_format: false

mcp:
  permission_profile: "execute" # read_only | execute | author
  host: "127.0.0.1"
  port: 8765
  max_evidence_bytes: 65536
  allow_command_overrides: false
  allow_insecure_remote: false
  allowed_origins: []
  allowed_hosts: []

engines: {}
notifiers: {}
providers: {}
```

## Sobrescritura mediante variables de entorno

| Variable | Sobrescribe |
| :--- | :--- |
| `QAMESH_PROJECT` | `project_name` |
| `QAMESH_ENV` | `environment` |
| `QAMESH_DB_PATH` | `storage.sqlite_path` |
| `QAMESH_ARTIFACTS_DIR` | `execution.artifacts_dir` |
| `QAMESH_LOG_LEVEL` | `logging.level` |
| `QAMESH_APPROVAL_TOKEN` | Token de aprobación de reparaciones fuera de banda |
| `QAMESH_APPROVER` | Nombre del aprobador declarado por el entorno del host |
| `QAMESH_AXE_SCRIPT_PATH` | Ruta personalizada al script de `axe-core` |
