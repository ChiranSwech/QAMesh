"""Plugin registry discovering built-in and external QAMesh extensions."""

from __future__ import annotations

import importlib.metadata
import logging
from collections.abc import Callable
from typing import Any, cast

import pluggy

from qamesh.core.contracts.ai import ModelProviderAdapter, ProviderMetadata, VisionAnalyzer
from qamesh.core.contracts.engine import EngineAdapter, EngineMetadata
from qamesh.core.contracts.notifier import NotifierMetadata, NotifierPlugin
from qamesh.core.plugins.hookspecs import PLUGIN_NAMESPACE, QAMeshHookSpec

logger = logging.getLogger("qamesh.plugins")

ENGINE_ENTRYPOINT_GROUP = "qamesh.engines"
NOTIFIER_ENTRYPOINT_GROUP = "qamesh.notifiers"
PROVIDER_ENTRYPOINT_GROUP = "qamesh.providers"


class PluginRegistryError(Exception):
    """Raised when plugin discovery, registration, or lookup fails."""


class PluginRegistry:
    """Registry managing pluggy hooks, EngineAdapters, NotifierPlugins, and AI providers."""

    def __init__(self) -> None:
        self._pm = pluggy.PluginManager(PLUGIN_NAMESPACE)
        self._pm.add_hookspecs(QAMeshHookSpec)
        self._engines: dict[str, EngineAdapter] = {}
        self._notifiers: dict[str, NotifierPlugin] = {}
        self._providers: dict[str, ModelProviderAdapter | VisionAnalyzer] = {}

    @staticmethod
    def _ensure_engine_adapter(candidate: object) -> EngineAdapter:
        if not isinstance(candidate, EngineAdapter):
            raise PluginRegistryError(
                f"Object {candidate!r} does not satisfy the EngineAdapter protocol"
            )
        return candidate

    @staticmethod
    def _ensure_notifier_plugin(candidate: object) -> NotifierPlugin:
        if not isinstance(candidate, NotifierPlugin):
            raise PluginRegistryError(
                f"Object {candidate!r} does not satisfy the NotifierPlugin protocol"
            )
        return candidate

    @staticmethod
    def _ensure_ai_provider(candidate: object) -> ModelProviderAdapter | VisionAnalyzer:
        if not isinstance(candidate, (ModelProviderAdapter, VisionAnalyzer)):
            raise PluginRegistryError(
                f"Object {candidate!r} does not satisfy ModelProviderAdapter or VisionAnalyzer"
            )
        return candidate

    def register_engine(self, adapter: EngineAdapter) -> None:
        """Register an EngineAdapter directly after validating its protocol contract."""
        validated = self._ensure_engine_adapter(adapter)
        name = validated.metadata.name
        if name in self._engines:
            raise PluginRegistryError(f"Duplicate engine registration for '{name}'")
        self._engines[name] = validated

    def register_notifier(self, notifier: NotifierPlugin) -> None:
        """Register a NotifierPlugin directly after validating its protocol contract."""
        validated = self._ensure_notifier_plugin(notifier)
        name = validated.metadata.name
        if name in self._notifiers:
            raise PluginRegistryError(f"Duplicate notifier registration for '{name}'")
        self._notifiers[name] = validated

    def register_provider(self, provider: ModelProviderAdapter | VisionAnalyzer) -> None:
        """Register an opt-in ModelProviderAdapter or VisionAnalyzer."""
        validated = self._ensure_ai_provider(provider)
        name = validated.metadata.name
        if name in self._providers:
            raise PluginRegistryError(f"Duplicate AI provider registration for '{name}'")
        self._providers[name] = validated

    def register_plugin(self, plugin: object, name: str | None = None) -> None:
        """Register a pluggy plugin instance and collect any declared adapters."""
        if isinstance(plugin, type):
            plugin_instance: object = plugin()
        else:
            plugin_instance = plugin

        self._pm.register(plugin_instance, name=name)
        self._collect_from_plugin(plugin_instance)

    def _collect_from_plugin(self, plugin: object) -> None:
        engine_hook = getattr(plugin, "qamesh_register_engines", None)
        if callable(engine_hook):
            raw_engines = cast(list[EngineAdapter] | None, engine_hook())
            if raw_engines is not None:
                for adapter in raw_engines:
                    self.register_engine(adapter)

        notifier_hook = getattr(plugin, "qamesh_register_notifiers", None)
        if callable(notifier_hook):
            raw_notifiers = cast(list[NotifierPlugin] | None, notifier_hook())
            if raw_notifiers is not None:
                for notifier in raw_notifiers:
                    self.register_notifier(notifier)

        provider_hook = getattr(plugin, "qamesh_register_providers", None)
        if callable(provider_hook):
            raw_providers = cast(
                list[ModelProviderAdapter | VisionAnalyzer] | None,
                provider_hook(),
            )
            if raw_providers is not None:
                for provider in raw_providers:
                    self.register_provider(provider)

    def load_entrypoint_plugins(
        self,
        engine_group: str = ENGINE_ENTRYPOINT_GROUP,
        notifier_group: str = NOTIFIER_ENTRYPOINT_GROUP,
        provider_group: str = PROVIDER_ENTRYPOINT_GROUP,
    ) -> None:
        """Load installed entry-point plugins without altering core code."""
        for group in (engine_group, notifier_group, provider_group):
            for ep in importlib.metadata.entry_points(group=group):
                if self._pm.has_plugin(ep.name):
                    continue
                try:
                    loaded: Any = ep.load()
                except Exception as exc:
                    raise PluginRegistryError(
                        f"Failed to load entry point '{ep.name}' in group '{group}': {exc}"
                    ) from exc

                if isinstance(loaded, EngineAdapter):
                    self.register_engine(loaded)
                    continue
                if isinstance(loaded, NotifierPlugin):
                    self.register_notifier(loaded)
                    continue
                if isinstance(loaded, (ModelProviderAdapter, VisionAnalyzer)):
                    self.register_provider(loaded)
                    continue
                if callable(loaded) and not isinstance(loaded, type):
                    factory = cast(Callable[[], object], loaded)
                    self.register_plugin(factory(), name=ep.name)
                    continue

                self.register_plugin(loaded, name=ep.name)
                logger.debug("Loaded entry-point plugin '%s' from '%s'", ep.name, group)

    def get_engine(self, name: str) -> EngineAdapter:
        """Retrieve a registered EngineAdapter by name."""
        if name not in self._engines:
            available = ", ".join(sorted(self._engines)) or "(none)"
            raise PluginRegistryError(
                f"Engine '{name}' is not registered. Available engines: {available}"
            )
        return self._engines[name]

    def list_engines(self) -> list[EngineMetadata]:
        """Return sorted metadata for all registered engines."""
        return [self._engines[name].metadata for name in sorted(self._engines)]

    def get_notifier(self, name: str) -> NotifierPlugin:
        """Retrieve a registered NotifierPlugin by name."""
        if name not in self._notifiers:
            available = ", ".join(sorted(self._notifiers)) or "(none)"
            raise PluginRegistryError(
                f"Notifier '{name}' is not registered. Available notifiers: {available}"
            )
        return self._notifiers[name]

    def list_notifiers(self) -> list[NotifierMetadata]:
        """Return sorted metadata for all registered notifiers."""
        return [self._notifiers[name].metadata for name in sorted(self._notifiers)]

    def get_provider(self, name: str) -> ModelProviderAdapter | VisionAnalyzer:
        """Retrieve a registered opt-in ModelProviderAdapter or VisionAnalyzer by name."""
        if name not in self._providers:
            available = ", ".join(sorted(self._providers)) or "(none)"
            raise PluginRegistryError(
                f"AI provider '{name}' is not registered. Available providers: {available}"
            )
        return self._providers[name]

    def list_providers(self) -> list[ProviderMetadata]:
        """Return sorted metadata for all registered opt-in AI providers."""
        return [self._providers[name].metadata for name in sorted(self._providers)]


def build_default_registry(*, load_entrypoints: bool = True) -> PluginRegistry:
    """Create a PluginRegistry and optionally discover installed entry points."""
    registry = PluginRegistry()
    if load_entrypoints:
        registry.load_entrypoint_plugins()
    return registry
