#!/usr/bin/env bash
set -euo pipefail

# Local Zero-LLM-Touch redaction script for terminal or macOS Finder/Automator Quick Action.
# Usage:
#   ./scripts/macos_quick_redact.sh [--direct] <file1> [file2 ...]

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd -P)"

if [ -x "$REPO_ROOT/.venv/bin/zeroleak" ]; then
  ZEROLEAK_BIN="$REPO_ROOT/.venv/bin/zeroleak"
  PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
elif command -v zeroleak >/dev/null 2>&1; then
  ZEROLEAK_BIN="$(command -v zeroleak)"
  PYTHON_BIN="$(command -v python3)"
else
  echo "Error: zeroleak executable not found. Run ./scripts/install.sh in $REPO_ROOT." >&2
  exit 1
fi

DIRECT_MODE=false
FILES=()
for arg in "$@"; do
  case "$arg" in
    --direct) DIRECT_MODE=true ;;
    -h|--help)
      echo "Usage: $0 [--direct] <file1> [file2 ...]"
      exit 0
      ;;
    *) FILES+=("$arg") ;;
  esac
done

if [ ${#FILES[@]} -eq 0 ]; then
  echo "Usage: $0 [--direct] <file1> [file2 ...]" >&2
  exit 1
fi

confirm_apply() {
  local summary="$1"
  local manifest_path="$2"
  if [ -t 0 ]; then
    echo "$summary"
    echo "Manifest: $manifest_path"
    read -r -p "Proceed with physical true redaction? [y/N] " reply
    [[ "$reply" =~ ^[Yy]$ ]]
  elif command -v osascript >/dev/null 2>&1; then
    osascript - "$summary" "$manifest_path" <<'APPLESCRIPT' >/dev/null 2>&1
on run argv
  set msg to (item 1 of argv) & return & return & "清单: " & (item 2 of argv) & return & "请先检查已打开的高亮预览文件，确认无误后点击“执行真脱敏”。"
  display dialog msg with title "ZeroLeak 本地真脱敏确认" buttons {"取消", "执行真脱敏"} default button "执行真脱敏"
end run
APPLESCRIPT
  else
    echo "Non-interactive environment without osascript; rerun with --direct or in a terminal." >&2
    return 1
  fi
}

reveal_output() {
  local out_path="$1"
  if [ "$(uname -s)" = "Darwin" ] && command -v open >/dev/null 2>&1; then
    open -R "$out_path" >/dev/null 2>&1 || true
  fi
}

for target in "${FILES[@]}"; do
  if [ ! -f "$target" ]; then
    echo "Skipping missing file: $target" >&2
    continue
  fi

  if [ "$DIRECT_MODE" = true ]; then
    APPLY_JSON="$("$ZEROLEAK_BIN" redact "$target" --json 2>/dev/null)"
    OUT_PATH="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d["output_path"])' <<<"$APPLY_JSON")"
    VERIFIED="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); v=d["verification"]; print(f"passed={v[\"passed\"]} leaked={v[\"leaked_terms\"]}")' <<<"$APPLY_JSON")"
    echo "Redacted: $OUT_PATH ($VERIFIED)"
    reveal_output "$OUT_PATH"
    continue
  fi

  SCAN_JSON="$("$ZEROLEAK_BIN" scan "$target" --open-preview --json 2>/dev/null)"
  MANIFEST_PATH="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d["manifest_path"])' <<<"$SCAN_JSON")"
  SUMMARY="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); print(f"文件: {d[\"input_path\"]}\n识别命中: {d[\"enabled_hits\"]} 项启用 / {d[\"skipped_hits\"]} 项跳过\n预览: {d[\"preview_path\"]}")' <<<"$SCAN_JSON")"

  if confirm_apply "$SUMMARY" "$MANIFEST_PATH"; then
    APPLY_JSON="$("$ZEROLEAK_BIN" apply "$target" -m "$MANIFEST_PATH" --json 2>/dev/null)"
    OUT_PATH="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d["output_path"])' <<<"$APPLY_JSON")"
    VERIFIED="$("$PYTHON_BIN" -c 'import json,sys; d=json.loads(sys.stdin.read()); v=d["verification"]; print(f"passed={v[\"passed\"]} leaked={v[\"leaked_terms\"]}")' <<<"$APPLY_JSON")"
    echo "Redacted: $OUT_PATH ($VERIFIED)"
    reveal_output "$OUT_PATH"
  else
    echo "Cancelled apply for: $target (preview & manifest kept for review)."
  fi
done
