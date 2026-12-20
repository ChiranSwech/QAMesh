# एक्सेसिबिलिटी टेस्टिंग (WCAG)

`accessibility` इंजन डेस्कटॉप और मोबाइल व्यूपोर्ट पर पेजों का ऑडिट करता है, ताकि WCAG 2.1 AA की समस्याएं और लेआउट ज्योमेट्री की गड़बड़ियां पकड़ी जा सकें।

## कॉन्फ़िगरेशन

```yaml
engines:
  accessibility:
    enabled: true
    options:
      mode: "playwright_axe"
      base_url: "http://127.0.0.1:8090"
      device_profiles:
        - name: "desktop_1280"
          viewport_width: 1280
          viewport_height: 720
        - name: "mobile_390"
          viewport_width: 390
          viewport_height: 844
          is_mobile: true
          has_touch: true
          min_touch_target_px: 44
      targets:
        - name: "home"
          url: "/"
```

## क्या जांचा जाता है

- **WCAG नियम:** अगर `axe-core` इंस्टॉल है (या `QAMESH_AXE_SCRIPT_PATH` सेट है) तो उसका उपयोग करता है, वरना `qamesh-builtin-wcag` पर लौट आता है।
- **DOM बाउंडिंग-बॉक्स ज्योमेट्री:** `overlap` (ओवरलैप), `clipping` (कटाव), `touch_target` (टच टारगेट का आकार) और `rtl` (दाएं से बाएं लिखी जाने वाली भाषाओं) से जुड़ी समस्याएं पकड़ता है।
- **वैकल्पिक `pa11y` ब्रिज:** अगर आप Pa11y मोड पसंद करते हैं, तो `pa11y` को ग्लोबली इंस्टॉल करें।

`pytest` Playwright टेस्ट में आप `qamesh_audit_accessibility` फ़िक्स्चर की मदद से सेशन के भीतर ही ऑडिट भी चला सकते हैं।
