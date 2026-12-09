"""Pydantic data models for ZeroLeak manifests, hits, verification, and CLI outputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class EntityHit(BaseModel):
    """A single detected PII occurrence in a document."""

    id: int = Field(..., ge=1, description="1-based sequential hit ID across the document")
    entity_type: str
    masked_text: str
    page: int = Field(..., ge=1, description="1-based page number")
    channel: Literal["native", "ocr"]
    score: float
    enabled: bool = True
    skip_reason: str | None = None
    source: str
    rects: list[list[float]] = Field(default_factory=list)
    coord_space: Literal["pdf_pt", "image_px"]
    dpi: int | None = None
    text_length: int = Field(..., ge=0)
    text_sha256: str


class RedactManifest(BaseModel):
    """Manifest emitted by Stage 1 (scan) and consumed by Stage 2 (apply)."""

    version: str = "1.0"
    input_path: str
    input_sha256: str
    input_type: Literal["pdf", "image"]
    preview_path: str
    page_count: int = Field(..., ge=1)
    ocr_dpi: int = 200
    scenarios: list[str] = Field(default_factory=list)
    scenario_mode: str = "auto"
    auto_detected_scenarios: dict[str, list[str]] = Field(default_factory=dict)
    hits: list[EntityHit] = Field(default_factory=list)


class VerificationResult(BaseModel):
    """Post-redaction verification summary."""

    passed: bool
    leaked_terms: int = 0
    checked_items: int = 0
    details: list[str] = Field(default_factory=list)


class ScanResult(BaseModel):
    """Structured result for Stage 1 scan."""

    status: Literal["ok"] = "ok"
    input_path: str
    input_type: Literal["pdf", "image"]
    preview_path: str
    preview_opened: bool = False
    manifest_path: str
    page_count: int
    total_hits: int
    enabled_hits: int
    skipped_hits: int
    scenarios: list[str] = Field(default_factory=list)
    scenario_mode: str = "auto"
    auto_detected_scenarios: dict[str, list[str]] = Field(default_factory=dict)
    counts_by_type: dict[str, int] = Field(default_factory=dict)
    hits: list[EntityHit] = Field(default_factory=list)


class ApplyResult(BaseModel):
    """Structured result for Stage 2 apply or one-step redact."""

    status: Literal["ok", "failed"] = "ok"
    input_path: str
    output_path: str
    manifest_path: str | None = None
    applied_hits: int
    skipped_hits: int
    scenarios: list[str] = Field(default_factory=list)
    scenario_mode: str = "auto"
    auto_detected_scenarios: dict[str, list[str]] = Field(default_factory=dict)
    counts_by_type: dict[str, int] = Field(default_factory=dict)
    verification: VerificationResult


class DoctorReport(BaseModel):
    """Structured environment readiness report."""

    status: Literal["ok", "degraded", "error"]
    python_version: str
    config_path: str | None = None
    spacy_model: str | None = None
    spacy_available_models: list[str] = Field(default_factory=list)
    presidio_version: str | None = None
    pymupdf_version: str | None = None
    ocr_ready: bool = False
    ocr_backend: str | None = None
    redaction_selftest_passed: bool = False
    scenarios: list[str] = Field(default_factory=list)
    checks: dict[str, Any] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)


class ScenarioInfo(BaseModel):
    """Metadata summary for a discovered scenario plugin."""

    name: str
    display_name: str
    description: str = ""
    version: str = "1.0"
    default_enabled: bool = False
    source_type: str = "builtin"
    source_path: str | None = None
    entities: list[str] = Field(default_factory=list)
    auto_detect_keywords: list[str] = Field(default_factory=list)
    regex_rule_count: int = 0
    form_context_rule_count: int = 0
    context_exclusion_count: int = 0
