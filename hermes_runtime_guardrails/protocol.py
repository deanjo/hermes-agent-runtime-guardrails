"""Versioned JSON protocol between the plugin and a future Hermes core seam."""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from .budget import MAX_OUTPUT_BYTES, MAX_OUTPUT_LINES, compact_json, text_lines, truncate_text, utf8_bytes
from .failures import FailureAnalysis


ENVELOPE_VERSION = "hermes.runtime_guardrails/v1"
GUARDRAIL_REQUEST_SCHEMA = "hermes.tool_guardrail.request/v1"
ENVELOPE_MARKER_KEY = "_runtime_guardrails_envelope"
ORDINARY_FAILURE_HALT_AFTER = 4


def _short_message(message: str, *, max_bytes: int = 512) -> str:
    bounded = truncate_text(message.strip(), max_bytes=max_bytes, max_lines=8)
    return bounded or "Non-retryable tool authentication failure"


def _serialized_result(value: Any) -> str:
    return value if isinstance(value, str) else compact_json(value)


def _fit_envelope(envelope: dict[str, Any], original_result: Any) -> str:
    serialized = compact_json(envelope)
    if utf8_bytes(serialized) <= MAX_OUTPUT_BYTES and text_lines(serialized) <= MAX_OUTPUT_LINES:
        return serialized

    source = _serialized_result(original_result)
    preview_budget = 4096
    envelope["result"] = {
        "truncated": True,
        "preview": truncate_text(source, max_bytes=preview_budget, max_lines=80),
    }
    serialized = compact_json(envelope)
    while utf8_bytes(serialized) > MAX_OUTPUT_BYTES and preview_budget > 0:
        preview_budget //= 2
        envelope["result"]["preview"] = truncate_text(
            source,
            max_bytes=preview_budget,
            max_lines=80,
        )
        serialized = compact_json(envelope)
    if utf8_bytes(serialized) > MAX_OUTPUT_BYTES:
        envelope["result"] = {"truncated": True, "preview": ""}
        serialized = compact_json(envelope)
    if utf8_bytes(serialized) > MAX_OUTPUT_BYTES:
        # This can only happen when caller-supplied identity fields are huge;
        # all protocol-owned fields are already bounded before this point.
        envelope["failure"]["root_cause_key"] = "truncated"
        if "guardrail_request" in envelope:
            envelope["guardrail_request"]["root_cause_key"] = "truncated"
        serialized = compact_json(envelope)
    return serialized


def build_failure_envelope(
    failure: FailureAnalysis,
    *,
    count: int,
    tool_name: str,
    result: Any,
    turn_id: str = "",
    tool_call_id: str = "",
) -> str:
    """Return a bounded failure envelope; this function never halts Hermes."""

    message = _short_message(failure.message)
    safe_tool_name = truncate_text(tool_name or "unknown", max_bytes=160, max_lines=1)
    envelope: dict[str, Any] = {
        "version": ENVELOPE_VERSION,
        ENVELOPE_MARKER_KEY: {
            "schema": ENVELOPE_VERSION,
            "kind": "failure_result",
        },
        "result": result,
        # Keep a top-level error so the current native classifier continues
        # to treat the transformed result as a failed tool call.
        "error": f"{failure.code}: {message}",
        "failure": {
            "code": failure.code,
            "message": message,
            "tool_name": safe_tool_name,
            "root_cause_key": failure.root_cause_key,
            "target_fingerprint": failure.target_fingerprint,
            "count": count,
            "retryable": failure.retryable,
        },
        "native_guardrail": {
            "ordinary_repeats": "delegated",
            "consumer": "Hermes ToolCallGuardrailController.after_call",
        },
    }
    requests_halt = failure.requests_halt or (
        failure.retryable and count >= ORDINARY_FAILURE_HALT_AFTER
    )
    if requests_halt:
        envelope["guardrail_request"] = {
            "schema": GUARDRAIL_REQUEST_SCHEMA,
            "action": "halt",
            "code": failure.code.lower(),
            "message": message,
            "tool_name": safe_tool_name,
            "root_cause_key": failure.root_cause_key,
            "count": count,
            "first_seen": count == 1,
            "turn_id": truncate_text(turn_id, max_bytes=160, max_lines=1),
            "tool_call_id": truncate_text(tool_call_id, max_bytes=160, max_lines=1),
            "consumer_required": True,
        }
    return _fit_envelope(envelope, result)


def parse_envelope(value: Any) -> Optional[Mapping[str, Any]]:
    """Recognize only a complete, internally consistent plugin envelope."""

    if isinstance(value, Mapping):
        payload = value
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, Mapping):
            return None
        payload = parsed
    else:
        return None
    if payload.get("version") != ENVELOPE_VERSION:
        return None
    marker = payload.get(ENVELOPE_MARKER_KEY)
    if not isinstance(marker, Mapping):
        return None
    if marker.get("schema") != ENVELOPE_VERSION or marker.get("kind") != "failure_result":
        return None
    if "result" not in payload:
        return None
    failure = payload.get("failure")
    native = payload.get("native_guardrail")
    if not isinstance(failure, Mapping) or not isinstance(native, Mapping):
        return None
    for key in ("code", "message", "tool_name", "root_cause_key", "target_fingerprint"):
        if not isinstance(failure.get(key), str) or not failure.get(key):
            return None
    if (
        not isinstance(failure.get("count"), int)
        or isinstance(failure.get("count"), bool)
        or failure.get("count") < 1
    ):
        return None
    if not isinstance(failure.get("retryable"), bool):
        return None
    expected_error = f"{failure['code']}: {failure['message']}"
    if payload.get("error") != expected_error:
        return None
    if native.get("ordinary_repeats") != "delegated":
        return None
    if native.get("consumer") != "Hermes ToolCallGuardrailController.after_call":
        return None
    if "guardrail_request" in payload:
        request = parse_halt_request(payload)
        if request is None:
            return None
        expected = {
            "code": str(failure["code"]).lower(),
            "message": failure["message"],
            "tool_name": failure["tool_name"],
            "count": failure["count"],
            "root_cause_key": failure["root_cause_key"],
        }
        if any(request.get(key) != expected_value for key, expected_value in expected.items()):
            return None
    return payload


def parse_halt_request(value: Any) -> Optional[dict[str, Any]]:
    """Parse the generic Hermes request, independent of any plugin envelope."""

    if isinstance(value, Mapping):
        envelope = value
    elif isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, Mapping):
            return None
        envelope = parsed
    else:
        return None
    request = envelope.get("guardrail_request")
    if not isinstance(request, Mapping):
        return None
    if request.get("schema") != GUARDRAIL_REQUEST_SCHEMA:
        return None
    if request.get("action") != "halt":
        return None
    for key in ("code", "message", "tool_name"):
        if not isinstance(request.get(key), str) or not request.get(key):
            return None
    if (
        not isinstance(request.get("count"), int)
        or isinstance(request.get("count"), bool)
        or request.get("count") < 1
    ):
        return None
    return dict(request)
