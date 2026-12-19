# Pruebas de accesibilidad (WCAG)

El motor `accessibility` audita páginas en ventanas de escritorio y móvil para detectar incumplimientos de WCAG 2.1 AA y errores de geometría del diseño.

## Configuración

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

## Qué se comprueba

- **Reglas WCAG:** usa `axe-core` si está instalado (o `QAMESH_AXE_SCRIPT_PATH`); en caso contrario, recurre a `qamesh-builtin-wcag`.
- **Geometría de los cuadros delimitadores del DOM:** detecta problemas de `overlap` (solapamiento), `clipping` (recorte), tamaño de `touch_target` (área táctil) y `rtl` (escritura de derecha a izquierda).
- **Puente opcional con `pa11y`:** instala `pa11y` de forma global si prefieres el modo Pa11y.

En las pruebas de Playwright con `pytest`, también puedes ejecutar auditorías dentro de la sesión con el fixture `qamesh_audit_accessibility`.
