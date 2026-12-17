"""Deterministic static project discovery, route extraction, and planning."""

from qamesh.core.discovery.project import (
    DiscoveredRoute,
    DiscoveredTestFile,
    PlannedStep,
    ProjectInspection,
    RouteDiscoveryResult,
    TestPlan,
    create_test_plan,
    discover_routes,
    identify_test_gaps,
    inspect_project,
)

__all__ = [
    "DiscoveredRoute",
    "DiscoveredTestFile",
    "PlannedStep",
    "ProjectInspection",
    "RouteDiscoveryResult",
    "TestPlan",
    "create_test_plan",
    "discover_routes",
    "identify_test_gaps",
    "inspect_project",
]
