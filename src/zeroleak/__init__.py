"""ZeroLeak: offline true PII redaction for Chinese PDFs and images."""

from zeroleak.scenarios import (
    EntitySpec,
    RegexRuleConfig,
    ScenarioPlugin,
    ScenarioRegistry,
    SpacyGuardrails,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "EntitySpec",
    "RegexRuleConfig",
    "ScenarioPlugin",
    "ScenarioRegistry",
    "SpacyGuardrails",
]
