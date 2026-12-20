# नया प्रोजेक्ट शुरू करें

डिक्लेरेटिव YAML चेक से छोटी शुरुआत करें, फिर ऐप के बढ़ने के साथ और लेयर या `pytest` सूट जोड़ें।

## 1. QAMesh इंस्टॉल करें और जांचें

```bash
uv pip install .
uv run qamesh doctor
```

अगर आप ब्राउज़र या एक्सेसिबिलिटी चेक चलाने की योजना बना रहे हैं, तो Chromium इंस्टॉल करें:

```bash
uv run playwright install --only-shell chromium
```

## 2. `qamesh.yaml` बनाएं

यह फ़ाइल अपने प्रोजेक्ट के रूट में बनाएं:

```yaml
version: "1"
project_name: "new-shop-app"
environment: "local"

storage:
  sqlite_path: ".qamesh/qamesh.db"

execution:
  artifacts_dir: ".qamesh/artifacts"
  default_timeout_seconds: 120.0
  fail_fast: false

engines:
  api:
    enabled: true
    options:
      mode: "httpx"
      base_url: "http://127.0.0.1:8080"
      requests:
        - name: "health_check"
          method: "GET"
          url: "/api/health"
          expected_status: 200
```

## 3. अपना कॉन्फ़िग वैलिडेट करें

```bash
uv run qamesh validate-config --config qamesh.yaml
```

## 4. चलाएं और अपनी पहली रिपोर्ट खोलें

```bash
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

नतीजे, समय और संवेदनशील जानकारी छिपाए गए HTTP पेलोड देखने के लिए `.qamesh/report.html` पर डबल-क्लिक करें।

## अगले कदम

- [वेब (Playwright)](../guides/web-playwright.md) के साथ ब्राउज़र चेक जोड़ें।
- [मोबाइल (Mobilewright)](../guides/mobile-mobilewright.md) के साथ मोबाइल चेक जोड़ें।
- [एक्सेसिबिलिटी](../guides/accessibility.md) के साथ WCAG ऑडिट जोड़ें।
- [CI/CD और नोटिफ़ायर](../reports/ci-and-notifiers.md) में Slack, Teams, Jira या GitHub PR कमेंट कनेक्ट करें।
