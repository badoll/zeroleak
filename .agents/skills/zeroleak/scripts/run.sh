#!/usr/bin/env bash
set -euo pipefail

# Resolve physical directory so global symlinks in ~/.agents/skills/ resolve back to repo root
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../../.." && pwd -P)"

if [ -x "$REPO_ROOT/.venv/bin/zeroleak" ]; then
  exec "$REPO_ROOT/.venv/bin/zeroleak" "$@"
fi

if command -v zeroleak >/dev/null 2>&1; then
  exec zeroleak "$@"
fi

echo "Error: zeroleak executable not found. Run ./scripts/install.sh in $REPO_ROOT." >&2
exit 1
