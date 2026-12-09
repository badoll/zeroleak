"""Scenario plugin SDK, loaders (YAML / Python / entry points), and discovery registry."""

from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

import yaml

if TYPE_CHECKING:
    from presidio_analyzer import EntityRecognizer

    from zeroleak.analyzer import RawHit

RESERVED_SCENARIO_NAMES = frozenset({"base", "none", "all", "auto"})
DEFAULT_ENTRYPOINT_GROUP = "zeroleak.scenarios"
USER_SCENARIOS_SUBPATH = Path(".config") / "zeroleak" / "scenarios"


@dataclass
class RegexRuleConfig:
    entity_type: str
    pattern: str
    capture_group: int = 1
    score: float = 0.9
    stop_suffixes: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class EntitySpec:
    entity_type: str
    description: str = ""
    mask_style: str = "default"
    propagate: bool = False


@dataclass
class SpacyGuardrails:
    person_reject_patterns: list[str] = field(default_factory=list)
    person_reject_latin_phrases: set[str] = field(default_factory=set)
    person_reject_context_patterns: list[str] = field(default_factory=list)
    loc_org_suffixes: list[str] = field(default_factory=list)


def _validate_regex(pattern: str, label: str) -> None:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"Invalid regex in {label}: {pattern!r} ({exc})") from exc


def parse_rule_items(
    raw_items: list[dict[str, Any]] | None,
    *,
    source_label: str = "rules",
) -> list[RegexRuleConfig]:
    """Parse and validate regex/form-context rule items from YAML or dict config."""
    rules: list[RegexRuleConfig] = []
    for idx, item in enumerate(raw_items or []):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid rule entry #{idx} in {source_label}: expected mapping.")
        if "entity_type" not in item or "pattern" not in item:
            raise ValueError(
                f"Rule entry #{idx} in {source_label} must define 'entity_type' and 'pattern'."
            )
        entity_type = str(item["entity_type"]).strip()
        pattern = str(item["pattern"])
        _validate_regex(pattern, f"{source_label} rule {entity_type} #{idx}")
        rules.append(
            RegexRuleConfig(
                entity_type=entity_type,
                pattern=pattern,
                capture_group=int(item.get("capture_group", 1)),
                score=float(item.get("score", 0.9)),
                stop_suffixes=[str(s) for s in item.get("stop_suffixes", [])],
                description=str(item.get("description", "")),
            )
        )
    return rules


def parse_entity_specs(raw_entities: Any) -> dict[str, EntitySpec]:
    """Parse entity specs from a mapping (`ENTITY -> {...}`) or list of dicts."""
    specs: dict[str, EntitySpec] = {}
    if not raw_entities:
        return specs

    if isinstance(raw_entities, dict):
        for etype, cfg in raw_entities.items():
            key = str(etype).strip()
            if not key:
                continue
            cfg_dict = cfg if isinstance(cfg, dict) else {}
            specs[key] = EntitySpec(
                entity_type=key,
                description=str(cfg_dict.get("description", "")),
                mask_style=str(cfg_dict.get("mask_style", "default")),
                propagate=bool(cfg_dict.get("propagate", False)),
            )
        return specs

    if isinstance(raw_entities, list):
        for item in raw_entities:
            if not isinstance(item, dict) or "entity_type" not in item:
                raise ValueError("Each entry in 'entities' list must be a mapping with 'entity_type'.")
            key = str(item["entity_type"]).strip()
            if not key:
                continue
            specs[key] = EntitySpec(
                entity_type=key,
                description=str(item.get("description", "")),
                mask_style=str(item.get("mask_style", "default")),
                propagate=bool(item.get("propagate", False)),
            )
        return specs

    raise ValueError("'entities' must be a mapping or a list of entity mappings.")


