from __future__ import annotations

import json
import unittest

from hermes_runtime_guardrails.failures import FailureTracker, analyze_failure


def official_terminal_failure(service: str) -> str:
    inner = json.dumps(
        {"error_code": "NO_READY_POD", "message": f"service {service} has no ready pod"}
    )
    return json.dumps({"output": inner, "exit_code": 1, "error": None})


def official_execute_code_failure(service: str) -> str:
    inner = json.dumps(
        {"error_code": "NO_READY_POD", "message": f"service {service} has no ready pod"}
    )
    return json.dumps(
        {
            "status": "error",
            "output": inner,
            "tool_calls_made": 1,
            "duration_seconds": 0.24,
            "error": "Script exited with code 1",
        }
    )


class FailureNormalizationTests(unittest.TestCase):
    def test_same_explicit_root_counts_across_terminal_and_execute_code(self) -> None:
        terminal = analyze_failure(
            official_terminal_failure("agong"),
            tool_name="terminal",
            args={"environment": "uat", "command": "curl http://api.local/services/agong/ready"},
        )
        execute_code = analyze_failure(
            official_execute_code_failure("agong"),
            tool_name="execute_code",
            args={"environment": "uat", "code": "print(check_service('agong'))"},
        )
        self.assertEqual(terminal.code, "NO_READY_POD")
        self.assertEqual(terminal.root_cause_key, execute_code.root_cause_key)
        self.assertEqual(terminal.target_fingerprint, execute_code.target_fingerprint)
        self.assertNotEqual(terminal.target_fingerprint, "-")

        tracker = FailureTracker()
        self.assertEqual(tracker.record(terminal, turn_id="turn-1", tool_call_id="call-1"), 1)
        self.assertEqual(tracker.record(execute_code, turn_id="turn-1", tool_call_id="call-2"), 2)

    def test_generic_wrapper_prefixes_do_not_split_root_cause(self) -> None:
        terminal = analyze_failure('{"error":"terminal: connection refused"}', tool_name="terminal")
        code = analyze_failure('{"error":"execute_code: connection refused"}', tool_name="execute_code")
        self.assertEqual(terminal.root_cause_key, code.root_cause_key)

    def test_different_scope_does_not_merge(self) -> None:
        uat = analyze_failure(
            '{"error_code":"NO_READY_POD","message":"none"}',
            args={"environment": "uat"},
        )
        prod = analyze_failure(
            '{"error_code":"NO_READY_POD","message":"none"}',
            args={"environment": "prod"},
        )
        self.assertNotEqual(uat.root_cause_key, prod.root_cause_key)

    def test_same_explicit_code_for_different_business_targets_does_not_merge(self) -> None:
        agong = analyze_failure(
            official_terminal_failure("agong"),
            tool_name="terminal",
            args={"environment": "uat", "command": "curl http://api.local/services/agong/ready"},
        )
        payment = analyze_failure(
            official_execute_code_failure("payment"),
            tool_name="execute_code",
            args={"environment": "uat", "code": "print(check_service('payment'))"},
        )
        self.assertNotEqual(agong.target_fingerprint, payment.target_fingerprint)
        self.assertNotEqual(agong.root_cause_key, payment.root_cause_key)

    def test_terminal_output_can_contain_json_after_a_log_prefix(self) -> None:
        output = 'probe failed\n{"error_code":"NO_READY_POD","message":"service agong has no ready pod"}'
        wrapped = json.dumps({"output": output, "exit_code": 1, "error": None})
        result = analyze_failure(wrapped, tool_name="terminal")
        self.assertEqual(result.code, "NO_READY_POD")
        self.assertNotEqual(result.target_fingerprint, "-")

    def test_plain_output_error_code_is_parsed_from_official_wrapper(self) -> None:
        wrapped = json.dumps(
            {"output": "NO_READY_POD: service agong has no ready pod", "exit_code": 1, "error": None}
        )
        result = analyze_failure(wrapped, tool_name="terminal")
        self.assertEqual(result.code, "NO_READY_POD")

    def test_command_and_code_targets_merge_without_target_in_message(self) -> None:
        inner = json.dumps({"error_code": "NO_READY_POD", "message": "no ready pod"})
        terminal = analyze_failure(
            json.dumps({"output": inner, "exit_code": 1, "error": None}),
            tool_name="terminal",
            args={"environment": "uat", "command": "curl http://api.local/services/agong/ready"},
        )
        execute_code = analyze_failure(
            json.dumps(
                {
                    "status": "error",
                    "output": inner,
                    "tool_calls_made": 1,
                    "duration_seconds": 0.2,
                    "error": "Script exited with code 1",
                }
            ),
            tool_name="execute_code",
            args={"environment": "uat", "code": "print(check_service('agong'))"},
        )
        self.assertNotEqual(terminal.target_fingerprint, "-")
        self.assertEqual(terminal.target_fingerprint, execute_code.target_fingerprint)
        self.assertEqual(terminal.root_cause_key, execute_code.root_cause_key)

    def test_4015_is_not_misclassified_as_http_401(self) -> None:
        result = analyze_failure('{"error":"upstream business code 4015"}')
        self.assertTrue(result.failed)
        self.assertEqual(result.code, "TOOL_FAILURE")
        self.assertFalse(result.requests_halt)

    def test_successful_text_that_mentions_401_and_403_is_not_a_failure(self) -> None:
        result = analyze_failure("Documentation examples include status codes 401 and 403.")
        self.assertFalse(result.failed)

    def test_explicit_missing_api_key_code_requests_halt(self) -> None:
        result = analyze_failure('{"error_code":"MISSING_API_KEY"}')
        self.assertEqual(result.code, "MISSING_CREDENTIALS")
        self.assertTrue(result.requests_halt)

    def test_missing_credentials_401_and_403_request_first_halt(self) -> None:
        cases = (
            ('{"error":"missing API key for OpenAI"}', "MISSING_CREDENTIALS"),
            ('{"error":"missing access token for OpenAI"}', "MISSING_CREDENTIALS"),
            ('{"error":"bearer token not configured"}', "MISSING_CREDENTIALS"),
            ('{"error":"auth token required"}', "MISSING_CREDENTIALS"),
            ('{"error":"未配置访问令牌"}', "MISSING_CREDENTIALS"),
            ('{"error":"认证令牌缺失"}', "MISSING_CREDENTIALS"),
            ('{"status_code":401,"message":"OpenAI rejected request"}', "UNAUTHORIZED"),
            ('{"status":403,"message":"forbidden"}', "FORBIDDEN"),
        )
        for payload, expected in cases:
            with self.subTest(expected=expected):
                result = analyze_failure(payload)
                self.assertEqual(result.code, expected)
                self.assertTrue(result.requests_halt)
                self.assertFalse(result.retryable)

    def test_plain_missing_api_key_error_requests_halt(self) -> None:
        result = analyze_failure("Missing API key for OpenAI")
        self.assertEqual(result.code, "MISSING_CREDENTIALS")
        self.assertTrue(result.requests_halt)
        self.assertFalse(result.retryable)

    def test_successful_plain_text_that_discusses_credentials_does_not_halt(self) -> None:
        cases = (
            "Documentation example: missing API key for OpenAI",
            "No credentials are missing; the health check passed.",
        )
        for message in cases:
            with self.subTest(message=message):
                result = analyze_failure(message)
                self.assertFalse(result.failed)
                self.assertFalse(result.requests_halt)

    def test_non_authentication_tokens_never_request_halt(self) -> None:
        cases = (
            "pagination token missing",
            "session token missing",
            "business token missing",
            "分页令牌缺失",
            "会话令牌缺失",
            "业务 token 缺失",
        )
        for message in cases:
            with self.subTest(message=message):
                result = analyze_failure(json.dumps({"error": message}, ensure_ascii=False))
                self.assertTrue(result.failed)
                self.assertFalse(result.requests_halt)
                self.assertNotEqual(result.code, "MISSING_CREDENTIALS")

    def test_same_tool_call_id_is_counted_once(self) -> None:
        failure = analyze_failure('{"error_code":"NO_READY_POD","message":"none"}')
        tracker = FailureTracker()
        first = tracker.record(failure, turn_id="turn-1", tool_call_id="call-1")
        duplicate = tracker.record(failure, turn_id="turn-1", tool_call_id="call-1")
        self.assertEqual((first, duplicate), (1, 1))

    def test_nested_lint_error_does_not_override_top_level_success(self) -> None:
        result = analyze_failure({"success": True, "lint": {"status": "error", "output": "SyntaxError"}})
        self.assertFalse(result.failed)


if __name__ == "__main__":
    unittest.main()
