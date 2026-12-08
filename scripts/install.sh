#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SPACY_MODEL="zh_core_web_trf"
INSTALL_GLOBAL_SKILL=true

for arg in "$@"; do
  case "$arg" in
    --lite) SPACY_MODEL="zh_core_web_md" ;;
    --no-global-skill) INSTALL_GLOBAL_SKILL=false ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: $0 [--lite] [--no-global-skill]" >&2
      exit 1
      ;;
  esac
done

echo "[1/5] Checking and installing uv..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "[2/5] Syncing Python 3.11 virtual environment and dependencies..."
cd "$REPO_ROOT"
uv sync --inexact --python 3.11

echo "[3/5] Downloading spaCy Chinese model (${SPACY_MODEL}) and warming up PaddleOCR weights..."
if ! uv run --no-sync python -c "import pip" >/dev/null 2>&1; then
  uv pip install pip
fi
if ! uv run --no-sync python -c "import spacy; spacy.load('${SPACY_MODEL}')" >/dev/null 2>&1; then
  uv run --no-sync python -m spacy download "$SPACY_MODEL"
else
  echo "spaCy model ${SPACY_MODEL} is already installed."
fi
PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True uv run --no-sync python -c "from zeroleak.ocr_engine import OcrEngine; OcrEngine().warmup()"

echo "[4/5] Registering global CLI command (zeroleak)..."
mkdir -p "$HOME/.local/bin"
ln -sf "$REPO_ROOT/.venv/bin/zeroleak" "$HOME/.local/bin/zeroleak"

if [ "$INSTALL_GLOBAL_SKILL" = true ]; then
  SKILLS_DIR="${SKILLS_DIR:-$HOME/.agents/skills}"
  echo "[5/5] Registering global Agent Skill (zeroleak -> ${SKILLS_DIR})..."
  mkdir -p "$SKILLS_DIR"
  ln -sfn "$REPO_ROOT/.agents/skills/zeroleak" \
    "$SKILLS_DIR/zeroleak"
else
  echo "[5/5] Skipping global Skill symlink (--no-global-skill)."
fi

echo "Running environment doctor..."
uv run --no-sync zeroleak doctor
echo "Installation complete! You can run 'zeroleak' globally or invoke the zeroleak Agent Skill (/zeroleak)."
