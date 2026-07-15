#!/usr/bin/env python3
"""Reproducible offline install, verify, uninstall, and rollback helper."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any


ABSENT = "__absent__"
MANIFEST_RELATIVE_PATH = Path("release/plugin-files.json")


class PluginManagementError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_manifest(source: Path) -> dict[str, Any]:
    path = source / MANIFEST_RELATIVE_PATH
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginManagementError(f"cannot read manifest {path}: {exc}") from exc
    if payload.get("schema") != "hermes.runtime_guardrails.plugin-files/v1":
        raise PluginManagementError("unsupported plugin-files manifest schema")
    files = payload.get("files")
    if not isinstance(files, dict) or not files:
        raise PluginManagementError("plugin-files manifest has no files")
    return payload


def _verify_source(source: Path, manifest: dict[str, Any]) -> None:
    mismatches: list[str] = []
    for relative, expected in manifest["files"].items():
        path = source / relative
        if not path.is_file():
            mismatches.append(f"missing:{relative}")
            continue
        actual = _sha256(path)
        if actual != expected:
            mismatches.append(f"sha256:{relative}:{actual}")
    if mismatches:
        raise PluginManagementError("source verification failed: " + ", ".join(mismatches))


def _target_matches(target: Path, manifest: dict[str, Any]) -> bool:
    if not target.is_dir():
        return False
    expected_files = set(manifest["files"])
    if not all(
        (target / relative).is_file() and _sha256(target / relative) == expected
        for relative, expected in manifest["files"].items()
    ):
        return False
    for path in (path for path in target.rglob("*") if path.is_file()):
        relative = path.relative_to(target).as_posix()
        if relative in expected_files:
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        return False
    return True


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(path for path in root.rglob("*") if path.is_file()):
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _snapshot(target: Path, trees_dir: Path) -> str:
    digest = _tree_digest(target)
    backup = trees_dir / digest
    trees_dir.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        stage = Path(tempfile.mkdtemp(prefix=f".{digest}.stage-", dir=trees_dir))
        shutil.rmtree(stage)
        try:
            shutil.copytree(target, stage)
            stage.rename(backup)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return digest


def _atomic_replace_tree(source_tree: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.parent / f".{target.name}.stage-{uuid.uuid4().hex}"
    stale = target.parent / f".{target.name}.stale-{uuid.uuid4().hex}"
    shutil.copytree(source_tree, stage)
    moved_old = False
    try:
        if target.exists():
            target.rename(stale)
            moved_old = True
        stage.rename(target)
        if moved_old:
            shutil.rmtree(stale)
    except Exception:
        if target.exists() and moved_old:
            shutil.rmtree(target)
        if moved_old and stale.exists():
            stale.rename(target)
        raise
    finally:
        if stage.exists():
            shutil.rmtree(stage)
        if stale.exists():
            shutil.rmtree(stale)


def _install_tree(source: Path, target: Path, manifest: dict[str, Any]) -> None:
    stage_source = Path(tempfile.mkdtemp(prefix="runtime-guardrails-source-"))
    try:
        for relative in manifest["files"]:
            source_path = source / relative
            destination = stage_source / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination)
        _atomic_replace_tree(stage_source, target)
    finally:
        shutil.rmtree(stage_source, ignore_errors=True)


def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _read_state(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginManagementError(f"cannot read rollback state {path}: {exc}") from exc
    return payload if isinstance(payload, dict) else None


def _desired_digest(manifest: dict[str, Any]) -> str:
    digest = hashlib.sha256()
    for relative, file_hash in sorted(manifest["files"].items()):
        digest.update(f"{relative}:{file_hash}\n".encode("utf-8"))
    return digest.hexdigest()


def _result(action: str, status: str, changed_count: int, target: Path, **extra: Any) -> dict[str, Any]:
    payload = {
        "action": action,
        "status": status,
        "changed_count": changed_count,
        "target": str(target),
    }
    payload.update(extra)
    return payload


def install(source: Path, hermes_home: Path) -> dict[str, Any]:
    manifest = _load_manifest(source)
    _verify_source(source, manifest)
    plugin = str(manifest["plugin"])
    target = hermes_home / "plugins" / plugin
    backup_root = hermes_home / "plugin-backups" / plugin
    state_path = backup_root / "state.json"
    if _target_matches(target, manifest):
        return _result("install", "already_installed", 0, target, digest=_desired_digest(manifest))

    rollback_to = _snapshot(target, backup_root / "trees") if target.exists() else ABSENT
    _install_tree(source, target, manifest)
    if not _target_matches(target, manifest):
        raise PluginManagementError("post-install verification failed")
    state = {
        "schema": "hermes.runtime_guardrails.rollback/v1",
        "action": "install",
        "rollback_to": rollback_to,
        "installed_digest": _desired_digest(manifest),
        "rolled_back": False,
    }
    _write_state(state_path, state)
    return _result("install", "installed", 1, target, digest=state["installed_digest"])


def verify(source: Path, hermes_home: Path) -> dict[str, Any]:
    manifest = _load_manifest(source)
    _verify_source(source, manifest)
    target = hermes_home / "plugins" / str(manifest["plugin"])
    if not _target_matches(target, manifest):
        raise PluginManagementError(f"installed plugin does not match fixed manifest: {target}")
    return _result("verify", "verified", 0, target, digest=_desired_digest(manifest))


def uninstall(source: Path, hermes_home: Path) -> dict[str, Any]:
    manifest = _load_manifest(source)
    plugin = str(manifest["plugin"])
    target = hermes_home / "plugins" / plugin
    backup_root = hermes_home / "plugin-backups" / plugin
    state_path = backup_root / "state.json"
    if not target.exists():
        return _result("uninstall", "already_absent", 0, target)
    rollback_to = _snapshot(target, backup_root / "trees")
    shutil.rmtree(target)
    _write_state(
        state_path,
        {
            "schema": "hermes.runtime_guardrails.rollback/v1",
            "action": "uninstall",
            "rollback_to": rollback_to,
            "rolled_back": False,
        },
    )
    return _result("uninstall", "uninstalled", 1, target, rollback_to=rollback_to)


def rollback(source: Path, hermes_home: Path) -> dict[str, Any]:
    manifest = _load_manifest(source)
    plugin = str(manifest["plugin"])
    target = hermes_home / "plugins" / plugin
    backup_root = hermes_home / "plugin-backups" / plugin
    state_path = backup_root / "state.json"
    state = _read_state(state_path)
    if not state or state.get("rolled_back") is True:
        return _result("rollback", "nothing_to_do", 0, target)

    rollback_to = state.get("rollback_to")
    changed = 0
    if rollback_to == ABSENT:
        if target.exists():
            shutil.rmtree(target)
            changed = 1
    elif isinstance(rollback_to, str) and rollback_to:
        backup = backup_root / "trees" / rollback_to
        if not backup.is_dir():
            raise PluginManagementError(f"rollback backup is missing: {backup}")
        if not target.is_dir() or _tree_digest(target) != rollback_to:
            _atomic_replace_tree(backup, target)
            changed = 1
    else:
        raise PluginManagementError("rollback state has invalid rollback_to")

    state["rolled_back"] = True
    _write_state(state_path, state)
    return _result("rollback", "rolled_back", changed, target, restored=rollback_to)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "verify", "uninstall", "rollback"))
    parser.add_argument(
        "--source",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="checked-out plugin repository",
    )
    parser.add_argument(
        "--hermes-home",
        type=Path,
        default=Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser(),
        help="Hermes home directory",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        operation = {
            "install": install,
            "verify": verify,
            "uninstall": uninstall,
            "rollback": rollback,
        }[args.action]
        payload = operation(args.source.resolve(), args.hermes_home.expanduser().resolve())
    except (OSError, PluginManagementError) as exc:
        print(json.dumps({"action": args.action, "status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
