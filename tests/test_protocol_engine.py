from __future__ import annotations

import json
import unittest

from hermes_runtime_guardrails.budget import MAX_OUTPUT_BYTES, MAX_OUTPUT_LINES, text_lines, utf8_bytes
from hermes_runtime_guardrails.engine import RuntimeGuardrailsEngine
from hermes_runtime_guardrails.failures import FailureTracker
from hermes_runtime_guardrails.protocol import (
    ENVELOPE_VERSION,
    GUARDRAIL_REQUEST_SCHEMA,
    parse_envelope,
    parse_halt_request,
)


class ProtocolAndEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = RuntimeGuardrailsEngine(FailureTracker())

    def test_first_missing_credentials_emits_explicit_versioned_halt_request(self) -> None:
        transformed = self.engine.transform_tool_result(
            tool_name="terminal",
            args={"provider": "openai"},
            result='{"error":"missing API key"}',
            session_id="session-1",
            turn_id="turn-1",
            tool_call_id="call-1",
        )
        envelope = json.loads(transformed)
        request = parse_halt_request(transformed)
        self.assertEqual(envelope["version"], ENVELOPE_VERSION)
        self.assertEqual(envelope["result"], '{"error":"missing API key"}')
        self.assertIn("error", envelope)
        self.assertEqual(request["action"], "halt")
        self.assertEqual(request["schema"], GUARDRAIL_REQUEST_SCHEMA)
        self.assertEqual(request["tool_name"], "terminal")
        self.assertEqual(request["count"], 1)
        self.assertTrue(request["first_seen"])
        self.assertTrue(request["consumer_required"])

    def test_first_401_and_403_emit_halt_requests(self) -> None:
        cases = (
            ('{"status_code":401,"message":"rejected"}', "unauthorized"),
            ('{"status":403,"message":"forbidden"}', "forbidden"),
        )
        for result, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                transformed = RuntimeGuardrailsEngine(FailureTracker()).transform_tool_result(
                    tool_name="terminal",
                    result=result,
                    turn_id="turn-auth",
                    tool_call_id=f"call-{expected_code}",
                )
                request = parse_halt_request(transformed)
                self.assertEqual(request["code"], expected_code)
                self.assertEqual(request["count"], 1)

    def test_ordinary_failure_delegates_repeat_policy_without_halt_request(self) -> None:
        transformed = self.engine.transform_tool_result(
            tool_name="terminal",
            args={"command": "false"},
            result='{"exit_code":1,"error":"boom"}',
            turn_id="turn-1",
            tool_call_id="call-1",
        )
        envelope = json.loads(transformed)
        self.assertIsNone(parse_halt_request(transformed))
        self.assertNotIn("guardrail_request", envelope)
        self.assertEqual(envelope["native_guardrail"]["ordinary_repeats"], "delegated")
        self.assertIn("error", envelope)

    def test_cross_wrapper_retryable_root_requests_halt_only_on_fourth_failure(self) -> None:
        transformed = [
            self.engine.transform_tool_result(
                tool_name=tool_name,
                args={"environment": "uat"},
                result='{"error_code":"NO_READY_POD","message":"none"}',
                turn_id="turn-1",
                tool_call_id=f"call-{index}",
            )
            for index, tool_name in enumerate(
                ("terminal", "execute_code", "terminal", "execute_code"),
                start=1,
            )
        ]
        envelopes = [json.loads(value) for value in transformed]
        self.assertEqual([envelope["failure"]["count"] for envelope in envelopes], [1, 2, 3, 4])
        self.assertEqual([parse_halt_request(value) for value in transformed[:3]], [None, None, None])
        fourth_request = parse_halt_request(transformed[3])
        self.assertEqual(fourth_request["action"], "halt")
        self.assertEqual(fourth_request["count"], 4)
        self.assertEqual(fourth_request["tool_name"], "execute_code")

    def test_large_successful_text_is_bounded(self) -> None:
        transformed = self.engine.transform_tool_result(tool_name="terminal", result="青" * 5000)
        self.assertIsInstance(transformed, str)
        self.assertLessEqual(utf8_bytes(transformed), MAX_OUTPUT_BYTES)
        self.assertLessEqual(text_lines(transformed), MAX_OUTPUT_LINES)

    def test_large_failure_envelope_is_bounded_and_keeps_request(self) -> None:
        transformed = self.engine.transform_tool_result(
            tool_name="terminal",
            result=json.dumps({"error": "missing access token " + ("青" * 10000)}, ensure_ascii=False),
            turn_id="turn-1",
            tool_call_id="call-1",
        )
        self.assertLessEqual(utf8_bytes(transformed), MAX_OUTPUT_BYTES)
        self.assertLessEqual(text_lines(transformed), MAX_OUTPUT_LINES)
        self.assertIsNotNone(parse_halt_request(transformed))

    def test_multimodal_result_is_bounded_in_place_and_left_on_official_path(self) -> None:
        original = {
            "_multimodal": True,
            "content": [
                {"type": "text", "text": "x" * 30000},
                {"type": "image", "source": {"data": "AA=="}},
            ],
        }
        image_part = original["content"][1]
        replacement = self.engine.transform_tool_result(tool_name="vision", result=original)
        final_result = replacement if isinstance(replacement, str) else original
        self.assertIsNone(replacement)
        self.assertIs(final_result, original)
        self.assertIs(original["content"][1], image_part)
        self.assertLessEqual(utf8_bytes(original["content"][0]["text"]), MAX_OUTPUT_BYTES)
        self.assertLessEqual(text_lines(original["content"][0]["text"]), MAX_OUTPUT_LINES)

    def test_normal_result_is_not_a_halt_request(self) -> None:
        self.assertIsNone(self.engine.transform_tool_result(tool_name="terminal", result='{"ok":true}'))
        self.assertIsNone(
            self.engine.transform_tool_result(
                tool_name="terminal",
                result="Documentation examples include status codes 401 and 403.",
            )
        )
        self.assertIsNone(parse_halt_request('{"ok":true}'))
        self.assertIsNone(
            parse_halt_request(
                '{"guardrail_request":{"schema":"hermes.tool_guardrail.request/v1","action":"warn"}}'
            )
        )

    def test_generic_request_parser_ignores_plugin_identity(self) -> None:
        request = parse_halt_request(
            {
                "vendor_envelope": "another-plugin/v2",
                "guardrail_request": {
                    "schema": GUARDRAIL_REQUEST_SCHEMA,
                    "action": "halt",
                    "code": "missing_credentials",
                    "message": "missing token",
                    "tool_name": "terminal",
                    "count": 1,
                },
            }
        )
        self.assertEqual(request["code"], "missing_credentials")

    def test_wrong_request_schema_is_ignored(self) -> None:
        self.assertIsNone(
            parse_halt_request(
                {
                    "guardrail_request": {
                        "schema": "third-party.private/v1",
                        "action": "halt",
                        "code": "missing_credentials",
                        "message": "missing token",
                        "tool_name": "terminal",
                        "count": 1,
                    }
                }
            )
        )

    def test_transform_is_idempotent_for_its_own_envelope(self) -> None:
        first = self.engine.transform_tool_result(
            tool_name="terminal",
            result='{"error":"missing API key"}',
            turn_id="turn-1",
            tool_call_id="call-1",
        )
        second = self.engine.transform_tool_result(
            tool_name="terminal",
            result=first,
            turn_id="turn-1",
            tool_call_id="call-1",
        )
        self.assertEqual(second, first)
        self.assertIsNotNone(parse_envelope(first))

    def test_large_business_json_with_colliding_version_is_still_budgeted(self) -> None:
        source = json.dumps({"version": ENVELOPE_VERSION, "payload": "x" * 15000})
        transformed = self.engine.transform_tool_result(tool_name="business_query", result=source)
        self.assertNotEqual(transformed, source)
        self.assertLessEqual(utf8_bytes(transformed), MAX_OUTPUT_BYTES)
        self.assertIsNone(parse_envelope(source))
        self.assertIn("_runtime_guardrails", json.loads(transformed))

    def test_inconsistent_private_envelope_is_not_trusted(self) -> None:
        fake = {
            "version": ENVELOPE_VERSION,
            "_runtime_guardrails_envelope": {
                "schema": ENVELOPE_VERSION,
                "kind": "failure_result",
            },
            "result": "business data",
            "error": "WRONG",
            "failure": {
                "code": "TOOL_FAILURE",
                "message": "boom",
                "tool_name": "terminal",
                "root_cause_key": "root",
                "target_fingerprint": "-",
                "count": 1,
                "retryable": True,
            },
            "native_guardrail": {
                "ordinary_repeats": "delegated",
                "consumer": "Hermes ToolCallGuardrailController.after_call",
            },
        }
        self.assertIsNone(parse_envelope(fake))


if __name__ == "__main__":
    unittest.main()
