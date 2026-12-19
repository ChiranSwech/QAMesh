# Pruebas móviles (Mobilewright)

El motor `mobile` (`MobilewrightEngineAdapter`) admite pruebas en Android e iOS en dos modos:

- **`native`**: cliente JSON-RPC por WebSocket en Python puro para `mobilecli` (sin necesidad de Node.js)
- **`ts_bridge`**: envuelve un proyecto TypeScript de Mobilewright existente (`npx mobilewright test --reporter=json`)

`mode: "auto"` selecciona `ts_bridge` cuando existe un archivo `mobilewright.config.*` o hay opciones de TS; de lo contrario, usa `native`.

## Modo nativo con `mobilecli`

```yaml
engines:
  mobile:
    enabled: true
    options:
      mode: "native"
      ws_url: "ws://127.0.0.1:9321"
      auto_start_daemon: false          # Pon true para iniciar mobilecli automáticamente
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

### Acciones nativas compatibles (17)

- **Aplicaciones y enlaces profundos:** `launch_app`, `terminate_app`, `open_url`
- **Gestos y entrada:** `tap`, `double_tap`, `long_press`, `fill`, `type_text`, `swipe`, `scroll`, `back`, `press_key`
- **Aserciones e inspección:** `wait_for_element`, `assert_visible`, `assert_text`, `get_ui_tree`, `screenshot`

### Bloqueo y detección de dispositivos

- QAMesh adquiere un `SessionLock` exclusivo por perfil de dispositivo (`mobile:<platform>:<device_id_or_name>`) para que las ejecuciones simultáneas no colisionen.
- Al ejecutar con `scenarios: []`, se realiza la detección de dispositivos (`device.list`) y se guarda `device-inventory.json`.

### Apuntar a un perfil de dispositivo específico

```bash
uv run qamesh run --engine mobile --option mobile.ws_url=ws://127.0.0.1:9321 --option 'mobile.target_profiles=["pixel_android"]'
```

## Modo puente TypeScript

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
