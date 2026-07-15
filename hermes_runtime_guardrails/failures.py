"""Failure classification, root-cause normalization, and per-turn counting."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from .budget import compact_json


AUTH_FAILURE_CODES = frozenset({"MISSING_CREDENTIALS", "UNAUTHORIZED", "FORBIDDEN"})

_WRAPPER_KEYS = ("result", "response", "data", "body")
_SIGNAL_KEYS = {
    "code",
    "error",
    "error_code",
    "error_type",
    "exit_code",
    "failed",
    "http_status",
    "message",
    "ok",
    "output",
    "returncode",
    "status",
    "status_code",
    "success",
}
_SCOPE_KEYS = (
    "target_scope",
    "scope",
    "environment",
    "namespace",
    "cluster",
    "base_url",
    "host",
)
_DOMAIN_KEYS = ("auth_domain", "provider", "vendor")
_TARGET_KEYS = (
    "service",
    "target",
    "project",
    "application",
    "app",
    "component",
    "module",
    "repository",
    "repo",
    "database",
    "db",
)
_KNOWN_DOMAINS = ("openai", "anthropic", "github", "dingtalk", "feishu", "alibaba", "qwen")

_MISSING_CREDENTIALS_PATTERNS = (
    re.compile(
        r"\b(?:missing|no|absent|unset|unavailable|not[\s_-]+configured|not[\s_-]+found)\b"
        r".{0,60}\b(?:credential|credentials|api[\s_-]*(?:key|token)|access[\s_-]*token|"
        r"bearer[\s_-]*token|auth(?:entication|orization)?[\s_-]*token|oauth2?[\s_-]*token|"
        r"refresh[\s_-]*token|client[\s_-]*secret|authorization[\s_-]*header)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:credential|credentials|api[\s_-]*(?:key|token)|access[\s_-]*token|"
        r"bearer[\s_-]*token|auth(?:entication|orization)?[\s_-]*token|oauth2?[\s_-]*token|"
        r"refresh[\s_-]*token|client[\s_-]*secret|authorization[\s_-]*header)\b"
        r".{0,60}\b(?:missing|required|unset|not[\s_-]+configured|not[\s_-]+found)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:缺少|没有|未配置|找不到).{0,30}(?:凭据|API[\s_-]*密钥|API[\s_-]*key|"
        r"访问令牌|认证令牌|授权令牌|认证[\s_-]*token|授权[\s_-]*token|客户端密钥)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:凭据|API[\s_-]*密钥|API[\s_-]*key|访问令牌|认证令牌|授权令牌|"
        r"认证[\s_-]*token|授权[\s_-]*token|客户端密钥).{0,30}(?:缺失|未配置|不存在|必需)",
        re.IGNORECASE,
    ),
)
_STATUS_401 = re.compile(r"(?<!\d)401(?!\d)")
_STATUS_403 = re.compile(r"(?<!\d)403(?!\d)")
_PLAIN_401_FAILURE = re.compile(
    r"^\s*(?:(?:http(?:\s+(?:error|status))?|status(?:\s+code)?|error)\s*[:=-]?\s*401(?!\d)"
    r"|401(?!\d).{0,24}\bunauthorized\b|unauthorized\b)",
    re.IGNORECASE,
)
_PLAIN_403_FAILURE = re.compile(
    r"^\s*(?:(?:http(?:\s+(?:error|status))?|status(?:\s+code)?|error)\s*[:=-]?\s*403(?!\d)"
    r"|403(?!\d).{0,24}\bforbidden\b|forbidden\b)",
    re.IGNORECASE,
)
_PLAIN_MISSING_CREDENTIALS_FAILURE = re.compile(
    r"^\s*(?:(?:error|failed|failure)\s*[:=-]\s*)?"
    r"(?:(?:missing|absent|unset|unavailable|not[\s_-]+configured|not[\s_-]+found)\b"
    r".{0,60}\b(?:credential|credentials|api[\s_-]*(?:key|token)|access[\s_-]*token|"
    r"bearer[\s_-]*token|auth(?:entication|orization)?[\s_-]*token|oauth2?[\s_-]*token|"
    r"refresh[\s_-]*token|client[\s_-]*secret|authorization[\s_-]*header)\b"
    r"|(?:credential|credentials|api[\s_-]*(?:key|token)|access[\s_-]*token|"
    r"bearer[\s_-]*token|auth(?:entication|orization)?[\s_-]*token|oauth2?[\s_-]*token|"
    r"refresh[\s_-]*token|client[\s_-]*secret|authorization[\s_-]*header)\b"
    r".{0,60}\b(?:missing|required|unset|not[\s_-]+configured|not[\s_-]+found)\b"
    r"|(?:缺少|未配置|找不到).{0,30}(?:凭据|API[\s_-]*密钥|API[\s_-]*key|访问令牌|"
    r"认证令牌|授权令牌|认证[\s_-]*token|授权[\s_-]*token|客户端密钥)"
    r"|(?:凭据|API[\s_-]*密钥|API[\s_-]*key|访问令牌|认证令牌|授权令牌|"
    r"认证[\s_-]*token|授权[\s_-]*token|客户端密钥).{0,30}(?:缺失|未配置|不存在|必需))",
    re.IGNORECASE,
)
_MISSING_CREDENTIAL_CODES = {
    "ACCESS_TOKEN_MISSING",
    "API_KEY_MISSING",
    "AUTH_TOKEN_MISSING",
    "BEARER_TOKEN_MISSING",
    "CREDENTIALS_MISSING",
    "CREDENTIALS_REQUIRED",
    "MISSING_ACCESS_TOKEN",
    "MISSING_API_KEY",
    "MISSING_AUTH_TOKEN",
    "MISSING_BEARER_TOKEN",
    "MISSING_CREDENTIAL",
    "MISSING_CREDENTIALS",
    "NO_CREDENTIALS",
}
_TARGET_STOPWORDS = {
    "a",
    "an",
    "app",
    "application",
    "code",
    "component",
    "database",
    "db",
    "error",
    "failed",
    "failure",
    "has",
    "is",
    "missing",
    "module",
    "no",
    "none",
    "not",
    "pod",
    "project",
    "ready",
    "repo",
    "repository",
    "service",
    "target",
    "the",
    "this",
    "tool",
    "unknown",
}
_TARGET_PATTERNS = (
    re.compile(
        r"\b(?:service|target|project|application|app|component|module|repository|repo|database|db)"
        r"(?:[\s_-]+name)?\s*[:=/\s]\s*[\"']?([A-Za-z0-9][A-Za-z0-9._-]{1,63})",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b([A-Za-z0-9][A-Za-z0-9._-]{1,63})\s+"
        r"(?:service|application|app|component|module|project|repository|database)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"/(?:services?|apps?|projects?|components?|modules?|repos(?:itories)?|databases?)/"
        r"([A-Za-z0-9][A-Za-z0-9._-]{1,63})(?:[/\s?]|$)",
        re.IGNORECASE,
    ),
    re.compile(r"https?://([A-Za-z0-9][A-Za-z0-9-]{1,63})(?:[.:/-]|$)", re.IGNORECASE),
    re.compile(r"\b(?:check|get|find)[_-]?(?:service|app)\s*\(\s*[\"']([A-Za-z0-9._-]{2,64})", re.IGNORECASE),
    re.compile(r"\b(?:no[\s_-]+ready[\s_-]+pod|not[\s_-]+ready)\s+(?:for\s+)?([A-Za-z0-9._-]{2,64})", re.IGNORECASE),
)
_TEXT_ERROR_CODE = re.compile(
    r"\b(?:error[\s_-]*code|error[\s_-]*type)\s*[:=]\s*[\"']?([A-Za-z][A-Za-z0-9_-]{2,95})",
    re.IGNORECASE,
)
_LEADING_ERROR_CODE = re.compile(
    r"(?:^|\n)\s*(?:error\s*[:=-]\s*)?([A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+)\b"
)
_GENERIC_EXECUTE_ERROR = re.compile(r"^Script exited with code -?\d+$", re.IGNORECASE)


@dataclass(frozen=True)
class FailureAnalysis:
    failed: bool
    code: str = ""
    message: str = ""
    retryable: bool = True
    http_status: Optional[int] = None
    scope: str = "-"
    auth_domain: str = "-"
    target_fingerprint: str = "-"
    root_cause_key: str = ""

    @property
    def requests_halt(self) -> bool:
        return self.failed and self.code in AUTH_FAILURE_CODES


def _parse_mapping(value: Any) -> Optional[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        return value
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _parse_embedded_mapping(text: str) -> Optional[Mapping[str, Any]]:
    """Parse a JSON object from an official wrapper's string ``output``."""

    direct = _parse_mapping(text)
    if direct is not None:
        return direct
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(text[index:])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(parsed, Mapping) and any(key in parsed for key in _SIGNAL_KEYS):
            return parsed
    return None


