# Explore & Self-Healing

The `explore` engine implements `Explore -> Capture -> Compile -> Replay`:

- Multi-device persona exploration and Visual QA checks
- Compiles visited flows into draft `pytest` or YAML tests
- Generates transparent, **non-silent** selector healing proposals (`- original_selector` / `+ proposed_selector` with confidence scores)

## Healing Approval Workflow

QAMesh **never** silently hides a broken selector or patches your tests automatically. Healing proposals follow a strict two-step state machine:

```text
pending_approval -> approved -> applied | rejected
```

Review and approve a proposal from the CLI:

```bash
uv run qamesh explore approve <proposal_file>
```

To apply an approved proposal, pass `--apply` and `--target-file` pointing to an allowed test file (under `tests/`, `test/`, `e2e/`, `qa/`, `suites/`, `drafts/`, or `generated/`). Original files are backed up automatically under `.qamesh/healing-backups/`.

In CI or automated MCP flows, approval requires an out-of-band token matching `QAMESH_APPROVAL_TOKEN` or `mcp.approval_token`.
