"""Selenium suite adapter using configured runner commands and JUnit XML results."""

from qamesh.core.contracts.engine import EngineAdapter
from qamesh.core.events.schema_v1 import LayerType
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.external_junit import ExternalJUnitEngineAdapter


class SeleniumEngineAdapter(ExternalJUnitEngineAdapter):
    """Run an existing Selenium suite and attribute its JUnit results to the web layer."""

    engine_name = "selenium"
    layer = LayerType.WEB
    description = (
        "Runs a configured Selenium suite command and normalizes its JUnit XML output. "
        "Supports language-specific runners without adding Selenium to QAMesh core."
    )


class SeleniumEnginePlugin:
    """Pluggy plugin exposing the SeleniumEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [SeleniumEngineAdapter()]
