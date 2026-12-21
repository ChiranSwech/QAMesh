"""Cypress suite adapter using Cypress's JUnit reporter."""

from qamesh.core.contracts.engine import EngineAdapter
from qamesh.core.events.schema_v1 import LayerType
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.external_junit import ExternalJUnitEngineAdapter


class CypressEngineAdapter(ExternalJUnitEngineAdapter):
    """Run Cypress and normalize its JUnit reporter output as web-layer events."""

    engine_name = "cypress"
    layer = LayerType.WEB
    description = (
        "Runs a configured Cypress suite command and normalizes its JUnit XML output. "
        "Cypress and Node.js stay in the target project toolchain."
    )


class CypressEnginePlugin:
    """Pluggy plugin exposing the CypressEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [CypressEngineAdapter()]
