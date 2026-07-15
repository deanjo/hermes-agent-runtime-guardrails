"""Public API for the Hermes Runtime Guardrails plugin."""

from .budget import MAX_OUTPUT_BYTES, MAX_OUTPUT_LINES, enforce_budget, is_multimodal
from .failures import FailureAnalysis, FailureTracker, analyze_failure
from .plugin import register
from .protocol import ENVELOPE_VERSION, GUARDRAIL_REQUEST_SCHEMA, parse_halt_request

__all__ = [
    "ENVELOPE_VERSION",
    "GUARDRAIL_REQUEST_SCHEMA",
    "FailureAnalysis",
    "FailureTracker",
    "MAX_OUTPUT_BYTES",
    "MAX_OUTPUT_LINES",
    "analyze_failure",
    "enforce_budget",
    "is_multimodal",
    "parse_halt_request",
    "register",
]
