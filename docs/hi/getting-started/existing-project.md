# मौजूदा प्रोजेक्ट पर सेटअप

आपको अपने मौजूदा टेस्ट दोबारा लिखने की **ज़रूरत नहीं** है। अपने सूट वैसे ही रखें और उन्हें एक ही `qamesh.yaml` से जोड़ दें।

## 1. QAMesh इंस्टॉल करें

=== "पूरा सेटअप (सभी एक्स्ट्रा के साथ)"

    ```bash
    git clone https://github.com/ChiranSwech/QAMesh.git
    cd QAMesh
    uv sync --all-extras --group dev
    uv run playwright install --only-shell chromium
    ```

=== "केवल कोर (हल्का)"

    ```bash
    uv pip install .
    ```

    कोर में पहले से YAML एक्ज़ीक्यूशन, SQLite परसिस्टेंस, स्टैंडअलोन HTML रिपोर्ट और नेटिव `mobile` WebSocket RPC सपोर्ट शामिल है।

## 2. अपने प्रोजेक्ट के रूट में `qamesh.yaml` जोड़ें

अपने मौजूदा टेस्ट सूट से मेल खाने वाला टैब चुनें:

=== "मौजूदा pytest सूट"

    ```yaml
    version: "1"
    project_name: "my-service-qa"
    environment: "qa"

    engines:
      api:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_api"]

      playwright:
        enabled: true
        options:
          mode: "pytest"
          base_url: "https://qa.example.com"
          pytest_paths: ["tests_web"]
    ```

=== "मौजूदा Playwright (TypeScript)"

    ```yaml
    version: "1"
    project_name: "my-web-qa"
    environment: "qa"

    engines:
      playwright:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "."
    ```

=== "मौजूदा Mobilewright (TypeScript)"

    ```yaml
    version: "1"
    project_name: "my-mobile-qa"
    environment: "qa"

    engines:
      mobile:
        enabled: true
        options:
          mode: "ts_bridge"
          ts_project_dir: "./mobile-e2e"
          mobilewright_config: "mobilewright.config.ts"
          ts_args: ["--workers=1"]
    ```

=== "मौजूदा k6 स्क्रिप्ट"

    ```yaml
    version: "1"
    project_name: "my-load-qa"
    environment: "staging"

    engines:
      k6:
        enabled: true
        options:
          base_url: "https://staging.example.com"
          profiles:
            - name: "smoke_load"
              script_path: "k6/smoke.js"
              vus: 5
              duration: "30s"
    ```

## 3. वैलिडेट करें और चलाएं

```bash
uv run qamesh validate-config --config qamesh.yaml
uv run qamesh run --report-format html --report-out .qamesh/report.html
```

`.qamesh/report.html` को सीधे किसी भी ब्राउज़र में खोलें।
