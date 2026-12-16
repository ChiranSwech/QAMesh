"""Plugin discovery and registration built on pluggy and entry points."""

from qamesh.core.plugins.hookspecs import (
    PLUGIN_NAMESPACE,
    QAMeshHookSpec,
    hookimpl,
    hookspec,
)
from qamesh.core.plugins.registry import (
    PluginRegistry,
    PluginRegistryError,
    build_default_registry,
)

__all__ = [
    "PLUGIN_NAMESPACE",
    "PluginRegistry",
    "PluginRegistryError",
    "QAMeshHookSpec",
    "build_default_registry",
    "hookimpl",
    "hookspec",
]