def _output_text(mapping: Optional[Mapping[str, Any]]) -> str:
    if not mapping:
        return ""
    output = mapping.get("output")
    return output if isinstance(output, str) else ""


def _embedded_output_mapping(mapping: Optional[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    output = _output_text(mapping)
    return _parse_embedded_mapping(output) if output else None


def _signal_mapping(mapping: Mapping[str, Any]) -> Mapping[str, Any]:
    if any(key in mapping for key in _SIGNAL_KEYS):
        return mapping
    current = mapping
    for _ in range(4):
        nested = next((current.get(key) for key in _WRAPPER_KEYS if isinstance(current.get(key), Mapping)), None)
        if not isinstance(nested, Mapping):
            break
        current = nested
        if any(key in current for key in _SIGNAL_KEYS):
            return current
    return mapping


def _scalar(mapping: Optional[Mapping[str, Any]], keys: tuple[str, ...]) -> Optional[str]:
    if not mapping:
        return None
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                return text
    return None


def _int_status(mapping: Optional[Mapping[str, Any]]) -> Optional[int]:
    if not mapping:
        return None
    for key in ("status_code", "http_status", "status"):
        value = mapping.get(key)
        if isinstance(value, bool):
            continue
        try:
            status = int(value)
        except (TypeError, ValueError):
            continue
        if 100 <= status <= 599:
            return status
    return None


def _message(mapping: Optional[Mapping[str, Any]], raw_text: str) -> str:
    if mapping:
        error = mapping.get("error")
        if isinstance(error, Mapping):
            nested = _scalar(error, ("message", "detail", "description", "error_description"))
            if nested:
                return nested
        elif isinstance(error, str) and error.strip():
            return error.strip()
        direct = _scalar(mapping, ("message", "detail", "error_description", "stderr", "output"))
        if direct:
            return direct
    return raw_text.strip()


def _normalize_code(raw_code: Any) -> str:
    if raw_code is None or isinstance(raw_code, bool):
        return ""
    text = str(raw_code).strip()
    if not text or text in {"0", "200"}:
        return ""
    if text == "401":
        return "UNAUTHORIZED"
    if text == "403":
        return "FORBIDDEN"
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").upper()
    return normalized[:96]


def _explicit_code(mapping: Optional[Mapping[str, Any]]) -> tuple[str, bool]:
    if not mapping:
        return "", False
    for key in ("error_code", "error_type"):
        if key in mapping:
            code = _normalize_code(mapping.get(key))
            if code:
                return code, True
    error = mapping.get("error")
    if isinstance(error, Mapping):
        for key in ("code", "error_code", "type"):
            if key in error:
                code = _normalize_code(error.get(key))
                if code:
                    return code, True
    code = _normalize_code(mapping.get("code"))
    return code, False


def _explicit_code_from_text(text: str) -> str:
    match = _TEXT_ERROR_CODE.search(text)
    if match:
        return _normalize_code(match.group(1))
    leading = _LEADING_ERROR_CODE.search(text)
    return _normalize_code(leading.group(1)) if leading else ""


def _has_missing_credentials(text: str) -> bool:
    return any(pattern.search(text) for pattern in _MISSING_CREDENTIALS_PATTERNS)


def _failed_signal(mapping: Optional[Mapping[str, Any]], raw_text: str, status: Optional[int]) -> bool:
    if status is not None and status >= 400:
        return True
    if mapping:
        if mapping.get("success") is False or mapping.get("ok") is False or mapping.get("failed") is True:
            return True
        for exit_key in ("exit_code", "returncode"):
            exit_code = mapping.get(exit_key)
            if not isinstance(exit_code, bool):
                try:
                    if exit_code is not None and int(exit_code) != 0:
                        return True
                except (TypeError, ValueError):
                    pass
        error = mapping.get("error")
        if error not in (None, "", False, 0, [], {}):
            return True
        status_text = mapping.get("status")
        if isinstance(status_text, str) and status_text.strip().lower() in {"error", "failed", "failure"}:
            return True
        if "error_code" in mapping or "error_type" in mapping:
            return True
    return bool(re.match(r"^\s*(?:error|failed|failure)\b", raw_text, re.IGNORECASE))


def _normalize_dimension(value: Optional[str]) -> str:
    if not value:
        return "-"
    normalized = re.sub(r"\s+", " ", value.strip().lower())
    return normalized[:160] or "-"


def _domain(
    mapping: Optional[Mapping[str, Any]],
    inner: Optional[Mapping[str, Any]],
    args: Optional[Mapping[str, Any]],
    text: str,
) -> str:
    direct = _scalar(args, _DOMAIN_KEYS) or _scalar(inner, _DOMAIN_KEYS) or _scalar(mapping, _DOMAIN_KEYS)
    if direct:
        return _normalize_dimension(direct)
    lowered = text.lower()
    for candidate in _KNOWN_DOMAINS:
        if re.search(rf"\b{re.escape(candidate)}\b", lowered):
            return candidate
    return "-"


def _normalize_target_candidate(value: str) -> Optional[str]:
    candidate = value.strip().strip("\"'`[](){}<>").lower()
    candidate = re.sub(r"[^a-z0-9._-]+", "-", candidate).strip("-._")
    if not candidate or len(candidate) < 2 or len(candidate) > 64:
        return None
    if candidate in _TARGET_STOPWORDS:
        return None
    return candidate


def _target_candidate_from_text(text: str) -> Optional[str]:
    for pattern in _TARGET_PATTERNS:
        for match in pattern.finditer(text):
            candidate = _normalize_target_candidate(match.group(1))
            if candidate is not None:
                return candidate
    return None


def _target_fingerprint(
    *,
    mapping: Optional[Mapping[str, Any]],
    inner: Optional[Mapping[str, Any]],
    args: Optional[Mapping[str, Any]],
    message: str,
    output: str,
) -> str:
    for source in (inner, mapping, args):
        direct = _scalar(source, _TARGET_KEYS)
        if direct:
            candidate = _target_candidate_from_text(direct) or _normalize_target_candidate(direct)
            if candidate:
                return "sha256:" + hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]

    command_or_code = _scalar(args, ("command", "code")) or ""
    for text in (message, output, command_or_code):
        candidate = _target_candidate_from_text(text)
        if candidate:
            return "sha256:" + hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:12]
    return "-"