def parse_spacy_guardrails(
    raw_guardrails: dict[str, Any] | None,
    *,
    source_label: str = "spacy_guardrails",
) -> SpacyGuardrails:
    """Parse and validate spaCy precision guardrails from YAML/dict."""
    if not raw_guardrails:
        return SpacyGuardrails()
    if not isinstance(raw_guardrails, dict):
        raise ValueError(f"Invalid {source_label}: expected mapping.")

    person_reject_patterns = [str(p) for p in raw_guardrails.get("person_reject_patterns", [])]
    for pat in person_reject_patterns:
        _validate_regex(pat, f"{source_label}.person_reject_patterns")

    person_reject_context_patterns = [
        str(p) for p in raw_guardrails.get("person_reject_context_patterns", [])
    ]
    for pat in person_reject_context_patterns:
        _validate_regex(pat, f"{source_label}.person_reject_context_patterns")

    return SpacyGuardrails(
        person_reject_patterns=person_reject_patterns,
        person_reject_latin_phrases={
            str(p).strip().lower()
            for p in raw_guardrails.get("person_reject_latin_phrases", [])
            if str(p).strip()
        },
        person_reject_context_patterns=person_reject_context_patterns,
        loc_org_suffixes=[
            str(s) for s in raw_guardrails.get("loc_org_suffixes", []) if str(s)
        ],
    )


@dataclass
class ScenarioPlugin:
    """Base class and declarative container for a ZeroLeak domain scenario plugin."""

    name: str
    display_name: str = ""
    description: str = ""
    version: str = "1.0"
    default_enabled: bool = False
    auto_detect_keywords: list[str] = field(default_factory=list)
    auto_detect_min_hits: int = 2

    entities: dict[str, EntitySpec] = field(default_factory=dict)
    excluded_entities: set[str] = field(default_factory=set)
    included_entities: set[str] = field(default_factory=set)
    context_exclusion_entity_types: set[str] = field(default_factory=set)
    context_exclusion_keywords: list[str] = field(default_factory=list)
    context_exclusion_trailing_keywords: list[str] = field(default_factory=list)
    staff_role_patterns: list[str] = field(default_factory=list)
    positive_subject_labels: list[str] = field(default_factory=list)
    known_form_labels: list[str] = field(default_factory=list)
    ignore_terms: set[str] = field(default_factory=set)
    regex_rules: list[RegexRuleConfig] = field(default_factory=list)
    form_context_rules: list[RegexRuleConfig] = field(default_factory=list)
    spacy_guardrails: SpacyGuardrails = field(default_factory=SpacyGuardrails)

    source_type: str = "builtin"
    source_path: str | None = None

    def __post_init__(self) -> None:
        self.name = str(self.name).strip().lower()
        if not self.name:
            raise ValueError("Scenario plugin 'name' cannot be empty.")
        if self.name in RESERVED_SCENARIO_NAMES:
            raise ValueError(
                f"Scenario name '{self.name}' is reserved ({sorted(RESERVED_SCENARIO_NAMES)})."
            )
        if not self.display_name:
            self.display_name = self.name
        for pat in self.staff_role_patterns:
            _validate_regex(pat, f"scenario:{self.name}.staff_role_patterns")

    def all_entity_types(self) -> list[str]:
        """Return sorted union of entity types contributed by this scenario."""
        found: set[str] = set(self.entities.keys())
        found.update(r.entity_type for r in self.regex_rules)
        found.update(r.entity_type for r in self.form_context_rules)
        for rec in self.get_recognizers():
            found.update(getattr(rec, "supported_entities", []) or [])
        return sorted(found)

    def get_recognizers(self) -> list[EntityRecognizer]:
        """Optional hook: return custom Presidio EntityRecognizer instances."""
        return []

    def filter_hit(self, text: str, hit: RawHit) -> bool:
        """Optional hook: return False to drop a candidate hit before overlap resolution."""
        return True

    def check_exclusion(self, text: str, hit: RawHit) -> str | None:
        """Optional hook: return a skip_reason string to disable a hit (enabled=False)."""
        return None

    def mask_value(self, text: str, entity_type: str) -> str | None:
        """Optional hook: return custom masked string, or None to fall back to standard styles."""
        return None

    def matched_keywords(self, text: str) -> list[str]:
        """Return ordered deduplicated `auto_detect_keywords` present in `text`."""
        if not text or not self.auto_detect_keywords:
            return []
        hits: list[str] = []
        seen: set[str] = set()
        for kw in self.auto_detect_keywords:
            if kw and kw not in seen and kw in text:
                seen.add(kw)
                hits.append(kw)
        return hits

    def detect_score(self, text: str) -> int:
        """Count distinct auto_detect_keywords present in `text`."""
        return len(self.matched_keywords(text))

    def matches_text(self, text: str) -> bool:
        """Return True if `text` satisfies this scenario's auto-detection threshold."""
        if not self.auto_detect_keywords:
            return False
        threshold = max(1, int(self.auto_detect_min_hits))
        return self.detect_score(text) >= threshold


