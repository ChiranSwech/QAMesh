# Ampliar con plugins

QAMesh usa puntos de entrada de `pluggy` (`qamesh.engines` y `qamesh.notifiers`). Puedes añadir compatibilidad con cualquier ejecutor de pruebas (como Java Selenium, Cypress o RestAssured) o con cualquier canal de notificación interno sin modificar el núcleo de QAMesh.

## Genera la estructura base de un paquete de plugin

```bash
uv run qamesh plugin scaffold my_probe --kind both --out ./plugins
```

Esto crea un paquete inicial independiente con un `EngineAdapter` y un `NotifierPlugin`.

## Instala y verifica

```bash
uv pip install ./plugins/qamesh-my-probe
uv run qamesh engines list
uv run qamesh notifiers list
```

Consulta `CONTRIBUTING.md` en el repositorio para ver la lista completa de requisitos del contrato de adaptadores y notificadores.
