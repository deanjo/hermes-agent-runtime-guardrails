from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "manage_plugin.py"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PluginManagementTests(unittest.TestCase):
    def run_action(self, action: str, home: Path, *, source: Path = ROOT, expected_code: int = 0) -> dict:
        completed = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                action,
                "--source",
                str(source),
                "--hermes-home",
                str(home),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, expected_code, completed.stderr or completed.stdout)
        return json.loads(completed.stdout)

    def test_fixed_manifest_hashes_every_installed_file(self) -> None:
        manifest = json.loads((ROOT / "release" / "plugin-files.json").read_text(encoding="utf-8"))
        for relative, expected in manifest["files"].items():
            with self.subTest(relative=relative):
                self.assertEqual(sha256(ROOT / relative), expected)

    def test_install_verify_and_install_again_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            first = self.run_action("install", home)
            second = self.run_action("install", home)
            verified = self.run_action("verify", home)
            self.assertEqual(first["changed_count"], 1)
            self.assertEqual(second["changed_count"], 0)
            self.assertEqual(verified["changed_count"], 0)

    def test_unexpected_runtime_file_is_replaced_not_silently_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            target = home / "plugins" / "runtime-guardrails"
            self.run_action("install", home)
            (target / "obsolete_runtime.py").write_text("raise RuntimeError()\n", encoding="utf-8")
            repaired = self.run_action("install", home)
            self.assertEqual(repaired["changed_count"], 1)
            self.assertFalse((target / "obsolete_runtime.py").exists())

    def test_install_over_existing_tree_then_rollback_restores_it_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            target = home / "plugins" / "runtime-guardrails"
            target.mkdir(parents=True)
            (target / "old.txt").write_text("old-version\n", encoding="utf-8")
            self.run_action("install", home)
            first = self.run_action("rollback", home)
            second = self.run_action("rollback", home)
            self.assertEqual(first["changed_count"], 1)
            self.assertEqual(second["changed_count"], 0)
            self.assertEqual((target / "old.txt").read_text(encoding="utf-8"), "old-version\n")
            self.assertFalse((target / "plugin.yaml").exists())

    def test_fresh_install_rollback_restores_absence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            target = home / "plugins" / "runtime-guardrails"
            self.run_action("install", home)
            first = self.run_action("rollback", home)
            second = self.run_action("rollback", home)
            self.assertEqual(first["changed_count"], 1)
            self.assertEqual(second["changed_count"], 0)
            self.assertFalse(target.exists())

    def test_uninstall_twice_then_rollback_restores_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            target = home / "plugins" / "runtime-guardrails"
            self.run_action("install", home)
            first = self.run_action("uninstall", home)
            second = self.run_action("uninstall", home)
            restored = self.run_action("rollback", home)
            self.assertEqual(first["changed_count"], 1)
            self.assertEqual(second["changed_count"], 0)
            self.assertEqual(restored["changed_count"], 1)
            self.assertTrue((target / "plugin.yaml").is_file())

    def test_changed_source_file_is_rejected_before_install(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            source = temporary_path / "source"
            manifest = json.loads((ROOT / "release" / "plugin-files.json").read_text(encoding="utf-8"))
            for relative in manifest["files"]:
                destination = source / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / relative, destination)
            (source / "release").mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "release" / "plugin-files.json", source / "release" / "plugin-files.json")
            (source / "plugin.yaml").write_text("{}\n", encoding="utf-8")
            payload = self.run_action(
                "install",
                temporary_path / "home",
                source=source,
                expected_code=1,
            )
            self.assertEqual(payload["status"], "error")
            self.assertIn("source verification failed", payload["error"])


if __name__ == "__main__":
    unittest.main()