def _normalize_scenario_from_dict(
    raw: dict[str, Any],
    *,
    default_name: str,
    source_label: str,
) -> ScenarioPlugin:
    if not isinstance(raw, dict):
        raise ValueError(f"Scenario config in {source_label} must be a YAML mapping.")

    name = str(raw.get("name") or default_name).strip().lower()
    ctx = raw.get("context_exclusions") or {}
    if not isinstance(ctx, dict):
        raise ValueError(f"'context_exclusions' in {source_label} must be a mapping.")

    staff_role_patterns = [str(p) for p in ctx.get("staff_role_patterns", []) if str(p)]
    for pat in staff_role_patterns:
        _validate_regex(pat, f"{source_label}.context_exclusions.staff_role_patterns")

    return ScenarioPlugin(
        name=name,
        display_name=str(raw.get("display_name") or name),
        description=str(raw.get("description", "")),
        version=str(raw.get("version", "1.0")),
        default_enabled=bool(raw.get("default_enabled", False)),
        auto_detect_keywords=[str(k) for k in raw.get("auto_detect_keywords", []) if str(k)],
        auto_detect_min_hits=int(raw.get("auto_detect_min_hits", 2)),
        entities=parse_entity_specs(raw.get("entities")),
        excluded_entities={str(e) for e in raw.get("excluded_entities", [])},
        included_entities={str(e) for e in raw.get("included_entities", [])},
        context_exclusion_entity_types={str(e) for e in ctx.get("entity_types", [])},
        context_exclusion_keywords=[str(k) for k in ctx.get("keywords", []) if str(k)],
        context_exclusion_trailing_keywords=[
            str(k) for k in ctx.get("trailing_keywords", []) if str(k)
        ],
        staff_role_patterns=staff_role_patterns,
        positive_subject_labels=[
            str(s) for s in raw.get("positive_subject_labels", []) if str(s)
        ],
        known_form_labels=[str(s) for s in raw.get("known_form_labels", []) if str(s)],
        ignore_terms={str(t) for t in raw.get("ignore_terms", []) if str(t)},
        regex_rules=parse_rule_items(raw.get("regex_rules"), source_label=source_label),
        form_context_rules=parse_rule_items(
            raw.get("form_context_rules"), source_label=source_label
        ),
        spacy_guardrails=parse_spacy_guardrails(
            raw.get("spacy_guardrails"), source_label=f"{source_label}.spacy_guardrails"
        ),
    )


def load_yaml_scenario(path: Path) -> ScenarioPlugin:
    """Load a single-file YAML scenario plugin."""
    resolved = path.expanduser().resolve()
    with resolved.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    plugin = _normalize_scenario_from_dict(
        raw,
        default_name=resolved.stem.lower(),
        source_label=str(resolved),
    )
    plugin.source_type = "yaml"
    plugin.source_path = str(resolved)
    return plugin


def _coerce_plugin_objects(obj: Any, source_label: str) -> list[ScenarioPlugin]:
    if isinstance(obj, ScenarioPlugin):
        return [obj]
    if isinstance(obj, type) and issubclass(obj, ScenarioPlugin) and obj is not ScenarioPlugin:
        return [obj()]
    if callable(obj):
        return _coerce_plugin_objects(obj(), source_label)
    if isinstance(obj, (list, tuple)):
        items: list[ScenarioPlugin] = []
        for elem in obj:
            items.extend(_coerce_plugin_objects(elem, source_label))
        return items
    raise ValueError(f"Unsupported plugin object from {source_label}: {type(obj).__name__}")


