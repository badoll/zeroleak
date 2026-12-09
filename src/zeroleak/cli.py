"""Typer CLI for ZeroLeak (`scan`, `apply`, `redact`, `doctor`, `scenarios`)."""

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
    find_default_scenarios_dir,
    get_installed_spacy_models,
    load_base_config,
    resolve_spacy_model,
)
from zeroleak.models import ApplyResult, DoctorReport, ScanResult, ScenarioInfo
from zeroleak.ocr_engine import OcrEngine
from zeroleak.pdf_engine import run_redaction_selftest
from zeroleak.pipeline import ZeroLeakPipeline
from zeroleak.scenarios import ScenarioPlugin, ScenarioRegistry

app = typer.Typer(
    name="zeroleak",
    help="Offline physical true PII redaction CLI for Chinese PDFs and images.",
    no_args_is_help=True,
)
scenarios_app = typer.Typer(
    name="scenarios",
    help="Inspect and manage ZeroLeak scenario plugins.",
    invoke_without_command=True,
)
app.add_typer(scenarios_app, name="scenarios")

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


def _plugin_to_info(plugin: ScenarioPlugin) -> ScenarioInfo:
    return ScenarioInfo(
        name=plugin.name,
        display_name=plugin.display_name,
        description=plugin.description,
        version=plugin.version,
        default_enabled=plugin.default_enabled,
        source_type=plugin.source_type,
        source_path=plugin.source_path,
        entities=plugin.all_entity_types(),
        auto_detect_keywords=list(plugin.auto_detect_keywords),
        regex_rule_count=len(plugin.regex_rules),
        form_context_rule_count=len(plugin.form_context_rules),
        context_exclusion_count=len(plugin.context_exclusion_keywords),
    )


def _discover_registry(
    config: Optional[Path],
    scenarios_dir: Optional[list[Path]],
    *,
    strict: bool = True,
) -> ScenarioRegistry:
    cfg_path = config.expanduser().resolve() if config else None
    if cfg_path is None:
        try:
            cfg_path = find_default_config_path()
        except FileNotFoundError:
            cfg_path = None
    builtin_dir = find_default_scenarios_dir(cfg_path)
    return ScenarioRegistry.discover(
        builtin_dir=builtin_dir,
        extra_dirs=scenarios_dir,
        strict=strict,
    )


def _format_scenario_summary_lines(
    scenarios: list[str],
    scenario_mode: str,
    auto_detected_scenarios: dict[str, list[str]],
) -> str:
    """Format scenario mode, auto-detection matches, and rerun tips for Rich CLI panels."""
    active_text = ", ".join(scenarios) if scenarios else "base"
    if scenario_mode != "auto":
        return f"Scenarios:     {active_text} ({scenario_mode})"

    if auto_detected_scenarios:
        matched_parts: list[str] = []
        for name, kws in auto_detected_scenarios.items():
            shown = ", ".join(kws[:5]) + ("..." if len(kws) > 5 else "")
            matched_parts.append(f"{name} (命中: {shown})" if shown else name)
        auto_line = f"Auto-Detect:   {'; '.join(matched_parts)}"
        tip_line = "Tip:           如自动判定不合适，可用 -s <场景名> 重跑（zeroleak scenarios list 查看全部场景）"
    else:
        auto_line = "Auto-Detect:   未匹配特定行业场景，已使用通用基线 (base)"
        tip_line = "Tip:           如需启用行业规则，可用 -s <场景名> 重跑（zeroleak scenarios list 查看全部场景）"

    return f"Scenarios:     {active_text} (auto)\n{auto_line}\n{tip_line}"


