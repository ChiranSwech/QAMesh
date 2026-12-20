# फ़्लेकीनेस, रिस्क और ट्रेसिंग

## फ़्लेकीनेस विश्लेषण

हाल के रन में पास, फ़ेल और एरर के बीच बदलने वाले टेस्ट पहचानें:

```bash
uv run qamesh runs flakes --limit 30
```

## रिस्क-आधारित टेस्ट चयन

बदली गई फ़ाइलों और ऐतिहासिक रिस्क के हिसाब से प्रासंगिक टेस्ट को रैंक करें और चुनें:

```bash
uv run qamesh plan risk --changed src/checkout.py --changed examples/storefront-qa/app.py
```

## लेयर के पार W3C ट्रेस कोरिलेशन

हर रन एक 32-हेक्स W3C `trace_id` और हर इवेंट के लिए एक `span_id` बनाता है, और Playwright, Mobilewright, HTTPX/`pytest` तथा `k6` में `traceparent` हेडर अपने-आप आगे भेजता है।

**अलग-अलग** रन या प्रोसेस को एक ही ट्रेस के तहत जोड़ने के लिए:

```bash
uv run qamesh run --engine api --trace-id 11111111222222223333333344444444
uv run qamesh run --engine mobile --trace-id 11111111222222223333333344444444
uv run qamesh runs trace 11111111222222223333333344444444
```
