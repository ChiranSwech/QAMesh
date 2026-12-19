# परफ़ॉर्मेंस टेस्टिंग (k6)

`k6` इंजन Grafana `k6` लोड प्रोफ़ाइल चलाता है, `TRACEPARENT` और `QAMESH_TARGET_URL` इंजेक्ट करता है, समरी JSON और NDJSON टाइम-सीरीज़ डेटा इकट्ठा करता है, और SLA थ्रेशहोल्ड गेट का मूल्यांकन करता है।

## पूर्वापेक्षा

Grafana `k6` बाइनरी इंस्टॉल करें और सुनिश्चित करें कि `k6` आपके `PATH` में है। इसकी पुष्टि इससे करें:

```bash
uv run qamesh doctor
```

## कॉन्फ़िगरेशन

```yaml
engines:
  k6:
    enabled: true
    options:
      base_url: "http://127.0.0.1:8090"
      profiles:
        - name: "smoke_load"
          script_path: "k6/smoke.js"
          vus: 5
          duration: "5s"
          thresholds:
            - metric: "http_req_duration_p95"
              op: "lte"
              target: 300.0
            - metric: "http_req_failed_rate"
              op: "lte"
              target: 0.01
```

## रिपोर्ट मेट्रिक्स

जब `k6` का प्रमाण मौजूद होता है, तो रिपोर्ट अपने-आप परफ़ॉर्मेंस और SLA गेट कार्ड सक्रिय कर देती है, जिसमें `avg`, `p90`, `p95`, थ्रूपुट (`RPS`), एरर रेट, चेक पास %, NDJSON सैंपल की संख्या और पास/फ़ेल गेट बैज दिखते हैं।
