"""Unified AI Evals engine package (DeepEval, Ragas, Promptfoo, and deterministic evals)."""

from qamesh.engines.evals.adapter import EvalsEngineAdapter, EvalsEnginePlugin
from qamesh.engines.evals.models import (
    EvalCaseSpec,
    EvalMetricScore,
    EvalResultRecord,
    EvalsEngineOptions,
)
from qamesh.engines.evals.normalizers import (
    evaluate_deterministic_cases,
    normalize_deepeval_payload,
    normalize_promptfoo_payload,
    normalize_ragas_payload,
)

__all__ = [
    "EvalCaseSpec",
    "EvalMetricScore",
    "EvalResultRecord",
    "EvalsEngineAdapter",
    "EvalsEngineOptions",
    "EvalsEnginePlugin",
    "evaluate_deterministic_cases",
    "normalize_deepeval_payload",
    "normalize_promptfoo_payload",
    "normalize_ragas_payload",
]
