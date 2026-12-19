# अक्सर पूछे जाने वाले प्रश्न (QA इंजीनियरों के लिए सरल गाइड)

यह पेज छोटी पंक्तियों और सरल शब्दों का उपयोग करता है। यह QA टीमों को जल्दी शुरुआत करने में मदद करता है।

## 1. QAMesh क्या है?

QAMesh कई तरह के टेस्ट के लिए एक ही टूल है।
यह वेब, API, फ़ोन, स्पीड और AI टेस्ट चलाता है।
यह सारे नतीजे एक ही फ़ाइल में सेव करता है।
यह आपकी टीम के लिए एक आसान रिपोर्ट बनाता है।

## 2. क्या यह केवल Python के लिए काम करता है, या किसी भी भाषा के लिए?

यह **किसी भी** भाषा के ऐप टेस्ट करता है (Java, C#, Node, Go, PHP, Ruby, Python, Android, iOS)।

QAMesh को खुद चलाने के लिए Python 3.11 या उससे नया वर्शन चाहिए।
टेस्ट लिखने के लिए, यह बिना किसी अतिरिक्त सेटअप के इनके साथ काम करता है:

- **YAML फ़ाइलें** (कोड की ज़रूरत नहीं)
- **Python** (`pytest` टेस्ट)
- **TypeScript** (Playwright वेब टेस्ट)
- **TypeScript** (Mobilewright फ़ोन टेस्ट)
- **JavaScript** (`k6` लोड टेस्ट)

Java Selenium, Cypress या RestAssured जैसे दूसरे टूल के लिए, `qamesh plugin scaffold` से एक छोटा प्लगइन जोड़ें।

## 3. आज अपने प्रोजेक्ट पर इसे कैसे सेट अप करूं?

अपने पुराने टेस्ट मत हटाएं। उन्हें रखें।

1. QAMesh इंस्टॉल करें (`uv pip install .` या `uv sync --all-extras --group dev`)।
2. अपने प्रोजेक्ट फ़ोल्डर में एक `qamesh.yaml` फ़ाइल जोड़ें।
3. उसे अपने ऐप के URL और पुराने टेस्ट फ़ोल्डर की ओर इंगित करें।
4. फ़ाइल को `uv run qamesh validate-config --config qamesh.yaml` से जांचें।
5. इसे `uv run qamesh run` से चलाएं।

कॉपी-पेस्ट उदाहरणों के लिए [मौजूदा प्रोजेक्ट पर सेटअप](getting-started/existing-project.md) देखें।

## 4. बिल्कुल नए प्रोजेक्ट के लिए इसे कैसे सेट अप करूं?

छोटी शुरुआत करें। `qamesh.yaml` में एक API हेल्थ चेक जोड़ें। `uv run qamesh run --report-format html --report-out .qamesh/report.html` चलाएं। HTML फ़ाइल को अपने ब्राउज़र में खोलें।

[नया प्रोजेक्ट शुरू करें](getting-started/new-project.md) देखें।

## 5. टेस्ट रिपोर्ट कैसे बनाऊं?

- **एक HTML फ़ाइल:** `uv run qamesh run --report-format html --report-out .qamesh/report.html`
- **कई रन वाली HTML फ़ाइल:** `uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html`
- **लाइव वेब व्यू:** `uv run qamesh report serve --port 8780`
- **फ़ोल्डर बंडल:** `uv run qamesh report export --out .qamesh/report-bundle`
- **Text / Markdown / JSON:** `uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md`

## 6. अपने प्रोजेक्ट की ज़रूरत के हिसाब से रिपोर्ट कैसे बदलूं?

आप `project_name`, `environment`, फ़ॉर्मेट, आउटपुट पाथ, रन हिस्ट्री का `--limit`, इंजन/नाम फ़िल्टर, और Slack/Teams/Jira/GitHub अलर्ट सेट कर सकते हैं।

`qamesh.yaml` में अभी कस्टम लोगो, रंग या कस्टम कॉलम के लिए कुंजियां नहीं हैं। कस्टम लुक के लिए `--format json` से JSON एक्सपोर्ट करें और अपना खुद का व्यू बनाएं।

[रिपोर्ट को कस्टमाइज़ करें](reports/customizing-reports.md) देखें।

## 7. क्या मुझे AI API कुंजी की ज़रूरत है?

**नहीं।** QAMesh का कोर बिना किसी AI कुंजी के चलता है। टेस्ट चलाना, डेटा सेव करना और HTML रिपोर्ट बनाना, सब ऑफ़लाइन काम करता है।

## 8. क्या लॉग और रिपोर्ट में मेरे पासवर्ड और कुंजियां सुरक्षित हैं?

हां। QAMesh SQLite या रिपोर्ट में सेव करने से पहले गोपनीय जानकारी (टोकन, पासवर्ड, `Bearer` हेडर और गोपनीय पाथ) को `***REDACTED***` के रूप में छिपा देता है।

## 9. फ़्लेकी टेस्ट कैसे ढूंढूं?

यह चलाएं:

```bash
uv run qamesh runs flakes --limit 30
```

यह गिनता है कि हर टेस्ट कितनी बार पास और फ़ेल के बीच बदला।

## 10. सेटअप की आम गड़बड़ियां जल्दी कैसे ठीक करूं?

1. गायब टूल पहचानने के लिए `uv run qamesh doctor` चलाएं।
2. गलत YAML कुंजियां पकड़ने के लिए `uv run qamesh validate-config --config qamesh.yaml` चलाएं।
3. लोड हुए इंजन देखने के लिए `uv run qamesh engines list` चलाएं।
4. एग्ज़िट कोड जांचें: `0` पास, `1` टेस्ट फ़ेल, `2` सेटअप/कॉन्फ़िग एरर, `130` यूज़र द्वारा रोका गया।
