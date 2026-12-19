# Accessibility Testing (WCAG)

The `accessibility` engine audits pages across desktop and mobile viewports for WCAG 2.1 AA issues and layout geometry bugs.

## Configuration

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

## What Gets Checked

- **WCAG rules:** Uses `axe-core` if installed (or `QAMESH_AXE_SCRIPT_PATH`), otherwise falls back to `qamesh-builtin-wcag`.
- **DOM bounding-box geometry:** Detects `overlap`, `clipping`, `touch_target` sizing, and `rtl` issues.
- **Optional `pa11y` bridge:** Install `pa11y` globally if you prefer Pa11y mode.

In `pytest` Playwright tests, you can also run audits in-session using the `qamesh_audit_accessibility` fixture.
