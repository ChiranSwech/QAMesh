# AI Evaluations (`evals`)

The `evals` engine normalizes AI/LLM quality checks into QAMesh reports. It works **with zero API keys** in `deterministic` mode (`token_f1`, `context_groundedness`, exact match) and can also ingest DeepEval, Ragas, and Promptfoo outputs.

## Deterministic Mode (No API Key Required)

```yaml
engines:
  evals:
    enabled: true
    options:
      mode: "deterministic"
      pass_threshold: 0.75
      cases:
        - name: "warranty_rag_answer"
          prompt: "What warranty covers Mesh Router Pro?"
          actual_output: "Includes a 3-year hardware warranty and 30-day returns."
          expected_output: "Includes a 3-year hardware warranty and 30-day returns."
          retrieval_context:
            - "All Mesh Router Pro orders include a 3-year hardware warranty and 30-day return window."
```

## Integrating External Eval Tools

Point `evals.options` to existing report files or configs:

- `deepeval_report_path`
- `ragas_report_path`
- `promptfoo_config`
- `promptfoo_report_path`
