"""Small built-in importer registry, designed for later extension."""

from __future__ import annotations

from qamesh.core.importers.allure import AllureImporter
from qamesh.core.importers.base import ImporterProtocol
from qamesh.core.importers.cucumber_json import CucumberJSONImporter
from qamesh.core.importers.junit import JUnitImporter
from qamesh.core.importers.playwright_json import PlaywrightJSONImporter
from qamesh.core.importers.trx import TRXImporter


class ImporterRegistry:
    def __init__(self, importers: list[ImporterProtocol] | None = None) -> None:
        self._importers = {item.format_name: item for item in (importers or [])}
        self._aliases = {"playwright": "playwright-json", "cucumber": "cucumber-json"}

    def get(self, format_name: str) -> ImporterProtocol:
        key = self._aliases.get(format_name.lower(), format_name.lower())
        try:
            return self._importers[key]
        except KeyError as exc:
            names = ", ".join(sorted(self._importers))
            raise ValueError(
                f"Unsupported import format '{format_name}'. Choose from: {names}"
            ) from exc

    @property
    def format_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._importers))


def build_importer_registry() -> ImporterRegistry:
    return ImporterRegistry(
        [
            AllureImporter(),
            CucumberJSONImporter(),
            JUnitImporter(),
            PlaywrightJSONImporter(),
            TRXImporter(),
        ]
    )
