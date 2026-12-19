# मोबाइल टेस्टिंग (Mobilewright)

`mobile` इंजन (`MobilewrightEngineAdapter`) दो मोड में Android और iOS टेस्टिंग को सपोर्ट करता है:

- **`native`**: `mobilecli` के लिए शुद्ध-Python WebSocket JSON-RPC क्लाइंट (Node.js की ज़रूरत नहीं)
- **`ts_bridge`**: मौजूदा TypeScript Mobilewright प्रोजेक्ट को रैप करता है (`npx mobilewright test --reporter=json`)

`mode: "auto"` तब `ts_bridge` चुनता है जब `mobilewright.config.*` फ़ाइल या TS ऑप्शन मौजूद हों, वरना `native` चुनता है।

## नेटिव `mobilecli` मोड

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "native"
      ws_url: "ws://127.0.0.1:9321"
      auto_start_daemon: false          # mobilecli को अपने-आप शुरू करने के लिए true करें
      mobilecli_binary: "mobilecli"
      capture_screenshot: "always"      # always | on_failure | never
      capture_ui_tree: true
      propagate_traceparent: true
      device_profiles:
        - name: "pixel_android"
          platform: "android"
          device_id: "emu-5554"
          os_version: "15"
          viewport_width: 412
          viewport_height: 915
          app_id: "com.example.storefront"
      scenarios:
        - name: "mobile_checkout"
          actions:
            - action: "launch_app"
              app_id: "com.example.storefront"
            - action: "fill"
              selector: "coupon_input"
              selector_type: "id"
              value: "SAVE20"
            - action: "tap"
              selector: "Add to Cart"
              selector_type: "text"
            - action: "assert_visible"
              selector: "cart_confirmed"
              selector_type: "accessibility_id"
            - action: "screenshot"
              name: "checkout_mobile"
```

### सपोर्टेड नेटिव एक्शन (17)

- **ऐप और डीप लिंक:** `launch_app`, `terminate_app`, `open_url`
- **जेस्चर और इनपुट:** `tap`, `double_tap`, `long_press`, `fill`, `type_text`, `swipe`, `scroll`, `back`, `press_key`
- **असर्शन और निरीक्षण:** `wait_for_element`, `assert_visible`, `assert_text`, `get_ui_tree`, `screenshot`

### डिवाइस लॉकिंग और डिस्कवरी

- QAMesh हर डिवाइस प्रोफ़ाइल (`mobile:<platform>:<device_id_or_name>`) के लिए एक विशेष `SessionLock` लेता है, ताकि एक साथ चलने वाले रन आपस में न टकराएं।
- `scenarios: []` के साथ चलाने पर डिवाइस डिस्कवरी (`device.list`) होती है और `device-inventory.json` सेव होती है।

### किसी विशिष्ट डिवाइस प्रोफ़ाइल को टारगेट करें

```bash
uv run qamesh run --engine mobile --option mobile.ws_url=ws://127.0.0.1:9321 --option 'mobile.target_profiles=["pixel_android"]'
```

## TypeScript ब्रिज मोड

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "ts_bridge"
      ts_project_dir: "./mobile-e2e"
      mobilewright_config: "mobilewright.config.ts"
      ts_args: ["--workers=1"]
```
