# प्लगइन के साथ विस्तार

QAMesh `pluggy` एंट्री पॉइंट (`qamesh.engines` और `qamesh.notifiers`) का उपयोग करता है। आप QAMesh कोर को बदले बिना किसी भी टेस्ट रनर (जैसे Java Selenium, Cypress या RestAssured) या किसी भी आंतरिक नोटिफ़िकेशन चैनल के लिए सपोर्ट जोड़ सकते हैं।

## प्लगइन पैकेज का शुरुआती ढांचा बनाएं

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

यह `EngineAdapter` और `NotifierPlugin` दोनों के लिए एक स्वतंत्र स्टार्टर पैकेज बनाता है।

## इंस्टॉल करें और जांचें

```bash
uv pip install ./plugins/qamesh-my-probe
uv run qamesh engines list
uv run qamesh notifiers list
```

एडेप्टर और नोटिफ़ायर कॉन्ट्रैक्ट की पूरी चेकलिस्ट के लिए रिपॉज़िटरी में `CONTRIBUTING.md` देखें।
