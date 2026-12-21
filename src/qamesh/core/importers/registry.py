"""Small built-in importer registry, designed for later extension."""

from __future__ import annotations

from qamesh.core.importers.base import ImporterProtocol
from qamesh.core.importers.junit import JUnitImporter
from qamesh.core.importers.trx import TRXImporter


class ImporterRegistry:
    def __init__(self, importers: list[ImporterProtocol] | None = None) -> None:
        self._importers = {item.format_name: item for item in (importers or [])}

    def get(self, format_name: str) -> ImporterProtocol:
        try:
            return self._importers[format_name.lower()]
        except KeyError as exc:
            names = ", ".join(sorted(self._importers))
            raise ValueError(
                f"Unsupported import format '{format_name}'. Choose from: {names}"
            ) from exc

    @property
    def format_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._importers))


def build_importer_registry() -> ImporterRegistry:
    return ImporterRegistry([JUnitImporter(), TRXImporter()])