def load_python_scenario(path: Path) -> list[ScenarioPlugin]:
    """Load one or more ScenarioPlugin instances from a single Python file."""
    resolved = path.expanduser().resolve()
    digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:10]
    mod_name = f"zeroleak_scenario_{resolved.stem}_{digest}"

    spec = importlib.util.spec_from_file_location(mod_name, resolved)
    if spec is None or spec.loader is None:
        raise ValueError(f"Unable to create import spec for scenario file: {resolved}")

    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(mod_name, None)
        raise ValueError(f"Failed executing scenario plugin {resolved}: {exc}") from exc

    plugins: list[ScenarioPlugin] = []
    if callable(getattr(module, "get_plugins", None)):
        plugins = _coerce_plugin_objects(module.get_plugins(), str(resolved))
    elif callable(getattr(module, "get_plugin", None)):
        plugins = _coerce_plugin_objects(module.get_plugin(), str(resolved))
    elif hasattr(module, "PLUGINS"):
        plugins = _coerce_plugin_objects(getattr(module, "PLUGINS"), str(resolved))
    elif hasattr(module, "PLUGIN"):
        plugins = _coerce_plugin_objects(getattr(module, "PLUGIN"), str(resolved))
    elif hasattr(module, "SCENARIO"):
        plugins = _coerce_plugin_objects(getattr(module, "SCENARIO"), str(resolved))
    else:
        for attr in vars(module).values():
            if (
                isinstance(attr, type)
                and issubclass(attr, ScenarioPlugin)
                and attr is not ScenarioPlugin
                and attr.__module__ == mod_name
            ):
                plugins.append(attr())

    if not plugins:
        raise ValueError(
            f"Python scenario file {resolved} did not expose a ScenarioPlugin subclass, "
            "PLUGIN/PLUGINS, or get_plugin()/get_plugins()."
        )

    for plugin in plugins:
        plugin.source_type = "python"
        plugin.source_path = str(resolved)
    return plugins


def load_entrypoint_scenarios(
    group: str = DEFAULT_ENTRYPOINT_GROUP,
) -> tuple[list[ScenarioPlugin], list[str]]:
    """Discover third-party scenario plugins registered via Python package entry points."""
    plugins: list[ScenarioPlugin] = []
    errors: list[str] = []

    try:
        eps = importlib.metadata.entry_points(group=group)
    except Exception as exc:
        return [], [f"Failed reading entry_points({group!r}): {exc}"]

    for ep in eps:
        try:
            loaded = ep.load()
            if isinstance(loaded, (str, Path)):
                ep_path = Path(loaded).expanduser().resolve()
                if ep_path.suffix.lower() in {".yaml", ".yml"}:
                    ep_plugins = [load_yaml_scenario(ep_path)]
                elif ep_path.suffix.lower() == ".py":
                    ep_plugins = load_python_scenario(ep_path)
                else:
                    raise ValueError(f"Unsupported entry point file path: {ep_path}")
            else:
                ep_plugins = _coerce_plugin_objects(loaded, f"entrypoint:{ep.name}")

            for plugin in ep_plugins:
                plugin.source_type = "entrypoint"
                plugin.source_path = f"{ep.value}"
                plugins.append(plugin)
        except Exception as exc:
            errors.append(f"Entry point '{ep.name}' ({ep.value}): {exc}")

    return plugins, errors


