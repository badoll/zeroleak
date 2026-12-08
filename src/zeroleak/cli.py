"""Typer CLI for ZeroLeak (`scan`, `apply`, `redact`, `doctor`)."""

from __future__ import annotations

import contextlib
import importlib.metadata
import io
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional, TypeVar

import pymupdf as fitz
import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from zeroleak import __version__
from zeroleak.config import (
    find_default_config_path,
    get_installed_spacy_models,
    load_config,
    resolve_spacy_model,
)
from zeroleak.models import ApplyResult, DoctorReport, ScanResult
from zeroleak.ocr_engine import OcrEngine
from zeroleak.pdf_engine import run_redaction_selftest
from zeroleak.pipeline import ZeroLeakPipeline

app = typer.Typer(
    name="zeroleak",
    help="Offline physical true PII redaction CLI for Chinese PDFs and images.",
    no_args_is_help=True,
)

T = TypeVar("T")


def _parse_entities(entities: Optional[str]) -> list[str] | None:
    if not entities:
        return None
    parsed = [item.strip().upper() for item in entities.split(",") if item.strip()]
    return parsed or None


def _run_quietly_if_json(json_output: bool, fn: Callable[[], T]) -> T:
    if not json_output:
        return fn()
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        return fn()


def _emit_json(model_or_dict: object) -> None:
    if hasattr(model_or_dict, "model_dump"):
        payload = model_or_dict.model_dump()  # type: ignore[attr-defined]
    else:
        payload = model_or_dict
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _open_file_locally(path: Path) -> bool:
    """Open a preview artifact in the local OS viewer without blocking or emitting stdout."""
    try:
        if sys.platform == "darwin":
            subprocess.Popen(
                ["open", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
            return True
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


@app.command()
def scan(
    input_path: Path = typer.Argument(..., help="Input PDF or image file to scan."),
    output_dir: Optional[Path] = typer.Option(
        None, "-o", "--output-dir", help="Directory for preview file and manifest JSON."
    ),
    entities: Optional[str] = typer.Option(
        None, "--entities", help="Comma-separated entity types to detect (default: all configured)."
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom YAML rules file."
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="spaCy Chinese model name (e.g. zh_core_web_trf, zh_core_web_md)."
    ),
    open_preview: bool = typer.Option(
        False,
        "--open-preview/--no-open-preview",
        help="Open the generated preview file in the local OS viewer for human inspection.",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """Stage 1: Scan document, emit yellow-highlighted preview and masked manifest JSON."""
    entity_list = _parse_entities(entities)

    def _run() -> ScanResult:
        pipeline = ZeroLeakPipeline(
            config_path=str(config) if config else None,
            spacy_model=model,
        )
        return pipeline.scan(input_path=input_path, output_dir=output_dir, entities=entity_list)

    try:
        result = _run_quietly_if_json(json_output, _run)
    except Exception as exc:
        if json_output:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            Console(stderr=True).print(f"[red]Scan failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if open_preview:
        result.preview_opened = _open_file_locally(Path(result.preview_path))

    if json_output:
        _emit_json(result)
        return

    console = Console()
    table = Table(title=f"ZeroLeak Scan Summary (v{__version__})")
    table.add_column("ID", style="cyan", justify="right")
    table.add_column("Type", style="magenta")
    table.add_column("Masked Text", style="yellow")
    table.add_column("Page", justify="right")
    table.add_column("Channel")
    table.add_column("Enabled")
    table.add_column("Note")

    for hit in result.hits:
        table.add_row(
            f"#{hit.id}",
            hit.entity_type,
            hit.masked_text,
            str(hit.page),
            hit.channel,
            "YES" if hit.enabled else "NO",
            hit.skip_reason or "",
        )

    console.print(table)
    console.print(
        Panel.fit(
            f"Preview:  {result.preview_path}\n"
            f"Manifest: {result.manifest_path}\n"
            f"Enabled:  {result.enabled_hits} / {result.total_hits} "
            f"(Skipped: {result.skipped_hits})",
            title="Next Step: Review Preview & Apply",
        )
    )


@app.command()
def apply(
    input_path: Path = typer.Argument(..., help="Original input PDF or image file."),
    manifest: Path = typer.Option(
        ..., "-m", "--manifest", help="Path to manifest JSON produced by scan."
    ),
    output: Optional[Path] = typer.Option(
        None, "-o", "--output", help="Output redacted file path."
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom YAML rules file."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """Stage 2: Apply true physical redaction based on a reviewed manifest JSON."""

    def _run() -> ApplyResult:
        pipeline = ZeroLeakPipeline(config_path=str(config) if config else None)
        return pipeline.apply(input_path=input_path, manifest_path=manifest, output_path=output)

    try:
        result = _run_quietly_if_json(json_output, _run)
    except Exception as exc:
        if json_output:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            Console(stderr=True).print(f"[red]Apply failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _emit_json(result)
        if not result.verification.passed:
            raise typer.Exit(code=2)
        return

    console = Console()
    status_color = "green" if result.verification.passed else "red"
    console.print(
        Panel.fit(
            f"Output:        {result.output_path}\n"
            f"Applied Hits:  {result.applied_hits} (Skipped: {result.skipped_hits})\n"
            f"Verification:  [{status_color}]"
            f"{'PASSED' if result.verification.passed else 'FAILED'}[/{status_color}] "
            f"(leaked_terms={result.verification.leaked_terms}, "
            f"checked={result.verification.checked_items})",
            title="ZeroLeak Redaction Complete",
        )
    )
    if not result.verification.passed:
        raise typer.Exit(code=2)


@app.command()
def redact(
    input_path: Path = typer.Argument(..., help="Input PDF or image file to redact directly."),
    output: Optional[Path] = typer.Option(
        None, "-o", "--output", help="Output redacted file path."
    ),
    entities: Optional[str] = typer.Option(
        None, "--entities", help="Comma-separated entity types to redact."
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom YAML rules file."
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="spaCy Chinese model name."
    ),
    keep_manifest: bool = typer.Option(
        False, "--keep-manifest", help="Retain preview and manifest files beside the output."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """One-step redaction: scan and physically redact without manual confirmation."""
    entity_list = _parse_entities(entities)

    def _run() -> ApplyResult:
        pipeline = ZeroLeakPipeline(
            config_path=str(config) if config else None,
            spacy_model=model,
        )
        return pipeline.redact(
            input_path=input_path,
            output_path=output,
            entities=entity_list,
            keep_manifest=keep_manifest,
        )

    try:
        result = _run_quietly_if_json(json_output, _run)
    except Exception as exc:
        if json_output:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            Console(stderr=True).print(f"[red]Redact failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _emit_json(result)
        if not result.verification.passed:
            raise typer.Exit(code=2)
        return

    console = Console()
    status_color = "green" if result.verification.passed else "red"
    console.print(
        Panel.fit(
            f"Output:        {result.output_path}\n"
            f"Applied Hits:  {result.applied_hits} (Skipped: {result.skipped_hits})\n"
            f"Verification:  [{status_color}]"
            f"{'PASSED' if result.verification.passed else 'FAILED'}[/{status_color}] "
            f"(leaked_terms={result.verification.leaked_terms})",
            title="ZeroLeak Direct Redaction Complete",
        )
    )
    if not result.verification.passed:
        raise typer.Exit(code=2)


@app.command()
def doctor(
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom YAML rules file."
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="spaCy Chinese model name to verify."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """Check offline models, OCR backend, rules config, and true-redaction capability."""

    def _run() -> DoctorReport:
        errors: list[str] = []
        checks: dict[str, object] = {}

        cfg_path_str: str | None = None
        try:
            resolved_cfg = str(config) if config else str(find_default_config_path())
            cfg = load_config(config_path=resolved_cfg, spacy_model=model)
            cfg_path_str = str(cfg.config_path)
            checks["config"] = {"ok": True, "path": cfg_path_str}
        except Exception as exc:
            errors.append(f"Config error: {exc}")
            checks["config"] = {"ok": False, "error": str(exc)}

        available_models = get_installed_spacy_models()
        resolved_model: str | None = None
        try:
            resolved_model = resolve_spacy_model(model)
            checks["spacy"] = {"ok": True, "model": resolved_model, "available": available_models}
        except Exception as exc:
            errors.append(f"spaCy model error: {exc}")
            checks["spacy"] = {"ok": False, "available": available_models, "error": str(exc)}

        ocr_info = OcrEngine(lang="ch").check_ready()
        checks["ocr"] = ocr_info
        if not ocr_info.get("ready"):
            errors.append(f"OCR error: {ocr_info.get('error', 'not ready')}")

        selftest_ok = False
        try:
            selftest_ok = run_redaction_selftest()
            checks["pymupdf_selftest"] = {"ok": selftest_ok}
            if not selftest_ok:
                errors.append("PyMuPDF true-redaction self-test failed.")
        except Exception as exc:
            errors.append(f"PyMuPDF self-test error: {exc}")
            checks["pymupdf_selftest"] = {"ok": False, "error": str(exc)}

        try:
            presidio_ver = importlib.metadata.version("presidio-analyzer")
        except importlib.metadata.PackageNotFoundError:
            presidio_ver = "unknown"

        status = "ok" if (not errors and resolved_model and ocr_info.get("ready") and selftest_ok) else "error"
        return DoctorReport(
            status=status,  # type: ignore[arg-type]
            python_version=platform.python_version(),
            config_path=cfg_path_str,
            spacy_model=resolved_model,
            spacy_available_models=available_models,
            presidio_version=presidio_ver,
            pymupdf_version=getattr(fitz, "__version__", getattr(fitz, "VersionBind", "unknown")),
            ocr_ready=bool(ocr_info.get("ready")),
            ocr_backend=ocr_info.get("backend"),
            redaction_selftest_passed=selftest_ok,
            checks=checks,
            errors=errors,
        )

    report = _run_quietly_if_json(json_output, _run)
    if json_output:
        _emit_json(report)
        if report.status != "ok":
            raise typer.Exit(code=1)
        return

    console = Console()
    color = "green" if report.status == "ok" else "red"
    console.print(
        Panel.fit(
            f"Status:            [{color}]{report.status.upper()}[/{color}]\n"
            f"Python:            {report.python_version}\n"
            f"Config:            {report.config_path}\n"
            f"spaCy Model:       {report.spacy_model} (installed: {', '.join(report.spacy_available_models) or 'none'})\n"
            f"Presidio:          {report.presidio_version}\n"
            f"PyMuPDF:           {report.pymupdf_version}\n"
            f"OCR Ready:         {report.ocr_ready} ({report.ocr_backend})\n"
            f"Redaction Test:    {'PASSED' if report.redaction_selftest_passed else 'FAILED'}"
            + (f"\nErrors:\n- " + "\n- ".join(report.errors) if report.errors else ""),
            title=f"ZeroLeak Doctor (v{__version__})",
        )
    )
    if report.status != "ok":
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
