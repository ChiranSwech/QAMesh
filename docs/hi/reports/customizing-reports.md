# रिपोर्ट को कस्टमाइज़ करें

## आज आप क्या कस्टमाइज़ कर सकते हैं

सोर्स कोड में कोई बदलाव किए बिना, आप इनकी मदद से रिपोर्ट को अपने प्रोजेक्ट के अनुसार ढाल सकते हैं:

| सेटिंग | कैसे |
| :--- | :--- |
| प्रोजेक्ट लेबल | `qamesh.yaml` में `project_name` (या `QAMESH_PROJECT`) |
| एनवायरमेंट लेबल | `qamesh.yaml` में `environment` (या `QAMESH_ENV`) |
| रिपोर्ट फ़ॉर्मेट | `--report-format html\|markdown\|json\|text` या `--format` |
| आउटपुट फ़ाइल / फ़ोल्डर | `--report-out <path>` या `--out <path>` |
| हिस्ट्री विंडो | `qamesh report export` पर `--limit <N>` |
| टेस्ट का दायरा | `--engine <name>`, `--suite <name>`, `--filter <text>` |
| अलर्ट चैनल | Slack, MS Teams, Jira और GitHub PR के लिए `notifiers:` |
| रिमोट सुरक्षा | `qamesh report serve` पर `--allowed-host` और `--auth-token` |

## मौजूदा सीमाएं

`qamesh.yaml` सख़्त वैलिडेशन (`extra="forbid"`) का उपयोग करता है। आज इसमें इनके लिए बिल्ट-इन कॉन्फ़िग कुंजियां **नहीं** हैं:

- कस्टम लोगो या ब्रांडिंग रंग
- कस्टम कॉलम या कुछ टैब छिपाना
- सीधे PDF एक्सपोर्ट

## पूरी तरह कस्टम रिपोर्ट बनाना

अगर आपको कस्टम एग्ज़ीक्यूटिव रिपोर्ट चाहिए (PDF, Excel, Confluence या कस्टम HTML):

1. स्ट्रक्चर्ड डेटा एक्सपोर्ट करें:

    ```bash
    uv run qamesh runs report <run_id> --format json --output summary.json
    ```

2. `summary.json` को अपनी स्क्रिप्ट से पढ़ें (या `.qamesh/qamesh.db` को सीधे क्वेरी करें)।
3. फ़ोर्क किए गए HTML की स्टाइलिंग के लिए `src/qamesh/core/reporting/templates/standalone_report.html` या `dashboard/` के अंतर्गत वैकल्पिक React UI को एडिट करें।
