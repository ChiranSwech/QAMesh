# बिल्ट-इन `pytest` फ़िक्स्चर

जब `api` या `playwright` `mode: "pytest"` के साथ चलता है, तो QAMesh अपने-आप `qamesh.engines.pytest_plugin` लोड कर लेता है।

| फ़िक्स्चर | उद्देश्य |
| :--- | :--- |
| `qamesh_base_url` | कॉन्फ़िगर किया गया टारगेट बेस URL |
| `qamesh_httpx_client` | अपने-आप `traceparent` हेडर जोड़ने और गोपनीय जानकारी छिपाने वाला HTTPX क्लाइंट |
| `qamesh_page` | QAMesh के स्क्रीनशॉट, ट्रेस और लॉग से जुड़ा Playwright `Page` |
| `qamesh_browser_context` | अंतर्निहित Playwright ब्राउज़र कॉन्टेक्स्ट |
| `qamesh_audit_accessibility` | लाइव पेज पर सेशन के भीतर WCAG और DOM ज्योमेट्री चेक चलाता है |
| `qamesh_run_id` | मौजूदा रन की ID |
| `qamesh_trace_id` | मौजूदा 32-हेक्स W3C `trace_id` |
| `qamesh_span_id` | मौजूदा टेस्ट का `span_id` |
| `qamesh_traceparent` | फ़ॉर्मेट किया गया W3C `traceparent` हेडर मान |
| `qamesh_trace_headers` | HTTP क्लाइंट को सीधे देने के लिए तैयार ट्रेस हेडर का डिक्शनरी |
| `qamesh_artifacts_dir` | रन/इंजन आर्टिफ़ैक्ट डायरेक्टरी का पाथ |
