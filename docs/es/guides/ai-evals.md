# Evaluaciones de IA (`evals`)

El motor `evals` normaliza las comprobaciones de calidad de IA y LLM en los informes de QAMesh. Funciona **sin ninguna clave de API** en modo `deterministic` (`token_f1`, `context_groundedness`, coincidencia exacta) y también puede ingerir resultados de DeepEval, Ragas y Promptfoo.

## Modo determinista (no requiere clave de API)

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

## Integración con herramientas de evaluación externas

Apunta `evals.options` a archivos de informe o configuraciones que ya tengas:

- `deepeval_report_path`
- `ragas_report_path`
- `promptfoo_config`
- `promptfoo_report_path`
