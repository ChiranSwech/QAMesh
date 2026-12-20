# रिपोर्ट जनरेट करें और देखें

हर रन SQLite (डिफ़ॉल्ट रूप से `.qamesh/qamesh.db`) में सेव होता है, और हैश किए गए आर्टिफ़ैक्ट `.qamesh/artifacts/<run_id>/<engine>/` के अंतर्गत रखे जाते हैं।

## 1. स्टैंडअलोन सिंगल-फ़ाइल HTML रिपोर्ट (`file://` के लिए तैयार)

यह एक पोर्टेबल, बिना CDN वाली `.html` फ़ाइल बनाती है, जिसमें टेलीमेट्री, संवेदनशील जानकारी छिपाए गए HTTP पेलोड, SVG चार्ट और base64 में इनलाइन किए गए स्क्रीनशॉट एम्बेड होते हैं।

```bash
# टेस्ट रन के तुरंत बाद जनरेट करें
uv run qamesh run --engine api --engine playwright --report-format html --report-out .qamesh/report.html

# किसी भी पिछले रन से जनरेट करें
uv run qamesh runs report <run_id> --format html --output .qamesh/report.html

# कई रन का स्नैपशॉट एक्सपोर्ट करें (पिछले 30 रन)
uv run qamesh report export --single-file --limit 30 --out .qamesh/standalone-report.html
```

## 2. इंटरैक्टिव लाइव डैशबोर्ड

```bash
# लोकल सर्वर
uv run qamesh report serve --port 8780

# होस्ट अलाउलिस्ट और Bearer ऑथ के साथ रिमोट सर्वर
uv run qamesh report serve --host 0.0.0.0 --port 8780 --allowed-host qa.internal --auth-token "$QAMESH_TOKEN"
```

## 3. स्टैटिक मल्टी-फ़ाइल बंडल

```bash
uv run qamesh report export --out .qamesh/report-bundle
```

## 4. टर्मिनल, Markdown और JSON

```bash
uv run qamesh runs report <run_id> --format text
uv run qamesh runs report <run_id> --format markdown --output PR_SUMMARY.md
uv run qamesh runs report <run_id> --format json --output summary.json
```

## रिपोर्ट के पांच व्यू

1. **ओवरव्यू:** रिलीज़ का निर्णय, KPI स्ट्रिप, P95 लेटेंसी, ट्रेंड चार्ट, सबसे धीमे टेस्ट, फ़ेलियर क्लस्टर और फ़्लेकीनेस।
2. **सूट और एक्सप्लोरर:** फ़िल्टर किया जा सकने वाला `लेयर -> इंजन -> सूट -> टेस्ट केस` ट्री, HTTP आदान-प्रदान, Copy cURL, लॉग और स्क्रीनशॉट लाइटबॉक्स।
3. **ट्रेस और टाइमलाइन:** वास्तविक समय पर आधारित Gantt चार्ट और `MATCH` बैज वाली W3C क्रॉस-लेयर स्विमलेन।
4. **डोमेन इनसाइट:** HTTP आदान-प्रदान, डिवाइस/व्यूपोर्ट मैट्रिक्स, WCAG, `k6` SLA गेट, AI इवैल्यूएशन और एक्सप्लोर हीलिंग के स्कोरकार्ड, जो अपने-आप दिखते हैं।
5. **रन तुलना:** बेसलाइन रन A बनाम टारगेट रन B का अंतर, जिसमें रिग्रेशन, सुधार, जोड़े या हटाए गए टेस्ट और `> +200 ms` के अवधि अंतर हाइलाइट होते हैं।
