# QAMesh

**वेब, मोबाइल, API, एक्सेसिबिलिटी, परफ़ॉर्मेंस और AI इवैल्यूएशन के लिए एक एकीकृत एक्ज़ीक्यूशन और एविडेंस कंट्रोल प्लेन।**

*AI-फ़र्स्ट, AI-निर्भर नहीं।* कोर एक्ज़ीक्यूशन, इवेंट नॉर्मलाइज़ेशन, SQLite परसिस्टेंस और स्टैंडअलोन HTML रिपोर्टिंग डिटरमिनिस्टिक तरीके से चलती हैं, जिनके लिए **किसी AI API कुंजी** या Node.js बिल्ड स्टेप की ज़रूरत नहीं है।

---

## QAMesh क्यों?

टीमें पहले से विशेषीकृत टूल का उपयोग करती हैं: वेब के लिए Playwright, Android/iOS के लिए Mobilewright, API के लिए `httpx`/`pytest`, WCAG के लिए `axe-core`, लोड टेस्टिंग के लिए Grafana `k6`, और AI इवैल के लिए DeepEval/Ragas/Promptfoo। QAMesh इन सबको एक ही `qamesh.yaml` कॉन्फ़िग के पीछे चलाता है, W3C `trace_id` से जोड़ता है, सब कुछ SQLite में सेव करता है, और एक ही स्व-निहित HTML रिपोर्ट बनाता है।

```mermaid
flowchart TB
    CLI["qamesh CLI (Zero-AI Core)"] --> Runner["ExecutionRunner & SessionLock"]
    MCP["qamesh MCP Server (IDE AI)"] --> Runner
    Runner --> Layers["Web · Mobile · API · Accessibility · k6 · AI Evals · Explore"]
    Layers --> Schema["EventSchemaV1 & Error Fingerprint"]
    Schema --> Store["SQLite WAL Store (qamesh.db)"]
    Store --> Reports["Standalone HTML · Live Dashboard · Markdown/JSON"]
    Store --> Notifiers["Slack · MS Teams · Jira · GitHub PR"]
```

## सीधे शुरू करें

- **मौजूदा प्रोजेक्ट है?** अपने टेस्ट दोबारा लिखे बिना [मौजूदा प्रोजेक्ट पर सेटअप](getting-started/existing-project.md) का पालन करें।
- **बिल्कुल नया प्रोजेक्ट है?** [नया प्रोजेक्ट शुरू करें](getting-started/new-project.md) का पालन करें।
- **भाषाओं के बारे में जानना चाहते हैं?** [ओवरव्यू और भाषा सपोर्ट](getting-started/overview.md) पढ़ें।
- **जल्दी से एक झलक देखनी है?** [10 सेकंड का स्टोरफ़्रंट डेमो](getting-started/demo.md) चलाएं।
- **सीधे सवाल-जवाब पसंद हैं?** [QA इंजीनियर के लिए सरल FAQ](faq.md) देखें।

## बिल्ट-इन इंजन

| इंजन | लेयर | क्या कवर करता है |
| :--- | :--- | :--- |
| `playwright` | `web` | YAML सिनेरियो, `pytest` फ़िक्स्चर या TypeScript Playwright ब्रिज |
| `mobile` | `mobile` | नेटिव `mobilecli` WebSocket RPC (Android/iOS) या TypeScript Mobilewright ब्रिज |
| `api` | `api` | डिक्लेरेटिव HTTPX रनर या `pytest` फ़िक्स्चर (`qamesh_httpx_client`) |
| `accessibility` | `accessibility` | `axe-core` / बिल्ट-इन WCAG 2.1 AA और DOM ज्योमेट्री चेक (`overlap`, `clipping`, `touch_target`, `rtl`) |
| `k6` | `performance` | Grafana `k6` ऑर्केस्ट्रेशन, NDJSON टाइम-सीरीज़, SLA थ्रेशहोल्ड गेट |
| `evals` | `ai_eval` | बिना कुंजी के डिटरमिनिस्टिक चेक, साथ में DeepEval, Ragas और Promptfoo नॉर्मलाइज़र |
| `explore` | `exploratory` | एक्सप्लोर -> कैप्चर -> कंपाइल -> रीप्ले, विज़ुअल QA, अप्रूवल-गेटेड हीलिंग प्रस्ताव |
| `dummy` | `core` | ऑफ़लाइन चेक के लिए रेफ़रेंस एडेप्टर (`pass`, `fail`, `skip`, `mixed`) |
