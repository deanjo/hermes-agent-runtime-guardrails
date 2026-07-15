"""Deterministic budgets for textual and structured tool results.

Hermes multimodal envelopes stay as the same mapping object so the official
provider-specific image path remains intact.  Only ``type=text`` content is
bounded in place; image and other non-text parts are never rewritten.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Optional


MAX_OUTPUT_BYTES = 8192
MAX_OUTPUT_LINES = 200

@dataclass(frozen=True)
class BudgetResult:
    """Outcome of applying a result budget."""

    value: Any
    changed: bool
    structured: bool
    multimodal: bool
    original_bytes: Optional[int]
    original_lines: Optional[int]
    final_bytes: Optional[int]
    final_lines: Optional[int]


def _json_default(value: Any) -> str:
    try:
        return repr(value)
    except Exception:
        return f"<{type(value).__name__}>"


def compact_json(value: Any) -> str:
    """Serialize a result deterministically for size accounting."""

    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        default=_json_default,
    )


def utf8_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def text_lines(text: str) -> int:
    if not text:
        return 0
    return len(text.splitlines()) + int(text.endswith(("\n", "\r")))


def is_multimodal(value: Any) -> bool:
    """Match Hermes' official top-level multimodal envelope exactly."""

    return (
        isinstance(value, dict)
        and value.get("_multimodal") is True
        and isinstance(value.get("content"), list)
    )


def _multimodal_text_parts(value: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        part
        for part in value["content"]
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    ]


def _enforce_multimodal_text_budget(
    value: dict[str, Any],
    *,
    max_bytes: int,
    max_lines: int,
) -> BudgetResult:
    """Bound aggregate text parts in place while preserving the envelope."""

    text_parts = _multimodal_text_parts(value)
    nonempty_text = [part["text"] for part in text_parts if part["text"]]
    combined = "\n".join(nonempty_text)
    original_bytes = utf8_bytes(combined)
    original_lines = text_lines(combined)
    if original_bytes <= max_bytes and original_lines <= max_lines:
        return BudgetResult(
            value,
            False,
            False,
            True,
            original_bytes,
            original_lines,
            original_bytes,
            original_lines,
        )

    bounded = truncate_text(combined, max_bytes=max_bytes, max_lines=max_lines)
    if text_parts:
        text_parts[0]["text"] = bounded
        for part in text_parts[1:]:
            part["text"] = ""
    return BudgetResult(
        value,
        True,
        False,
        True,
        original_bytes,
        original_lines,
        utf8_bytes(bounded),
        text_lines(bounded),
    )


def _utf8_prefix(text: str, byte_limit: int) -> str:
    if byte_limit <= 0:
        return ""
    return text.encode("utf-8")[:byte_limit].decode("utf-8", errors="ignore")


def _utf8_suffix(text: str, byte_limit: int) -> str:
    if byte_limit <= 0:
        return ""
    return text.encode("utf-8")[-byte_limit:].decode("utf-8", errors="ignore")


def _truncate_lines(text: str, line_limit: int) -> str:
    lines = text.splitlines()
    if len(lines) <= line_limit:
        return text
    if line_limit <= 1:
        return f"[runtime-guardrails: {len(lines)} lines truncated]"
    marker = f"[runtime-guardrails: {len(lines) - line_limit + 1} lines omitted]"
    head_count = (line_limit - 1) // 2
    tail_count = line_limit - head_count - 1
    return "\n".join(lines[:head_count] + [marker] + lines[-tail_count:])


def _truncate_bytes(text: str, byte_limit: int) -> str:
    if utf8_bytes(text) <= byte_limit:
        return text
    marker = f"[runtime-guardrails: output truncated to {byte_limit} UTF-8 bytes]"
    marker_bytes = utf8_bytes(marker)
    if marker_bytes >= byte_limit:
        return _utf8_prefix(marker, byte_limit)
    remaining = byte_limit - marker_bytes
    head_budget = remaining // 2
    tail_budget = remaining - head_budget
    return _utf8_prefix(text, head_budget) + marker + _utf8_suffix(text, tail_budget)


