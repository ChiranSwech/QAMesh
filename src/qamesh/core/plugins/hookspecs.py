"""pluggy hook specifications for QAMesh engine and notifier plugins."""

from __future__ import annotations

import pluggy

from qamesh.core.contracts.ai import ModelProviderAdapter, VisionAnalyzer
from qamesh.core.contracts.engine import EngineAdapter
from qamesh.core.contracts.notifier import NotifierPlugin

PLUGIN_NAMESPACE = "qamesh"

hookspec = pluggy.HookspecMarker(PLUGIN_NAMESPACE)
hookimpl = pluggy.HookimplMarker(PLUGIN_NAMESPACE)


class QAMeshHookSpec:
    """Hook specification implemented by QAMesh plugins."""

    @hookspec
    def qamesh_register_engines(self) -> list[EngineAdapter]:
        """Return one or more EngineAdapter instances provided by the plugin."""
        raise NotImplementedError

    @hookspec
    def qamesh_register_notifiers(self) -> list[NotifierPlugin]:
        """Return one or more NotifierPlugin instances provided by the plugin."""
        raise NotImplementedError

    @hookspec
    def qamesh_register_providers(self) -> list[ModelProviderAdapter | VisionAnalyzer]:
        """Return optional opt-in ModelProviderAdapter or VisionAnalyzer instances."""
        raise NotImplementedError
