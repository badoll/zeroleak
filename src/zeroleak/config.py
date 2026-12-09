"""Configuration loading, scenario composition, and model resolution for ZeroLeak."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import spacy
import yaml

from zeroleak.scenarios import (
    EntitySpec,
    RegexRuleConfig,
    ScenarioPlugin,
    ScenarioRegistry,
    SpacyGuardrails,
    parse_entity_specs,
    parse_rule_items,
    parse_spacy_guardrails,
)

NATIVE_TEXT_MIN_CHARS = 20
DEFAULT_OCR_DPI = 200
DEFAULT_SCORE_THRESHOLD = 0.45
DEFAULT_LOOKBACK_CHARS = 12
DEFAULT_TRAILING_EXCLUSION_KEYWORDS: tuple[str, ...] = ()
PREFERRED_SPACY_MODELS = ("zh_core_web_trf", "zh_core_web_md", "zh_core_web_sm")
BASE_PROPAGATE_ENTITIES = frozenset({"CN_ID_CARD", "CN_PHONE", "CN_BANK_CARD", "EMAIL"})


def _dedup_preserve_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _dedup_rules(rules: Iterable[RegexRuleConfig]) -> list[RegexRuleConfig]:
    seen: set[tuple[str, str, int]] = set()
    out: list[RegexRuleConfig] = []
    for rule in rules:
        key = (rule.entity_type, rule.pattern, rule.capture_group)
        if key not in seen:
            seen.add(key)
            out.append(rule)
    return out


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
    staff_role_patterns: list[str] = field(default_factory=list)
    positive_subject_labels: list[str] = field(default_factory=list)
    known_form_labels: list[str] = field(default_factory=list)
    ignore_terms: set[str] = field(default_factory=set)
    regex_rules: list[RegexRuleConfig] = field(default_factory=list)
    form_context_rules: list[RegexRuleConfig] = field(default_factory=list)
    entity_specs: dict[str, EntitySpec] = field(default_factory=dict)
    spacy_guardrails: SpacyGuardrails = field(default_factory=SpacyGuardrails)
    active_scenarios: list[str] = field(default_factory=lambda: ["base"])
    scenario_plugins: list[ScenarioPlugin] = field(default_factory=list)
    spacy_model: str | None = None

    @property
    def propagatable_entity_types(self) -> set[str]:
        types = set(BASE_PROPAGATE_ENTITIES)
        for etype, spec in self.entity_specs.items():
            if spec.propagate:
                types.add(etype)
        return types

    @property
    def mask_styles(self) -> dict[str, str]:
        return {etype: spec.mask_style for etype, spec in self.entity_specs.items()}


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


def find_default_scenarios_dir(config_path: Path | None = None) -> Path | None:
    """Locate built-in configs/scenarios directory relative to config_path, CWD, or repo root."""
    candidates: list[Path] = []
    if config_path is not None:
        candidates.append(config_path.expanduser().resolve().parent / "scenarios")
    candidates.extend(
        [
            Path.cwd() / "configs" / "scenarios",
            Path(__file__).resolve().parents[2] / "configs" / "scenarios",
        ]
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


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


def load_base_config(
    config_path: str | Path | None = None,
    spacy_model: str | None = None,
) -> ZeroLeakConfig:
    """Load base YAML rules (`rules_zh.yaml`) without merging domain scenario plugins."""
    resolved_path = (
        Path(config_path).expanduser().resolve() if config_path else find_default_config_path()
    )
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
        context_exclusion_keywords=[str(k) for k in ctx.get("keywords", []) if str(k)],
        context_exclusion_trailing_keywords=[
            str(k)
            for k in ctx.get("trailing_keywords", DEFAULT_TRAILING_EXCLUSION_KEYWORDS)
            if str(k)
        ],
        staff_role_patterns=[str(p) for p in ctx.get("staff_role_patterns", []) if str(p)],
        positive_subject_labels=[
            str(s) for s in raw.get("positive_subject_labels", []) if str(s)
        ],
        known_form_labels=[str(s) for s in raw.get("known_form_labels", []) if str(s)],
        ignore_terms={str(t) for t in raw.get("ignore_terms", []) if str(t)},
        regex_rules=parse_rule_items(raw.get("regex_rules"), source_label=str(resolved_path)),
        form_context_rules=parse_rule_items(
            raw.get("form_context_rules"), source_label=str(resolved_path)
        ),
        entity_specs=parse_entity_specs(raw.get("entities")),
        spacy_guardrails=parse_spacy_guardrails(
            raw.get("spacy_guardrails"), source_label=f"{resolved_path}.spacy_guardrails"
        ),
        active_scenarios=["base"],
        scenario_plugins=[],
        spacy_model=spacy_model or os.environ.get("ZEROLEAK_SPACY_MODEL"),
    )


def compose_config(
    base: ZeroLeakConfig,
    plugins: Iterable[ScenarioPlugin],
) -> ZeroLeakConfig:
    """Return a new ZeroLeakConfig composing `base` with ordered `plugins` without mutating `base`."""
    plugin_list = list(plugins)

    excluded_entities = set(base.excluded_entities)
    ctx_entity_types = set(base.context_exclusion_entity_types)
    ctx_keywords = list(base.context_exclusion_keywords)
    ctx_trailing = list(base.context_exclusion_trailing_keywords)
    staff_patterns = list(base.staff_role_patterns)
    pos_labels = list(base.positive_subject_labels)
    known_labels = list(base.known_form_labels)
    ignore_terms = set(base.ignore_terms)
    regex_rules = list(base.regex_rules)
    form_rules = list(base.form_context_rules)
    entity_specs = dict(base.entity_specs)

    person_reject_patterns = list(base.spacy_guardrails.person_reject_patterns)
    person_reject_latin = set(base.spacy_guardrails.person_reject_latin_phrases)
    person_reject_ctx = list(base.spacy_guardrails.person_reject_context_patterns)
    loc_org_suffixes = list(base.spacy_guardrails.loc_org_suffixes)

    for plugin in plugin_list:
        excluded_entities.update(plugin.excluded_entities)
        excluded_entities.difference_update(plugin.included_entities)
        ctx_entity_types.update(plugin.context_exclusion_entity_types)
        ctx_keywords.extend(plugin.context_exclusion_keywords)
        ctx_trailing.extend(plugin.context_exclusion_trailing_keywords)
        staff_patterns.extend(plugin.staff_role_patterns)
        pos_labels.extend(plugin.positive_subject_labels)
        known_labels.extend(plugin.known_form_labels)
        ignore_terms.update(plugin.ignore_terms)
        regex_rules.extend(plugin.regex_rules)
        form_rules.extend(plugin.form_context_rules)
        entity_specs.update(plugin.entities)

        sg = plugin.spacy_guardrails
        person_reject_patterns.extend(sg.person_reject_patterns)
        person_reject_latin.update(sg.person_reject_latin_phrases)
        person_reject_ctx.extend(sg.person_reject_context_patterns)
        loc_org_suffixes.extend(sg.loc_org_suffixes)

    return ZeroLeakConfig(
        config_path=base.config_path,
        default_score=base.default_score,
        native_text_min_chars=base.native_text_min_chars,
        ocr_dpi=base.ocr_dpi,
        lookback_chars=base.lookback_chars,
        excluded_entities=excluded_entities,
        context_exclusion_entity_types=ctx_entity_types,
        context_exclusion_keywords=_dedup_preserve_order(ctx_keywords),
        context_exclusion_trailing_keywords=_dedup_preserve_order(ctx_trailing),
        staff_role_patterns=_dedup_preserve_order(staff_patterns),
        positive_subject_labels=_dedup_preserve_order(pos_labels),
        known_form_labels=_dedup_preserve_order(known_labels),
        ignore_terms=ignore_terms,
        regex_rules=_dedup_rules(regex_rules),
        form_context_rules=_dedup_rules(form_rules),
        entity_specs=entity_specs,
        spacy_guardrails=SpacyGuardrails(
            person_reject_patterns=_dedup_preserve_order(person_reject_patterns),
            person_reject_latin_phrases=person_reject_latin,
            person_reject_context_patterns=_dedup_preserve_order(person_reject_ctx),
            loc_org_suffixes=_dedup_preserve_order(loc_org_suffixes),
        ),
        active_scenarios=["base", *[p.name for p in plugin_list]],
        scenario_plugins=plugin_list,
        spacy_model=base.spacy_model,
    )


def load_config(
    config_path: str | Path | None = None,
    spacy_model: str | None = None,
    scenarios: str | Iterable[str] | None = None,
    scenarios_dirs: Iterable[str | Path] | None = None,
) -> ZeroLeakConfig:
    """Load base YAML rules and compose selected/default scenario plugins."""
    base = load_base_config(config_path=config_path, spacy_model=spacy_model)
    builtin_dir = find_default_scenarios_dir(base.config_path)
    registry = ScenarioRegistry.discover(
        builtin_dir=builtin_dir,
        extra_dirs=scenarios_dirs,
    )
    pinned, is_auto = registry.resolve(scenarios)
    if is_auto and not pinned:
        return base
    return compose_config(base, pinned)
