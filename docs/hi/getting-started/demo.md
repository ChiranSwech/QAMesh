# 10 सेकंड में डेमो चलाएं

QAMesh में `examples/storefront-qa/` के अंदर एक पूरा, चलाने योग्य डेमो स्टोरफ्रंट वर्कस्पेस शामिल है, जिसमें HTTP UI, REST API, और `playwright`, `api`, `accessibility`, `k6`, `evals`, `explore` तथा `pytest` सूट हैं।

## इसे चलाएं

```bash
uv run python examples/storefront-qa/run_demo.py --export-report
```

## रिपोर्ट देखें

जनरेट की गई स्टैंडअलोन HTML रिपोर्ट को सीधे किसी भी ब्राउज़र में खोलें:

```text
examples/storefront-qa/.qamesh/report-bundle/report.html
```

आपको यह दिखाई देगा:

- रिलीज़ हेल्थ KPI स्ट्रिप और स्टेटस ब्रेकडाउन चार्ट
- इनलाइन वेब स्क्रीनशॉट और संवेदनशील जानकारी छिपाए गए HTTP अनुरोध/प्रतिक्रिया आदान-प्रदान
- सभी लेयर में W3C `trace_id` कोरिलेशन स्विमलेन
- एक्सेसिबिलिटी, परफ़ॉर्मेंस और AI इवैल्यूएशन के लिए डोमेन इनसाइट कार्ड
