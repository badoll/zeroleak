"""Configuration loading and model resolution for ZeroLeak."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import spacy
import yaml

NATIVE_TEXT_MIN_CHARS = 20
DEFAULT_OCR_DPI = 200
DEFAULT_SCORE_THRESHOLD = 0.45
DEFAULT_LOOKBACK_CHARS = 12
DEFAULT_TRAILING_EXCLUSION_KEYWORDS = ("医师", "医生", "大夫", "护士", "技师", "检验师", "主任")
PREFERRED_SPACY_MODELS = ("zh_core_web_trf", "zh_core_web_md", "zh_core_web_sm")


@dataclass
class RegexRuleConfig:
    entity_type: str
    pattern: str
    capture_group: int = 1
    score: float = 0.9
    stop_suffixes: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class ZeroLeakConfig:
    config_path: Path
    default_score: float = DEFAULT_SCORE_THRESHOLD
    native_text_min_chars: int = NATIVE_TEXT_MIN_CHARS
    ocr_dpi: int = DEFAULT_OCR_DPI
    lookback_chars: int = DEFAULT_LOOKBACK_CHARS
    excluded_entities: set[str] = field(default_factory=lambda: {"ORG"})
    context_exclusion_entity_types: set[str] = field(default_factory=lambda: {"PERSON"})
    context_exclusion_keywords: list[str] = field(default_factory=list)
    context_exclusion_trailing_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_TRAILING_EXCLUSION_KEYWORDS)
    )
    ignore_terms: set[str] = field(default_factory=set)
    regex_rules: list[RegexRuleConfig] = field(default_factory=list)
    form_context_rules: list[RegexRuleConfig] = field(default_factory=list)
    spacy_model: str | None = None


def find_default_config_path() -> Path:
    """Locate configs/rules_zh.yaml from env override, CWD, or package root."""
    env_path = os.environ.get("ZEROLEAK_CONFIG")
    if env_path:
        candidate = Path(env_path).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"ZEROLEAK_CONFIG not found: {candidate}")

    candidates = [
        Path.cwd() / "configs" / "rules_zh.yaml",
        Path(__file__).resolve().parents[2] / "configs" / "rules_zh.yaml",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Could not locate configs/rules_zh.yaml. Pass --config or set ZEROLEAK_CONFIG."
    )


def get_installed_spacy_models() -> list[str]:
    """Return installed preferred Chinese spaCy models in priority order."""
    return [name for name in PREFERRED_SPACY_MODELS if spacy.util.is_package(name)]


def resolve_spacy_model(preferred_model: str | None = None) -> str:
    """Resolve spaCy Chinese model: explicit arg > env > zh_core_web_trf > zh_core_web_md."""
    explicit = preferred_model or os.environ.get("ZEROLEAK_SPACY_MODEL")
    if explicit:
        if not spacy.util.is_package(explicit):
            raise RuntimeError(
                f"Requested spaCy model '{explicit}' is not installed. "
                f"Run: uv run python -m spacy download {explicit}"
            )
        return explicit

    for candidate in PREFERRED_SPACY_MODELS:
        if spacy.util.is_package(candidate):
            return candidate

    raise RuntimeError(
        "No Chinese spaCy model found (checked zh_core_web_trf, zh_core_web_md, zh_core_web_sm). "
        "Run ./scripts/install.sh or ./scripts/install.sh --lite."
    )


def _parse_rule_items(raw_items: list[dict[str, Any]] | None) -> list[RegexRuleConfig]:
    rules: list[RegexRuleConfig] = []
    for item in raw_items or []:
        rules.append(
            RegexRuleConfig(
                entity_type=str(item["entity_type"]),
                pattern=str(item["pattern"]),
                capture_group=int(item.get("capture_group", 1)),
                score=float(item.get("score", 0.9)),
                stop_suffixes=[str(s) for s in item.get("stop_suffixes", [])],
                description=str(item.get("description", "")),
            )
        )
    return rules


def load_config(
    config_path: str | Path | None = None,
    spacy_model: str | None = None,
) -> ZeroLeakConfig:
    """Load YAML rules and resolve runtime thresholds."""
    resolved_path = Path(config_path).expanduser().resolve() if config_path else find_default_config_path()
    with resolved_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    thresholds = raw.get("thresholds", {})
    ctx = raw.get("context_exclusions", {})

    return ZeroLeakConfig(
        config_path=resolved_path,
        default_score=float(thresholds.get("default_score", DEFAULT_SCORE_THRESHOLD)),
        native_text_min_chars=int(
            thresholds.get("native_text_min_chars", NATIVE_TEXT_MIN_CHARS)
        ),
        ocr_dpi=int(thresholds.get("ocr_dpi", DEFAULT_OCR_DPI)),
        lookback_chars=int(
            ctx.get("lookback_chars", thresholds.get("lookback_chars", DEFAULT_LOOKBACK_CHARS))
        ),
        excluded_entities={str(e) for e in raw.get("excluded_entities", ["ORG"])},
        context_exclusion_entity_types={
            str(e) for e in ctx.get("entity_types", ["PERSON"])
        },
        context_exclusion_keywords=[str(k) for k in ctx.get("keywords", [])],
        context_exclusion_trailing_keywords=[
            str(k)
            for k in ctx.get("trailing_keywords", DEFAULT_TRAILING_EXCLUSION_KEYWORDS)
        ],
        ignore_terms={str(t) for t in raw.get("ignore_terms", [])},
        regex_rules=_parse_rule_items(raw.get("regex_rules")),
        form_context_rules=_parse_rule_items(raw.get("form_context_rules")),
        spacy_model=spacy_model or os.environ.get("ZEROLEAK_SPACY_MODEL"),
    )
