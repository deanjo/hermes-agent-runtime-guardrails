"""Hermes plugin registration using public lifecycle hooks only."""

from __future__ import annotations

from typing import Any, Optional

from .engine import RuntimeGuardrailsEngine


_ENGINE = RuntimeGuardrailsEngine()


def _transform_tool_result(**kwargs: Any) -> Optional[str]:
    return _ENGINE.transform_tool_result(**kwargs)


def _on_session_start(**kwargs: Any) -> None:
    _ENGINE.on_session_start(**kwargs)


def _on_session_end(**kwargs: Any) -> None:
    _ENGINE.on_session_end(**kwargs)


def register(ctx: Any) -> None:
    """Register the standalone plugin against Hermes' public hook API."""

    ctx.register_hook("transform_tool_result", _transform_tool_result)
    ctx.register_hook("on_session_start", _on_session_start)
    ctx.register_hook("on_session_end", _on_session_end)
