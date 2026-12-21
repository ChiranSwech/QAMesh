"""Appium suite adapter using configured runner commands and JUnit XML results."""

from qamesh.core.contracts.engine import EngineAdapter
from qamesh.core.events.schema_v1 import LayerType
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.external_junit import ExternalJUnitEngineAdapter


class AppiumEngineAdapter(ExternalJUnitEngineAdapter):
    """Run an existing Appium suite and attribute its JUnit results to the mobile layer."""

    engine_name = "appium"
    layer = LayerType.MOBILE
    description = (
        "Runs a configured Appium suite command and normalizes its JUnit XML output. "
        "Supports language-specific runners without adding Appium to QAMesh core."
    )


class AppiumEnginePlugin:
    """Pluggy plugin exposing the AppiumEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [AppiumEngineAdapter()]
