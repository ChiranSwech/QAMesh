# कॉन्फ़िगरेशन (`qamesh.yaml`)

QAMesh मौजूदा डायरेक्टरी में अपने-आप `qamesh.yaml` या `qamesh.yml` खोजता है, या आप `--config path/to/qamesh.yaml` दे सकते हैं।

अज्ञात कुंजियां अस्वीकार कर दी जाती हैं (`extra="forbid"`)। किसी भी कॉन्फ़िग को इससे वैलिडेट करें:

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## रूट स्कीमा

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

## एनवायरमेंट वेरिएबल ओवरराइड

| वेरिएबल | किसे ओवरराइड करता है |
| :--- | :--- |
| `QAMESH_PROJECT` | `project_name` |
| `QAMESH_ENV` | `environment` |
| `QAMESH_DB_PATH` | `storage.sqlite_path` |
| `QAMESH_ARTIFACTS_DIR` | `execution.artifacts_dir` |
| `QAMESH_LOG_LEVEL` | `logging.level` |
| `QAMESH_APPROVAL_TOKEN` | आउट-ऑफ़-बैंड हीलिंग अप्रूवल टोकन |
| `QAMESH_APPROVER` | होस्ट एनवायरमेंट द्वारा घोषित अप्रूवर का नाम |
| `QAMESH_AXE_SCRIPT_PATH` | कस्टम `axe-core` स्क्रिप्ट का पाथ |