@app.command()
def scan(
    input_path: Path = typer.Argument(..., help="Input PDF or image file to scan."),
    output_dir: Optional[Path] = typer.Option(
        None, "-o", "--output-dir", help="Directory for preview file and manifest JSON."
    ),
    entities: Optional[str] = typer.Option(
        None, "--entities", help="Comma-separated entity types to detect (default: all configured)."
    ),
    scenario: Optional[str] = typer.Option(
        None,
        "-s",
        "--scenario",
        help="Scenario plugins to enable: 'auto' (default, auto-detect from document), comma-separated names (e.g. medical,contract,finance,resume), 'all', or 'base'.",
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom base YAML rules file."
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
            scenarios=scenario,
            scenarios_dirs=scenarios_dir,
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
    scenario_lines = _format_scenario_summary_lines(
        scenarios=result.scenarios,
        scenario_mode=result.scenario_mode,
        auto_detected_scenarios=result.auto_detected_scenarios,
    )
    console.print(
        Panel.fit(
            f"{scenario_lines}\n"
            f"Preview:       {result.preview_path}\n"
            f"Manifest:      {result.manifest_path}\n"
            f"Enabled:       {result.enabled_hits} / {result.total_hits} "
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
        None, "--config", help="Path to custom base YAML rules file."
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
    scenario: Optional[str] = typer.Option(
        None,
        "-s",
        "--scenario",
        help="Scenario plugins to enable: 'auto' (default, auto-detect from document), comma-separated names (e.g. medical,contract,finance,resume), 'all', or 'base'.",
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom base YAML rules file."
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
            scenarios=scenario,
            scenarios_dirs=scenarios_dir,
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
    scenario_lines = _format_scenario_summary_lines(
        scenarios=result.scenarios,
        scenario_mode=result.scenario_mode,
        auto_detected_scenarios=result.auto_detected_scenarios,
    )
    console.print(
        Panel.fit(
            f"{scenario_lines}\n"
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
        None, "--config", help="Path to custom base YAML rules file."
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="spaCy Chinese model name to verify."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """Check offline models, OCR backend, rules config, scenarios, and true-redaction capability."""

    def _run() -> DoctorReport:
        errors: list[str] = []
        checks: dict[str, object] = {}

        cfg_path_str: str | None = None
        resolved_cfg_path: Path | None = None
        try:
            resolved_cfg_path = (
                config.expanduser().resolve() if config else find_default_config_path()
            )
            cfg = load_base_config(config_path=resolved_cfg_path, spacy_model=model)
            cfg_path_str = str(cfg.config_path)
            checks["config"] = {"ok": True, "path": cfg_path_str}
        except Exception as exc:
            errors.append(f"Config error: {exc}")
            checks["config"] = {"ok": False, "error": str(exc)}

        discovered_scenarios: list[str] = []
        try:
            registry = ScenarioRegistry.discover(
                builtin_dir=find_default_scenarios_dir(resolved_cfg_path),
                extra_dirs=scenarios_dir,
                strict=False,
            )
            discovered_scenarios = [p.name for p in registry.list_plugins()]
            if registry.errors:
                errors.extend(registry.errors)
            checks["scenarios"] = {
                "ok": len(registry.errors) == 0,
                "default_mode": "auto",
                "available": discovered_scenarios,
                "default_enabled": [p.name for p in registry.list_plugins() if p.default_enabled],
                "errors": registry.errors,
            }
        except Exception as exc:
            errors.append(f"Scenario registry error: {exc}")
            checks["scenarios"] = {"ok": False, "error": str(exc)}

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

        status = (
            "ok"
            if (not errors and resolved_model and ocr_info.get("ready") and selftest_ok)
            else "error"
        )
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
            scenarios=discovered_scenarios,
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
            f"Scenarios:         {', '.join(report.scenarios) or 'none'}\n"
            f"spaCy Model:       {report.spacy_model} (installed: {', '.join(report.spacy_available_models) or 'none'})\n"
            f"Presidio:          {report.presidio_version}\n"
            f"PyMuPDF:           {report.pymupdf_version}\n"
            f"OCR Ready:         {report.ocr_ready} ({report.ocr_backend})\n"
            f"Redaction Test:    {'PASSED' if report.redaction_selftest_passed else 'FAILED'}"
            + ("\nErrors:\n- " + "\n- ".join(report.errors) if report.errors else ""),
            title=f"ZeroLeak Doctor (v{__version__})",
        )
    )
    if report.status != "ok":
        raise typer.Exit(code=1)


def _render_scenarios_list(
    config: Optional[Path],
    scenarios_dir: Optional[list[Path]],
    json_output: bool,
) -> None:
    try:
        registry = _discover_registry(config, scenarios_dir, strict=True)
        infos = [_plugin_to_info(plugin) for plugin in registry.list_plugins()]
    except Exception as exc:
        if json_output:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            Console(stderr=True).print(f"[red]Failed to load scenarios:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _emit_json(
            {
                "status": "ok",
                "count": len(infos),
                "scenarios": [info.model_dump() for info in infos],
            }
        )
        return

    console = Console()
    table = Table(title="ZeroLeak Available Scenario Plugins")
    table.add_column("Name", style="cyan")
    table.add_column("Display Name", style="magenta")
    table.add_column("Auto-Detect")
    table.add_column("Source")
    table.add_column("Entities", style="yellow")
    table.add_column("Description")

    for info in infos:
        auto_label = (
            f"YES ({len(info.auto_detect_keywords)} kw)"
            if info.auto_detect_keywords
            else "NO"
        )
        table.add_row(
            info.name,
            info.display_name,
            auto_label,
            info.source_type,
            ", ".join(info.entities) or "-",
            info.description,
        )
    console.print(table)


@scenarios_app.callback()
def scenarios_main(
    ctx: typer.Context,
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom base YAML rules file."
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """List available scenario plugins (default when no subcommand is specified)."""
    if ctx.invoked_subcommand is None:
        _render_scenarios_list(config=config, scenarios_dir=scenarios_dir, json_output=json_output)


@scenarios_app.command("list")
def scenarios_list(
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom base YAML rules file."
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """List all discovered scenario plugins."""
    _render_scenarios_list(config=config, scenarios_dir=scenarios_dir, json_output=json_output)


@scenarios_app.command("show")
def scenarios_show(
    name: str = typer.Argument(..., help="Scenario plugin name to inspect."),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to custom base YAML rules file."
    ),
    scenarios_dir: Optional[list[Path]] = typer.Option(
        None,
        "--scenarios-dir",
        help="Additional directory containing drop-in .yaml/.py scenario plugins (repeatable).",
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Emit strict machine-readable JSON output."
    ),
) -> None:
    """Show detailed metadata and rules count for a scenario plugin."""
    try:
        registry = _discover_registry(config, scenarios_dir, strict=True)
        plugin = registry.get(name)
        info = _plugin_to_info(plugin)
    except Exception as exc:
        if json_output:
            _emit_json({"status": "error", "error": str(exc)})
        else:
            Console(stderr=True).print(f"[red]Scenario lookup failed:[/red] {exc}")
        raise typer.Exit(code=1)

    if json_output:
        _emit_json({"status": "ok", "scenario": info.model_dump()})
        return

    console = Console()
    console.print(
        Panel.fit(
            f"Name:               {info.name}\n"
            f"Display Name:       {info.display_name}\n"
            f"Version:            {info.version}\n"
            f"Default Enabled:    {info.default_enabled}\n"
            f"Source:             {info.source_type} ({info.source_path})\n"
            f"Entities:           {', '.join(info.entities) or 'none'}\n"
            f"Regex Rules:        {info.regex_rule_count}\n"
            f"Form Rules:         {info.form_context_rule_count}\n"
            f"Exclusion Keywords: {info.context_exclusion_count}\n"
            f"Auto-Detect Terms:  {', '.join(info.auto_detect_keywords) or 'none'}\n"
            f"Description:        {info.description}",
            title=f"Scenario: {info.name}",
        )
    )


if __name__ == "__main__":
    app()
