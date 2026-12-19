# ओवरव्यू और भाषा सपोर्ट

## क्या QAMesh केवल Python प्रोजेक्ट को सपोर्ट करता है?

**नहीं।** QAMesh खुद **Python 3.11–3.14** पर चलता है, लेकिन आप **किसी भी भाषा में लिखे गए एप्लिकेशन** को टेस्ट कर सकते हैं:

- Java / Spring Boot
- C# / .NET
- Node.js / Express / Next.js / React
- Go, Rust, PHP, Ruby
- Python / FastAPI / Django
- नेटिव Android और iOS ऐप

### टेस्ट लिखने का सपोर्ट

| टेस्ट स्टाइल | क्या बिना किसी अतिरिक्त सेटअप के सपोर्टेड है? | इंजन |
| :--- | :--- | :--- |
| डिक्लेरेटिव YAML स्टेप (बिना कोड के) | हाँ | `api`, `playwright`, `mobile`, `accessibility`, `k6`, `evals` |
| Python `pytest` सूट | हाँ | `api`, `playwright` |
| TypeScript Playwright (`npx playwright test`) | हाँ (`ts_bridge`) | `playwright` |
| TypeScript Mobilewright (`npx mobilewright test`) | हाँ (`ts_bridge`) | `mobile` |
| JavaScript Grafana `k6` लोड स्क्रिप्ट | हाँ | `k6` |
| Java Selenium, Cypress, RestAssured आदि | कस्टम प्लगइन के ज़रिए | `qamesh plugin scaffold` |

## पूर्वापेक्षाएँ

- **Python `>=3.11` (`3.11`–`3.14`)**
- **[`uv`](https://docs.astral.sh/uv/)** (अनुशंसित)

वैकल्पिक बाहरी रनटाइम (केवल वही इंस्टॉल करें जिसका आप उपयोग करते हैं):

- **Playwright वेब, एक्सेसिबिलिटी और Explore:** Chromium हेडलेस शेल (`uv run playwright install --only-shell chromium`)
- **Mobilewright (`mobile`):**
    - *नेटिव RPC मोड:* `ws://127.0.0.1:9321` पर `mobilecli` डेमन (शुद्ध stdlib Python, Node.js की ज़रूरत नहीं)
    - *TypeScript ब्रिज मोड:* Node.js `20+` और एक मौजूदा Mobilewright TS प्रोजेक्ट
- **परफ़ॉर्मेंस (`k6`):** `PATH` में Grafana `k6` CLI
- **वैकल्पिक React डैशबोर्ड (`dashboard/`):** Node.js `20+` और `pnpm`

## अपना एनवायरमेंट जांचें

```bash
uv run qamesh doctor
uv run qamesh engines list
uv run qamesh notifiers list
```
