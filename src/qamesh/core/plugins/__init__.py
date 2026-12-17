"""Plugin discovery and registration built on pluggy and entry points."""

from qamesh.core.plugins.hookspecs import (
    PLUGIN_NAMESPACE,
    QAMeshHookSpec,
    hookimpl,
    hookspec,
)
from qamesh.core.plugins.registry import (
    ENGINE_ENTRYPOINT_GROUP,
    NOTIFIER_ENTRYPOINT_GROUP,
    PROVIDER_ENTRYPOINT_GROUP,
    PluginRegistry,
    PluginRegistryError,
    build_default_registry,
)

__all__ = [
    "ENGINE_ENTRYPOINT_GROUP",
    "NOTIFIER_ENTRYPOINT_GROUP",
    "PLUGIN_NAMESPACE",
    "PROVIDER_ENTRYPOINT_GROUP",
    "PluginRegistry",
    "PluginRegistryError",
    "QAMeshHookSpec",
    "build_default_registry",
    "hookimpl",
    "hookspec",
]
