"""Pure orchestration for the ``transform_tool_result`` plugin hook."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .budget import compact_json, enforce_budget, is_multimodal
from .failures import FailureTracker, analyze_failure
from .protocol import build_failure_envelope, parse_envelope


class RuntimeGuardrailsEngine:
    def __init__(self, tracker: Optional[FailureTracker] = None) -> None:
        self.tracker = tracker or FailureTracker()

    def transform_tool_result(
        self,
        *,
        tool_name: str = "",
        args: Optional[Mapping[str, Any]] = None,
        result: Any = None,
        task_id: str = "",
        session_id: str = "",
        tool_call_id: str = "",
        turn_id: str = "",
        **_: Any,
    ) -> Optional[str]:
        """Return a replacement string, or ``None`` to preserve the result.

        Official multimodal mappings are budgeted in place and still return
        ``None`` so Hermes retains the structured image-bearing result.
        """

        if is_multimodal(result):
            enforce_budget(result)
            return None
        if parse_envelope(result) is not None:
            return result if isinstance(result, str) else compact_json(result)

        failure = analyze_failure(result, tool_name=tool_name, args=args)
        budgeted = enforce_budget(result)
        if failure.failed:
            count = self.tracker.record(
                failure,
                turn_id=turn_id,
                task_id=task_id,
                session_id=session_id,
                tool_call_id=tool_call_id,
            )
            return build_failure_envelope(
                failure,
                count=count,
                tool_name=tool_name,
                result=budgeted.value,
                turn_id=turn_id,
                tool_call_id=tool_call_id,
            )

        if not budgeted.changed:
            return None
        if isinstance(budgeted.value, str):
            return budgeted.value
        return compact_json(budgeted.value)

    def on_session_start(self, *, session_id: str = "", **_: Any) -> None:
        self.tracker.clear_session(session_id)

    def on_session_end(self, *, session_id: str = "", **_: Any) -> None:
        self.tracker.clear_session(session_id)
