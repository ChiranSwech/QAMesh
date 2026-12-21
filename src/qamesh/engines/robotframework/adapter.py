"""Robot Framework suite adapter using its xUnit-compatible result output."""

from qamesh.core.contracts.engine import EngineAdapter
from qamesh.core.events.schema_v1 import LayerType
from qamesh.core.plugins.hookspecs import hookimpl
from qamesh.engines.external_junit import ExternalJUnitEngineAdapter


class RobotFrameworkEngineAdapter(ExternalJUnitEngineAdapter):
    """Run a Robot Framework suite and normalize its xUnit output."""

    engine_name = "robotframework"
    layer = LayerType.CORE
    description = (
        "Runs a configured Robot Framework suite command and normalizes its xUnit XML output. "
        "Robot Framework and its libraries remain in the target project toolchain."
    )


class RobotFrameworkEnginePlugin:
    """Pluggy plugin exposing the RobotFrameworkEngineAdapter."""

    @hookimpl
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        return [RobotFrameworkEngineAdapter()]
