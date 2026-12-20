"""Accessibility engine package (in-session axe-core, geometry checks, and Pa11y)."""

from qamesh.engines.accessibility.adapter import (
    AccessibilityEngineAdapter,
    AccessibilityEnginePlugin,
)
from qamesh.engines.accessibility.geometry import (
    compute_box_intersection_area,
    run_geometry_checks,
)
from qamesh.engines.accessibility.models import (
    A11yDeviceProfile,
    A11yRuleThresholds,
    A11yTargetSpec,
    AccessibilityEngineOptions,
)
from qamesh.engines.accessibility.scanner import (
    audit_playwright_page,
    filter_blocking_findings,
    resolve_axe_script_path,
)

__all__ = [
    "A11yDeviceProfile",
    "A11yRuleThresholds",
    "A11yTargetSpec",
    "AccessibilityEngineAdapter",
    "AccessibilityEngineOptions",
    "AccessibilityEnginePlugin",
    "audit_playwright_page",
    "compute_box_intersection_area",
    "filter_blocking_findings",
    "resolve_axe_script_path",
    "run_geometry_checks",
]
