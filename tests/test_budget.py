from __future__ import annotations

import json
import unittest

from hermes_runtime_guardrails.budget import (
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_LINES,
    compact_json,
    enforce_budget,
    text_lines,
    utf8_bytes,
)


class BudgetTests(unittest.TestCase):
    def assert_bounded(self, value: object) -> None:
        rendered = value if isinstance(value, str) else compact_json(value)
        self.assertLessEqual(utf8_bytes(rendered), MAX_OUTPUT_BYTES)
        self.assertLessEqual(text_lines(rendered), MAX_OUTPUT_LINES)

    def test_plain_cjk_text_is_limited_by_utf8_bytes(self) -> None:
        outcome = enforce_budget("青" * 5000)
        self.assertTrue(outcome.changed)
        self.assert_bounded(outcome.value)
        self.assertIn("runtime-guardrails", outcome.value)

    def test_plain_text_is_limited_to_two_hundred_lines(self) -> None:
        outcome = enforce_budget("\n".join(f"line-{index}" for index in range(500)))
        self.assertTrue(outcome.changed)
        self.assertEqual(text_lines(outcome.value), MAX_OUTPUT_LINES)
        self.assertIn("line-0", outcome.value)
        self.assertIn("line-499", outcome.value)

    def test_large_json_string_remains_valid_json(self) -> None:
        source = json.dumps({"items": ["青" * 5000]}, ensure_ascii=False)
        outcome = enforce_budget(source)
        self.assertTrue(outcome.changed)
        parsed = json.loads(outcome.value)
        self.assertTrue(parsed["_runtime_guardrails"]["truncated"])
        self.assert_bounded(outcome.value)

    def test_large_mapping_becomes_a_bounded_structured_envelope(self) -> None:
        source = {"items": ["x" * 20000]}
        outcome = enforce_budget(source)
        self.assertTrue(outcome.changed)
        self.assertIsInstance(outcome.value, dict)
        self.assertTrue(outcome.value["_runtime_guardrails"]["truncated"])
        self.assert_bounded(outcome.value)

    def test_multimodal_result_is_same_object_and_unchanged(self) -> None:
        source = {
            "_multimodal": True,
            "content": [
                {"type": "text", "text": "x" * 30000},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
            ],
        }
        outcome = enforce_budget(source)
        self.assertIs(outcome.value, source)
        self.assertFalse(outcome.changed)
        self.assertTrue(outcome.multimodal)

    def test_nested_image_type_in_business_json_is_not_multimodal(self) -> None:
        source = {
            "catalog": {
                "type": "image",
                "description": "x" * 15000,
            }
        }
        outcome = enforce_budget(source)
        self.assertTrue(outcome.changed)
        self.assertFalse(outcome.multimodal)
        self.assert_bounded(outcome.value)

    def test_multimodal_flag_without_top_level_content_list_is_budgeted(self) -> None:
        source = {"_multimodal": True, "content": "x" * 15000}
        outcome = enforce_budget(source)
        self.assertTrue(outcome.changed)
        self.assertFalse(outcome.multimodal)
        self.assert_bounded(outcome.value)

    def test_budget_is_idempotent_after_first_truncation(self) -> None:
        first = enforce_budget("青" * 5000)
        second = enforce_budget(first.value)
        self.assertFalse(second.changed)
        self.assertEqual(second.value, first.value)


if __name__ == "__main__":
    unittest.main()
