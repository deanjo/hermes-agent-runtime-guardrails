from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FakeContext:
    def __init__(self) -> None:
        self.hooks: dict[str, object] = {}

    def register_hook(self, name: str, callback: object) -> None:
        self.hooks[name] = callback


class PluginRegistrationTests(unittest.TestCase):
    def test_manifest_declares_exact_public_hooks(self) -> None:
        manifest = json.loads((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["kind"], "standalone")
        self.assertEqual(
            set(manifest["provides_hooks"]),
            {"transform_tool_result", "on_session_start", "on_session_end"},
        )

    def test_root_package_loader_registers_exact_hooks(self) -> None:
        module_name = "runtime_guardrails_plugin_fixture"
        spec = importlib.util.spec_from_file_location(
            module_name,
            ROOT / "__init__.py",
            submodule_search_locations=[str(ROOT)],
        )
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            context = FakeContext()
            module.register(context)
        finally:
            for key in [key for key in sys.modules if key == module_name or key.startswith(module_name + ".")]:
                sys.modules.pop(key, None)
        self.assertEqual(
            set(context.hooks),
            {"transform_tool_result", "on_session_start", "on_session_end"},
        )
        transformed = context.hooks["transform_tool_result"](
            tool_name="terminal",
            result='{"error":"missing API key"}',
            turn_id="turn-fixture",
            tool_call_id="call-fixture",
        )
        self.assertEqual(json.loads(transformed)["guardrail_request"]["action"], "halt")

    def test_registered_transform_mutates_multimodal_text_in_place_and_returns_none(self) -> None:
        from hermes_runtime_guardrails.plugin import register

        context = FakeContext()
        register(context)
        source = {
            "_multimodal": True,
            "content": [
                {"type": "text", "text": "x" * 30000},
                {"type": "input_image", "image_url": "data:image/png;base64,AA=="},
            ],
        }
        image_part = source["content"][1]

        replacement = context.hooks["transform_tool_result"](
            tool_name="vision",
            result=source,
        )

        self.assertIsNone(replacement)
        self.assertIs(source["content"][1], image_part)
        self.assertLessEqual(len(source["content"][0]["text"].encode("utf-8")), 8192)
        self.assertLessEqual(len(source["content"][0]["text"].splitlines()), 200)


if __name__ == "__main__":
    unittest.main()