def _generic_fingerprint(message: str) -> str:
    normalized = message.lower()
    normalized = re.sub(r"\b(?:terminal|execute[_ -]?code|tool|wrapper)\b\s*[:=-]?", " ", normalized)
    normalized = re.sub(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "<uuid>", normalized)
    normalized = re.sub(r"\b0x[0-9a-f]+\b", "<hex>", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def analyze_failure(
    result: Any,
    *,
    tool_name: str = "",
    args: Optional[Mapping[str, Any]] = None,
) -> FailureAnalysis:
    """Classify a result without using the wrapper/tool name as root identity."""

    del tool_name  # Wrapper identity must not split one root cause.
    raw_mapping = _parse_mapping(result)
    mapping = _signal_mapping(raw_mapping) if raw_mapping else None
    raw_text = result if isinstance(result, str) else compact_json(result)
    output_text = _output_text(mapping)
    inner = _embedded_output_mapping(mapping)
    inner_message = _message(inner, "") if inner else ""
    outer_message = _message(mapping, "") if mapping else ""
    output_message = output_text.strip()
    if inner_message:
        message = inner_message
    elif output_message and (not outer_message or _GENERIC_EXECUTE_ERROR.fullmatch(outer_message)):
        message = output_message
    else:
        message = outer_message or output_message or raw_text.strip()
    combined_text = f"{message}\n{output_text}\n{raw_text}"
    inner_status = _int_status(inner)
    status = inner_status or _int_status(mapping)
    inner_code, inner_strong = _explicit_code(inner)
    outer_code, outer_strong = _explicit_code(mapping)
    text_code = _explicit_code_from_text(output_text)
    explicit_code = inner_code or outer_code or text_code
    strong_code = inner_strong or outer_strong or bool(text_code)
    base_failed = (
        _failed_signal(mapping, raw_text, status)
        or _failed_signal(inner, output_text, inner_status)
        or _failed_signal(None, output_text, None)
    )
    plain_missing_credentials = bool(
        mapping is None and _PLAIN_MISSING_CREDENTIALS_FAILURE.search(raw_text)
    )
    missing_credentials = _has_missing_credentials(combined_text) and (
        base_failed or plain_missing_credentials
    )

    if explicit_code in _MISSING_CREDENTIAL_CODES or missing_credentials:
        code = "MISSING_CREDENTIALS"
    elif status == 401 or (base_failed and _STATUS_401.search(combined_text)) or (
        mapping is None and _PLAIN_401_FAILURE.search(combined_text)
    ):
        code = "UNAUTHORIZED"
    elif status == 403 or (base_failed and _STATUS_403.search(combined_text)) or (
        mapping is None and _PLAIN_403_FAILURE.search(combined_text)
    ):
        code = "FORBIDDEN"
    else:
        code = explicit_code

    failed = base_failed or strong_code or code in AUTH_FAILURE_CODES
    if not failed:
        return FailureAnalysis(failed=False)

    if not code:
        code = "TOOL_FAILURE"
    scope = _normalize_dimension(
        _scalar(args, _SCOPE_KEYS) or _scalar(inner, _SCOPE_KEYS) or _scalar(mapping, _SCOPE_KEYS)
    )
    auth_domain = _domain(mapping, inner, args, combined_text)
    target_fingerprint = _target_fingerprint(
        mapping=mapping,
        inner=inner,
        args=args,
        message=message,
        output=output_text,
    )
    root_code = code
    if code == "TOOL_FAILURE":
        root_code = f"{code}:{_generic_fingerprint(message or raw_text)}"
    root_cause_key = (
        f"{root_code}|target={target_fingerprint}|scope={scope}|auth={auth_domain}"
    )

    retryable_value = inner.get("retryable") if inner and "retryable" in inner else (
        mapping.get("retryable") if mapping else None
    )
    retryable = bool(retryable_value) if isinstance(retryable_value, bool) else True
    if code in AUTH_FAILURE_CODES:
        retryable = False

    return FailureAnalysis(
        failed=True,
        code=code,
        message=message or code,
        retryable=retryable,
        http_status=status,
        scope=scope,
        auth_domain=auth_domain,
        target_fingerprint=target_fingerprint,
        root_cause_key=root_cause_key,
    )


@dataclass
class _ContextCounts:
    counts: dict[str, int] = field(default_factory=dict)
    events: OrderedDict[str, tuple[str, int]] = field(default_factory=OrderedDict)


class FailureTracker:
    """Thread-safe, bounded, per-turn root-cause counter."""

    def __init__(self, *, max_contexts: int = 256, max_events_per_context: int = 2048) -> None:
        self._max_contexts = max_contexts
        self._max_events_per_context = max_events_per_context
        self._contexts: OrderedDict[str, _ContextCounts] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def context_key(*, turn_id: str = "", task_id: str = "", session_id: str = "") -> str:
        session = session_id or "-"
        if turn_id:
            return f"session={session}|turn={turn_id}"
        if task_id:
            return f"session={session}|task={task_id}"
        return f"session={session}"

    def record(
        self,
        failure: FailureAnalysis,
        *,
        turn_id: str = "",
        task_id: str = "",
        session_id: str = "",
        tool_call_id: str = "",
    ) -> int:
        if not failure.failed or not failure.root_cause_key:
            return 0
        context_key = self.context_key(turn_id=turn_id, task_id=task_id, session_id=session_id)
        with self._lock:
            context = self._contexts.setdefault(context_key, _ContextCounts())
            self._contexts.move_to_end(context_key)
            if tool_call_id and tool_call_id in context.events:
                root, count = context.events[tool_call_id]
                if root == failure.root_cause_key:
                    return count
            count = context.counts.get(failure.root_cause_key, 0) + 1
            context.counts[failure.root_cause_key] = count
            if tool_call_id:
                context.events[tool_call_id] = (failure.root_cause_key, count)
                context.events.move_to_end(tool_call_id)
                while len(context.events) > self._max_events_per_context:
                    context.events.popitem(last=False)
            while len(self._contexts) > self._max_contexts:
                self._contexts.popitem(last=False)
            return count

    def clear_session(self, session_id: str) -> None:
        prefix = f"session={session_id or '-'}"
        with self._lock:
            for key in [key for key in self._contexts if key.startswith(prefix)]:
                self._contexts.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._contexts.clear()
