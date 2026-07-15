"""Hermes Runtime Guardrails standalone plugin entry point."""

from .hermes_runtime_guardrails.plugin import register

__all__ = ["register"]
