#!/usr/bin/env python3
"""Agent PreToolUse privacy guard for ZeroLeak.

Blocks agent tools from reading unredacted sensitive documents (or *.preview.* files
that still contain full plaintext PII beneath highlight overlays) before redaction.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

_DOC_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
_PREVIEW_RE = re.compile(r"\.preview\.(pdf|png|jpe?g|webp|bmp|tiff?)$", re.IGNORECASE)
_RAW_RE = re.compile(r"\.raw\.(pdf|png|jpe?g|webp|bmp|tiff?)$", re.IGNORECASE)
_INSPECT_CMD_RE = re.compile(
    r"\b(pdftotext|strings|cat|head|tail|less|more|base64|xxd|hexdump|python3?|pymupdf|fitz|pdfplumber|pypdf|tesseract)\b"
)
_ZEROLEAK_CMD_RE = re.compile(r"(^|[\s/])(zeroleak|run\.sh)(\s|$)")


def _parse_dir_list(env_var: str) -> list[Path]:
    raw = os.environ.get(env_var, "").strip()
    if not raw:
        return []
    dirs: list[Path] = []
    for item in raw.split(os.pathsep):
        cleaned = item.strip()
        if cleaned:
            dirs.append(Path(cleaned).expanduser().resolve(strict=False))
    return dirs


def _is_under_any(path: Path, dirs: list[Path]) -> bool:
    for d in dirs:
        try:
            if path.is_relative_to(d):
                return True
        except ValueError:
            continue
    return False


def _is_redacted_filename(path: Path) -> bool:
    return ".redacted." in path.name.lower()


def _check_read_path(raw_path: str) -> dict[str, str]:
    target = Path(raw_path).expanduser().resolve(strict=False)
    name = target.name
    suffix = target.suffix.lower()

    if _PREVIEW_RE.search(name):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked reading preview file '{name}': ZeroLeak preview files still contain "
                "full unredacted PII beneath translucent highlights. Let the user inspect the "
                "preview locally and read only *.manifest.json or *.redacted.*."
            ),
        }

    if _RAW_RE.search(name):
        return {
            "decision": "deny",
            "reason": (
                f"Blocked reading raw document '{name}': redact it with ZeroLeak first and "
                "read only the verified *.redacted.* output."
            ),
        }

    if suffix in _DOC_EXTENSIONS and not _is_redacted_filename(target):
        private_dirs = _parse_dir_list("ZEROLEAK_PRIVATE_DIRS")
        if _is_under_any(target, private_dirs):
            return {
                "decision": "deny",
                "reason": (
                    f"Blocked reading unredacted document inside ZEROLEAK_PRIVATE_DIRS ('{target}'): "
                    "run ZeroLeak scan/apply first and read only *.manifest.json or *.redacted.*."
                ),
            }

        if os.environ.get("ZEROLEAK_STRICT_GUARD", "").strip() in {"1", "true", "TRUE", "yes"}:
            allow_dirs = _parse_dir_list("ZEROLEAK_ALLOW_DIRS")
            if not _is_under_any(target, allow_dirs):
                return {
                    "decision": "deny",
                    "reason": (
                        f"ZEROLEAK_STRICT_GUARD blocked reading unredacted document '{name}': "
                        "only *.redacted.* files or paths under ZEROLEAK_ALLOW_DIRS may be read."
                    ),
                }

    return {"decision": "allow"}


def _check_run_command(cmd: str) -> dict[str, str]:
    if not cmd:
        return {}

    has_inspect = bool(_INSPECT_CMD_RE.search(cmd))
    is_zeroleak = bool(_ZEROLEAK_CMD_RE.search(cmd)) and not has_inspect
    if is_zeroleak:
        return {}

    if has_inspect:
        if re.search(r"\.(preview|raw)\.(pdf|png|jpe?g|webp|bmp|tiff?)\b", cmd, re.IGNORECASE):
            return {
                "decision": "deny",
                "reason": (
                    "Blocked shell command attempting to inspect a ZeroLeak preview/raw document. "
                    "Use zeroleak --json or inspect *.manifest.json / *.redacted.* only."
                ),
            }
        private_dirs = _parse_dir_list("ZEROLEAK_PRIVATE_DIRS")
        for pdir in private_dirs:
            pdir_str = str(pdir)
            if pdir_str in cmd or pdir.name and f"/{pdir.name}/" in cmd:
                if ".redacted." not in cmd.lower():
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Blocked shell inspection referencing protected directory '{pdir_str}'. "
                            "Run zeroleak instead of extracting raw contents directly."
                        ),
                    }

    return {}


def evaluate_hook(payload: dict) -> dict[str, str]:
    tool_call = payload.get("toolCall") or {}
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        return {}

    if tool_name in {"read_file", "view_file"}:
        raw_path = (
            args.get("Path")
            or args.get("AbsolutePath")
            or args.get("TargetFile")
            or args.get("path")
            or args.get("file_path")
        )
        if isinstance(raw_path, str) and raw_path.strip():
            return _check_read_path(raw_path.strip())
        return {"decision": "allow"}

    if tool_name == "run_command":
        cmd = args.get("CommandLine") or args.get("command") or ""
        if isinstance(cmd, str):
            return _check_run_command(cmd)
        return {}

    return {}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        # Fail open on malformed stdin so unrelated tool calls are never broken
        sys.stdout.write("{}\n")
        return 0

    result = evaluate_hook(payload if isinstance(payload, dict) else {})
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
