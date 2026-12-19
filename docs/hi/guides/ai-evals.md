# AI इवैल्यूएशन (`evals`)

`evals` इंजन AI/LLM क्वालिटी चेक को QAMesh रिपोर्ट के एक समान फ़ॉर्मेट में बदलता है। यह `deterministic` मोड (`token_f1`, `context_groundedness`, एक्ज़ैक्ट मैच) में **बिना किसी API कुंजी के** काम करता है, और DeepEval, Ragas तथा Promptfoo के आउटपुट भी ले सकता है।

## डिटरमिनिस्टिक मोड (API कुंजी की ज़रूरत नहीं)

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

## बाहरी इवैल्यूएशन टूल को इंटीग्रेट करना

`evals.options` को अपनी मौजूदा रिपोर्ट फ़ाइलों या कॉन्फ़िग की ओर इंगित करें:

- `deepeval_report_path`
- `ragas_report_path`
- `promptfoo_config`
- `promptfoo_report_path`