def default_builtin_scenarios_dir() -> Path | None:
    """Locate configs/scenarios relative to CWD or repository root."""
    candidates = [
        Path.cwd() / "configs" / "scenarios",
        Path(__file__).resolve().parents[2] / "configs" / "scenarios",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


class ScenarioRegistry:
    """Discovers, stores, resolves, and auto-detects ZeroLeak scenario plugins."""

    def __init__(
        self,
        plugins: dict[str, ScenarioPlugin] | None = None,
        errors: list[str] | None = None,
    ) -> None:
        self._plugins: dict[str, ScenarioPlugin] = dict(plugins or {})
        self.errors: list[str] = list(errors or [])

    @classmethod
    def discover(
        cls,
        builtin_dir: Path | None = None,
        extra_dirs: Iterable[str | Path] | None = None,
        *,
        include_user_dirs: bool = True,
        include_entrypoints: bool = True,
        strict: bool = True,
    ) -> ScenarioRegistry:
        """Discover scenario plugins across built-in, entry-point, user, env, and explicit dirs."""
        plugins: dict[str, ScenarioPlugin] = {}
        errors: list[str] = []

        def _load_dir(directory: Path) -> None:
            for item in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
                if not item.is_file():
                    continue
                if item.name.startswith(("_", ".")):
                    continue
                suffix = item.suffix.lower()
                if suffix not in {".yaml", ".yml", ".py"}:
                    continue
                try:
                    loaded = (
                        [load_yaml_scenario(item)]
                        if suffix in {".yaml", ".yml"}
                        else load_python_scenario(item)
                    )
                    for plugin in loaded:
                        plugins[plugin.name] = plugin
                except Exception as exc:
                    msg = f"Failed to load scenario '{item}': {exc}"
                    if strict:
                        raise ValueError(msg) from exc
                    errors.append(msg)

        resolved_builtin = builtin_dir if builtin_dir is not None else default_builtin_scenarios_dir()
        if resolved_builtin is not None and resolved_builtin.is_dir():
            _load_dir(resolved_builtin)

        if include_entrypoints:
            ep_plugins, ep_errors = load_entrypoint_scenarios()
            for ep_err in ep_errors:
                if strict:
                    raise ValueError(ep_err)
                errors.append(ep_err)
            for plugin in ep_plugins:
                plugins[plugin.name] = plugin

        if include_user_dirs:
            user_dir = (Path.home() / USER_SCENARIOS_SUBPATH).expanduser()
            if user_dir.is_dir():
                _load_dir(user_dir)

            env_dirs = os.environ.get("ZEROLEAK_SCENARIOS_DIR", "")
            for raw_dir in env_dirs.split(os.pathsep):
                raw_dir = raw_dir.strip()
                if not raw_dir:
                    continue
                candidate = Path(raw_dir).expanduser().resolve()
                if candidate.is_dir():
                    _load_dir(candidate)

        for raw_extra in extra_dirs or []:
            extra_path = Path(raw_extra).expanduser().resolve()
            if not extra_path.is_dir():
                raise FileNotFoundError(f"Scenarios directory not found: {extra_path}")
            _load_dir(extra_path)

        return cls(plugins=plugins, errors=errors)

    def list_plugins(self) -> list[ScenarioPlugin]:
        """Return all registered scenario plugins sorted by name."""
        return [self._plugins[k] for k in sorted(self._plugins)]

    def get(self, name: str) -> ScenarioPlugin:
        """Retrieve a scenario plugin by name (case-insensitive)."""
        key = name.strip().lower()
        if key not in self._plugins:
            available = ", ".join(sorted(self._plugins)) or "(none)"
            raise ValueError(f"Unknown scenario '{name}'. Available scenarios: {available}")
        return self._plugins[key]

    def resolve_with_mode(
        self,
        spec: str | Iterable[str] | None = None,
    ) -> tuple[list[ScenarioPlugin], bool, str]:
        """Resolve scenario specification into `(pinned_plugins, is_auto, mode)`."""
        if spec is None:
            env_spec = os.environ.get("ZEROLEAK_SCENARIOS")
            if env_spec is not None and env_spec.strip():
                spec = env_spec
            else:
                return ([p for p in self.list_plugins() if p.default_enabled], True, "auto")

        if isinstance(spec, str):
            tokens = [tok.strip().lower() for tok in spec.split(",") if tok.strip()]
        else:
            tokens = [str(tok).strip().lower() for tok in spec if str(tok).strip()]

        if not tokens:
            return ([p for p in self.list_plugins() if p.default_enabled], True, "auto")

        if len(tokens) == 1 and tokens[0] in {"base", "none"}:
            return ([], False, "base")

        if "all" in tokens:
            return (self.list_plugins(), False, "all")

        is_auto = "auto" in tokens
        pinned: list[ScenarioPlugin] = []
        seen: set[str] = set()
        for tok in tokens:
            if tok in {"auto", "base", "none"}:
                continue
            plugin = self.get(tok)
            if plugin.name not in seen:
                seen.add(plugin.name)
                pinned.append(plugin)

        mode = "auto" if is_auto else "explicit"
        return (pinned, is_auto, mode)

    def resolve(
        self,
        spec: str | Iterable[str] | None = None,
    ) -> tuple[list[ScenarioPlugin], bool]:
        """Resolve scenario specification into `(pinned_plugins, is_auto)`."""
        pinned, is_auto, _ = self.resolve_with_mode(spec)
        return (pinned, is_auto)

    def detect_scenarios_with_details(
        self, text: str
    ) -> list[tuple[ScenarioPlugin, list[str]]]:
        """Return matching `(plugin, matched_keywords)` pairs sorted by score descending then name."""
        if not text:
            return []
        matched: list[tuple[int, str, ScenarioPlugin, list[str]]] = []
        for plugin in self._plugins.values():
            if plugin.matches_text(text):
                kws = plugin.matched_keywords(text)
                score = max(len(kws), plugin.detect_score(text))
                matched.append((score, plugin.name, plugin, kws))
        matched.sort(key=lambda item: (-item[0], item[1]))
        return [(item[2], item[3]) for item in matched]

    def detect_scenarios(self, text: str) -> list[ScenarioPlugin]:
        """Return scenario plugins matching `text`, ordered by score descending then name."""
        return [plugin for plugin, _ in self.detect_scenarios_with_details(text)]
