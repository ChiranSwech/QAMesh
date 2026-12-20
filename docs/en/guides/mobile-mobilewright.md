# Mobile Testing (Mobilewright)

The `mobile` engine (`MobilewrightEngineAdapter`) supports Android and iOS testing in two modes:

- **`native`**: Pure-Python WebSocket JSON-RPC client for `mobilecli` (zero Node.js required)
- **`ts_bridge`**: Wraps an existing TypeScript Mobilewright project (`npx mobilewright test --reporter=json`)

`mode: "auto"` selects `ts_bridge` when a `mobilewright.config.*` file or TS options exist, otherwise `native`.

## Native `mobilecli` Mode

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "native"
      ws_url: "ws://127.0.0.1:9321"
      auto_start_daemon: false          # Set true to spawn mobilecli automatically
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

### Supported Native Actions (17)

- **App & deep links:** `launch_app`, `terminate_app`, `open_url`
- **Gestures & input:** `tap`, `double_tap`, `long_press`, `fill`, `type_text`, `swipe`, `scroll`, `back`, `press_key`
- **Assertions & inspection:** `wait_for_element`, `assert_visible`, `assert_text`, `get_ui_tree`, `screenshot`

### Device Locking & Discovery

- QAMesh acquires an exclusive `SessionLock` per device profile (`mobile:<platform>:<device_id_or_name>`) so concurrent runs do not collide.
- Running with `scenarios: []` performs device discovery (`device.list`) and saves `device-inventory.json`.

### Target a Specific Device Profile

```bash
uv run qamesh run --engine mobile --option mobile.ws_url=ws://127.0.0.1:9321 --option 'mobile.target_profiles=["pixel_android"]'
```

## TypeScript Bridge Mode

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
