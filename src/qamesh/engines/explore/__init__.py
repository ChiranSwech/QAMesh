"""Phase 6 Exploration, Persona Swarm, Visual QA, Compiler, and Self-Healing package."""

from qamesh.engines.explore.adapter import ExplorationEngineAdapter, ExplorationEnginePlugin
from qamesh.engines.explore.compiler import compile_trace_to_pytest, compile_trace_to_yaml
from qamesh.engines.explore.healing import (
    apply_or_update_healing_proposal,
    extract_dom_candidates,
    propose_non_silent_healing,
)
from qamesh.engines.explore.models import (
    CapturedExplorationStep,
    DOMCandidate,
    ExplorationTrace,
    ExploreEngineOptions,
    HealingProposal,
    PersonaSpec,
)
from qamesh.engines.explore.visual_qa import (
    analyze_page_visual_qa,
    compare_png_screenshots,
    read_png_dimensions,
)

__all__ = [
    "CapturedExplorationStep",
    "DOMCandidate",
    "ExplorationEngineAdapter",
    "ExplorationEnginePlugin",
    "ExplorationTrace",
    "ExploreEngineOptions",
    "HealingProposal",
    "PersonaSpec",
    "analyze_page_visual_qa",
    "apply_or_update_healing_proposal",
    "compare_png_screenshots",
    "compile_trace_to_pytest",
    "compile_trace_to_yaml",
    "extract_dom_candidates",
    "propose_non_silent_healing",
    "read_png_dimensions",
]