def truncate_text(text: str, *, max_bytes: int, max_lines: int) -> str:
    """Truncate head/tail while guaranteeing both limits."""

    bounded = _truncate_lines(text, max_lines)
    bounded = _truncate_bytes(bounded, max_bytes)
    # A line marker can add a few bytes after a previous byte cut.  Reapply
    # both gates so callers receive a hard, not approximate, limit.
    bounded = _truncate_lines(bounded, max_lines)
    bounded = _truncate_bytes(bounded, max_bytes)
    return bounded


def _structured_envelope(
    serialized: str,
    *,
    original_bytes: int,
    original_lines: int,
    max_bytes: int,
    max_lines: int,
) -> dict[str, Any]:
    preview_budget = max(0, max_bytes - 1024)
    preview_lines = max(1, max_lines - 20)
    preview = truncate_text(serialized, max_bytes=preview_budget, max_lines=preview_lines)
    envelope: dict[str, Any] = {
        "_runtime_guardrails": {
            "schema": "hermes.runtime_guardrails.budget/v1",
            "truncated": True,
            "original": {"bytes": original_bytes, "lines": original_lines},
            "limits": {"bytes": max_bytes, "lines": max_lines},
        },
        "preview": preview,
    }
    while utf8_bytes(compact_json(envelope)) > max_bytes and preview:
        preview_budget = max(0, preview_budget // 2)
        preview = truncate_text(serialized, max_bytes=preview_budget, max_lines=preview_lines)
        envelope["preview"] = preview
    if utf8_bytes(compact_json(envelope)) > max_bytes:
        envelope["preview"] = ""
    return envelope


def enforce_budget(
    value: Any,
    *,
    max_bytes: int = MAX_OUTPUT_BYTES,
    max_lines: int = MAX_OUTPUT_LINES,
) -> BudgetResult:
    """Apply text/JSON budgets, preserving in-budget values exactly."""

    if max_bytes <= 0 or max_lines <= 0:
        raise ValueError("max_bytes and max_lines must be positive")

    if is_multimodal(value):
        return _enforce_multimodal_text_budget(
            value,
            max_bytes=max_bytes,
            max_lines=max_lines,
        )

    if isinstance(value, str):
        original_bytes = utf8_bytes(value)
        original_lines = text_lines(value)
        try:
            json.loads(value)
            structured = True
        except (TypeError, ValueError, json.JSONDecodeError):
            structured = False

        if original_bytes <= max_bytes and original_lines <= max_lines:
            return BudgetResult(
                value,
                False,
                structured,
                False,
                original_bytes,
                original_lines,
                original_bytes,
                original_lines,
            )

        if structured:
            envelope = _structured_envelope(
                value,
                original_bytes=original_bytes,
                original_lines=original_lines,
                max_bytes=max_bytes,
                max_lines=max_lines,
            )
            bounded = compact_json(envelope)
        else:
            bounded = truncate_text(value, max_bytes=max_bytes, max_lines=max_lines)
        return BudgetResult(
            bounded,
            bounded != value,
            structured,
            False,
            original_bytes,
            original_lines,
            utf8_bytes(bounded),
            text_lines(bounded),
        )

    if isinstance(value, (dict, list)):
        serialized = compact_json(value)
        original_bytes = utf8_bytes(serialized)
        original_lines = text_lines(serialized)
        if original_bytes <= max_bytes and original_lines <= max_lines:
            return BudgetResult(
                value,
                False,
                True,
                False,
                original_bytes,
                original_lines,
                original_bytes,
                original_lines,
            )
        envelope = _structured_envelope(
            serialized,
            original_bytes=original_bytes,
            original_lines=original_lines,
            max_bytes=max_bytes,
            max_lines=max_lines,
        )
        final = compact_json(envelope)
        return BudgetResult(
            envelope,
            True,
            True,
            False,
            original_bytes,
            original_lines,
            utf8_bytes(final),
            text_lines(final),
        )

    return BudgetResult(value, False, False, False, None, None, None, None)
