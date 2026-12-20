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
    MAX_PNG_COMPRESSED_BYTES,
    MAX_PNG_DECOMPRESSED_BYTES,
    MAX_PNG_DIMENSION,
    MAX_PNG_PIXELS,
    SUPPORTED_PNG_COLOR_TYPES,
    UnsupportedPNGError,
    analyze_page_visual_qa,
    compare_png_screenshots,
    decode_png_rgba,
    read_png_dimensions,
)

__all__ = [
    "MAX_PNG_COMPRESSED_BYTES",
    "MAX_PNG_DECOMPRESSED_BYTES",
    "MAX_PNG_DIMENSION",
    "MAX_PNG_PIXELS",
    "SUPPORTED_PNG_COLOR_TYPES",
    "CapturedExplorationStep",
    "DOMCandidate",
    "ExplorationEngineAdapter",
    "ExplorationEnginePlugin",
    "ExplorationTrace",
    "ExploreEngineOptions",
    "HealingProposal",
    "PersonaSpec",
    "UnsupportedPNGError",
    "analyze_page_visual_qa",
    "apply_or_update_healing_proposal",
    "compare_png_screenshots",
    "compile_trace_to_pytest",
    "compile_trace_to_yaml",
    "decode_png_rgba",
    "extract_dom_candidates",
    "propose_non_silent_healing",
    "read_png_dimensions",
]
