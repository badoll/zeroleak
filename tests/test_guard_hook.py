"""Tests for the Agent PreToolUse privacy guard hook (scripts/guard_pretooluse.py)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HOOK_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_pretooluse.py"


def _run_hook(payload: dict, env_overrides: dict[str, str] | None = None) -> dict:
    env = os.environ.copy()
    env.pop("ZEROLEAK_PRIVATE_DIRS", None)
    env.pop("ZEROLEAK_STRICT_GUARD", None)
    env.pop("ZEROLEAK_ALLOW_DIRS", None)
    if env_overrides:
        env.update(env_overrides)

    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def test_denies_preview_and_raw_files(tmp_path: Path) -> None:
    for name in ("report.preview.pdf", "scan.preview.png", "medical.raw.pdf", "id.raw.jpg"):
        res = _run_hook(
            {
                "toolCall": {
                    "name": "read_file",
                    "args": {"Path": str(tmp_path / name)},
                }
            }
        )
        assert res["decision"] == "deny", name
        assert "reason" in res


def test_private_dirs_denies_unredacted_and_allows_redacted(tmp_path: Path) -> None:
    private_dir = tmp_path / "private_docs"
    private_dir.mkdir()
    env = {"ZEROLEAK_PRIVATE_DIRS": str(private_dir)}

    res_raw = _run_hook(
        {
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(private_dir / "checkup.pdf")},
            }
        },
        env_overrides=env,
    )
    assert res_raw["decision"] == "deny"

    res_redacted = _run_hook(
        {
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(private_dir / "checkup.redacted.pdf")},
            }
        },
        env_overrides=env,
    )
    assert res_redacted["decision"] == "allow"

    res_manifest = _run_hook(
        {
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(private_dir / "checkup.manifest.json")},
            }
        },
        env_overrides=env,
    )
    assert res_manifest["decision"] == "allow"


def test_strict_guard_blocks_arbitrary_unredacted_docs(tmp_path: Path) -> None:
    env = {"ZEROLEAK_STRICT_GUARD": "1"}

    res_pdf = _run_hook(
        {
            "toolCall": {
                "name": "view_file",
                "args": {"AbsolutePath": str(tmp_path / "policy.pdf")},
            }
        },
        env_overrides=env,
    )
    assert res_pdf["decision"] == "deny"

    res_redacted = _run_hook(
        {
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(tmp_path / "policy.redacted.pdf")},
            }
        },
        env_overrides=env,
    )
    assert res_redacted["decision"] == "allow"

    res_code = _run_hook(
        {
            "toolCall": {
                "name": "read_file",
                "args": {"Path": str(tmp_path / "README.md")},
            }
        },
        env_overrides=env,
    )
    assert res_code["decision"] == "allow"


def test_run_command_blocks_preview_inspection_and_allows_zeroleak() -> None:
    res_bad = _run_hook(
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "pdftotext report.preview.pdf -"},
            }
        }
    )
    assert res_bad["decision"] == "deny"

    res_ok = _run_hook(
        {
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": "zeroleak scan report.pdf --open-preview --json"},
            }
        }
    )
    assert res_ok == {}
