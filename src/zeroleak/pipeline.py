"""Two-stage redaction state machine (scan -> manifest/preview -> apply -> verify)."""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal

import pymupdf as fitz
from PIL import Image

from zeroleak.analyzer import RawHit, ZhAnalyzer, is_label_fragment
from zeroleak.config import (
    ZeroLeakConfig,
    compose_config,
    find_default_scenarios_dir,
    load_base_config,
    load_config,
)
from zeroleak.models import (
    ApplyResult,
    EntityHit,
    RedactManifest,
    ScanResult,
    VerificationResult,
)
from zeroleak.ocr_engine import OcrEngine, OcrLine, compute_substring_bbox
from zeroleak.pdf_engine import (
    EmbeddedImageRegion,
    create_image_preview,
    create_pdf_preview,
    extract_embedded_images,
    extract_native_page_lines,
    extract_native_page_text_and_bboxes,
    image_box_to_rect,
    image_px_to_pdf_pt,
    is_native_page,
    load_normalized_image,
    pdf_pt_to_image_px,
    redact_image,
    redact_pdf,
    render_pdf_page_image,
    span_to_rects,
)
from zeroleak.scenarios import ScenarioPlugin, ScenarioRegistry

PDF_SUFFIXES = {".pdf"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
_DATE_LIKE_RE = re.compile(r"\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?")


def _is_propagatable_id(text: str, entity_type: str) -> bool:
    """Reject dates and non-numeric words from document-wide ID propagation."""
    cleaned = text.strip()
    if len(cleaned) < 6:
        return False
    if entity_type == "EMAIL":
        return "@" in cleaned
    if _DATE_LIKE_RE.fullmatch(cleaned):
        return False
    return sum(ch.isdigit() for ch in cleaned) >= 3


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _detect_input_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in PDF_SUFFIXES:
        return "pdf"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    raise ValueError(f"Unsupported file type '{suffix}'. Supported: PDF and common image formats.")


def _find_spatial_left_exclusion(
    analyzer: ZhAnalyzer,
    hit_rect: list[float],
    line_items: list[tuple[str, list[float]]],
) -> str | None:
    """Check if a visually aligned left-side label on the same row excludes this hit."""
    hx0, hy0, _, hy1 = hit_rect
    hit_cy = (hy0 + hy1) / 2.0
    hit_h = max(hy1 - hy0, 4.0)
    max_gap = hit_h * 6.5

    left_matches: list[tuple[str, list[float]]] = []
    for text, rect in line_items:
        _, ly0, lx1, ly1 = rect
        line_cy = (ly0 + ly1) / 2.0
        line_h = max(ly1 - ly0, 4.0)
        if abs(line_cy - hit_cy) > max(hit_h, line_h) * 0.75:
            continue
        if lx1 <= hx0 + 2.0 and (hx0 - lx1) <= max_gap:
            left_matches.append((text, rect))

    if not left_matches:
        return None

    left_matches.sort(key=lambda item: (item[1][0], item[1][2]))
    join_tol = max(2.0, hit_h * 1.0)
    grouped = [left_matches[-1][0]]
    next_x0 = left_matches[-1][1][0]
    for text, rect in reversed(left_matches[:-1]):
        if next_x0 - rect[2] <= join_tol:
            grouped.append(text)
            next_x0 = rect[0]
        else:
            break
    label_text = "".join(reversed(grouped))
    return analyzer.check_label_only_exclusion(label_text)


def _rect_iou_list(a: list[float], b: list[float]) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(0.0, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(0.0, (b[2] - b[0]) * (b[3] - b[1]))
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _rects_overlap(rects_a: list[list[float]], rects_b: list[list[float]], iou_thresh: float = 0.3) -> bool:
    for ra in rects_a:
        for rb in rects_b:
            if _rect_iou_list(ra, rb) > iou_thresh:
                return True
    return False


def _order_ocr_lines_visually(ocr_lines: list[OcrLine]) -> list[tuple[OcrLine, list[float]]]:
    """Order OCR lines by visual row (top-to-bottom) and left-to-right within each row."""
    boxed: list[tuple[OcrLine, list[float], float, float]] = []
    for line in ocr_lines:
        if not line.text or not line.polygon:
            continue
        xs = [float(p[0]) for p in line.polygon]
        ys = [float(p[1]) for p in line.polygon]
        box = [min(xs), min(ys), max(xs), max(ys)]
        cy = (box[1] + box[3]) / 2.0
        h = max(box[3] - box[1], 4.0)
        boxed.append((line, box, cy, h))

    if not boxed:
        return []

    boxed.sort(key=lambda item: (item[2], item[1][0]))
    rows: list[list[tuple[OcrLine, list[float], float, float]]] = []
    for item in boxed:
        if not rows:
            rows.append([item])
            continue
        last_row = rows[-1]
        row_cy = sum(x[2] for x in last_row) / len(last_row)
        row_h = max(x[3] for x in last_row)
        if abs(item[2] - row_cy) <= max(item[3], row_h) * 0.55:
            last_row.append(item)
        else:
            rows.append([item])

    ordered: list[tuple[OcrLine, list[float]]] = []
    for row in rows:
        row.sort(key=lambda x: x[1][0])
        for line, box, _, _ in row:
            ordered.append((line, box))
    return ordered


@dataclass
class _ScanHitItem:
    raw: RawHit
    page_num: int
    channel: Literal["native", "ocr"]
    rects: list[list[float]]
    coord_space: Literal["pdf_pt", "image_px"]
    dpi: int | None
    segment_id: int


@dataclass
class _NativeSegmentData:
    segment_id: int
    page_num: int
    text: str
    char_bboxes: list[tuple[float, float, float, float] | None]
    page: fitz.Page
    page_lines: list[tuple[str, list[float]]]


@dataclass
class _OcrSegmentData:
    segment_id: int
    page_num: int
    full_text: str
    ocr_lines: list[OcrLine]
    line_spans: list[tuple[int, int, int]]
    image_size: tuple[int, int]
    coord_space: Literal["pdf_pt", "image_px"]
    dpi: int | None
    page_rect: fitz.Rect | None
    target_rect: fitz.Rect | None
    ocr_line_items: list[tuple[str, list[float]]]


class ZeroLeakPipeline:
    """Coordinates dual-channel scanning, preview generation, redaction, and verification."""

    def __init__(
        self,
        config: ZeroLeakConfig | None = None,
        config_path: str | Path | None = None,
        spacy_model: str | None = None,
        analyzer: ZhAnalyzer | None = None,
        ocr_engine: OcrEngine | None = None,
        scenarios: str | Iterable[str] | None = None,
        scenarios_dirs: Iterable[str | Path] | None = None,
    ) -> None:
        self._auto_scenarios = False
        self._scenario_mode = "explicit"
        self._auto_detected_scenarios: dict[str, list[str]] = {}
        self._base_config: ZeroLeakConfig | None = None
        self._registry: ScenarioRegistry | None = None
        self._pinned_plugins: list[ScenarioPlugin] = []

        if config is not None:
            self.config = config
        elif analyzer is not None:
            self.config = analyzer.config
        else:
            base = load_base_config(config_path=config_path, spacy_model=spacy_model)
            builtin_dir = find_default_scenarios_dir(base.config_path)
            registry = ScenarioRegistry.discover(
                builtin_dir=builtin_dir,
                extra_dirs=scenarios_dirs,
            )
            pinned, is_auto, mode = registry.resolve_with_mode(scenarios)
            self._scenario_mode = mode
            if is_auto:
                self._auto_scenarios = True
                self._base_config = base
                self._registry = registry
                self._pinned_plugins = pinned
                self.config = compose_config(base, pinned)
            else:
                self.config = compose_config(base, pinned)

        self._analyzer = analyzer
        self._ocr_engine = ocr_engine

    @property
    def analyzer(self) -> ZhAnalyzer:
        if self._analyzer is None:
            self._analyzer = ZhAnalyzer(config=self.config)
        return self._analyzer

    def _resolve_auto_analyzer_for_text(self, sample_text: str) -> ZhAnalyzer:
        if not self._auto_scenarios or self._base_config is None or self._registry is None:
            return self.analyzer
        detected_details = self._registry.detect_scenarios_with_details(sample_text)
        self._auto_detected_scenarios = {
            plugin.name: keywords for plugin, keywords in detected_details
        }
        chosen: list[ScenarioPlugin] = []
        seen: set[str] = set()
        for plugin in [*self._pinned_plugins, *(p for p, _ in detected_details)]:
            if plugin.name not in seen:
                seen.add(plugin.name)
                chosen.append(plugin)
        active_config = compose_config(self._base_config, chosen)
        self.config = active_config
        self._analyzer = ZhAnalyzer(config=active_config)
        return self._analyzer

    @property
    def ocr_engine(self) -> OcrEngine:
        if self._ocr_engine is None:
            self._ocr_engine = OcrEngine(lang="ch")
        return self._ocr_engine

    def scan(
        self,
        input_path: str | Path,
        output_dir: str | Path | None = None,
        entities: list[str] | None = None,
    ) -> ScanResult:
        """Stage 1: two-pass scan (extract + document-level propagation), preview + manifest."""
        src = Path(input_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Input file not found: {src}")

        input_type = _detect_input_type(src)
        out_dir = Path(output_dir).expanduser().resolve() if output_dir else src.parent
        out_dir.mkdir(parents=True, exist_ok=True)

        stem = src.stem
        preview_ext = ".pdf" if input_type == "pdf" else ".png"
        preview_path = out_dir / f"{stem}.preview{preview_ext}"
        manifest_path = out_dir / f"{stem}.manifest.json"
        self._auto_detected_scenarios = {}

        scan_items: list[_ScanHitItem] = []
        native_segments: list[_NativeSegmentData] = []
        ocr_segments: list[_OcrSegmentData] = []
        next_seg_id = 1

        if input_type == "pdf":
            with fitz.open(src) as doc:
                page_count = len(doc)
                page_is_native: dict[int, bool] = {}
                embedded_cache: dict[int, list[EmbeddedImageRegion]] = {}
                ocr_cache: dict[tuple[int, int], list[OcrLine]] = {}
                full_page_img_cache: dict[int, Image.Image] = {}

                if self._auto_scenarios:
                    text_samples: list[str] = []
                    for pno in range(page_count):
                        page = doc[pno]
                        page_num = pno + 1
                        native = is_native_page(page, min_chars=self.config.native_text_min_chars)
                        page_is_native[page_num] = native
                        if native:
                            text_samples.append(page.get_text("text"))
                            regions = extract_embedded_images(
                                doc, page, dpi=self.config.ocr_dpi
                            )
                            embedded_cache[page_num] = regions
                            for r_idx, region in enumerate(regions, start=1):
                                lines = self.ocr_engine.recognize_image(region.image)
                                ocr_cache[(page_num, r_idx)] = lines
                                text_samples.extend(line.text for line in lines)
                        else:
                            img = render_pdf_page_image(page, dpi=self.config.ocr_dpi)
                            full_page_img_cache[page_num] = img
                            lines = self.ocr_engine.recognize_image(img)
                            ocr_cache[(page_num, 0)] = lines
                            text_samples.extend(line.text for line in lines)

                    active_analyzer = self._resolve_auto_analyzer_for_text("\n".join(text_samples))
                else:
                    active_analyzer = self.analyzer

                for pno in range(page_count):
                    page = doc[pno]
                    page_num = pno + 1
                    native = page_is_native.get(
                        page_num,
                        is_native_page(page, min_chars=active_analyzer.config.native_text_min_chars),
                    )
                    if native:
                        native_seg, native_hits = self._scan_native_pdf_page_items(
                            page=page,
                            page_num=page_num,
                            segment_id=next_seg_id,
                            entities=entities,
                            analyzer=active_analyzer,
                        )
                        next_seg_id += 1
                        native_segments.append(native_seg)
                        scan_items.extend(native_hits)

                        regions = embedded_cache.get(page_num)
                        if regions is None:
                            regions = extract_embedded_images(
                                doc, page, dpi=active_analyzer.config.ocr_dpi
                            )
                        for r_idx, region in enumerate(regions, start=1):
                            ocr_seg, ocr_hits = self._scan_ocr_segment_items(
                                image=region.image,
                                page_num=page_num,
                                segment_id=next_seg_id,
                                entities=entities,
                                page_rect=None,
                                target_rect=region.rect,
                                dpi=active_analyzer.config.ocr_dpi,
                                analyzer=active_analyzer,
                                precomputed_ocr_lines=ocr_cache.get((page_num, r_idx)),
                            )
                            next_seg_id += 1
                            if ocr_seg is not None:
                                ocr_segments.append(ocr_seg)
                            for oh in ocr_hits:
                                if any(
                                    nh.page_num == page_num and _rects_overlap(oh.rects, nh.rects)
                                    for nh in native_hits
                                ):
                                    continue
                                scan_items.append(oh)
                    else:
                        img = full_page_img_cache.get(page_num)
                        if img is None:
                            img = render_pdf_page_image(page, dpi=active_analyzer.config.ocr_dpi)
                        ocr_seg, ocr_hits = self._scan_ocr_segment_items(
                            image=img,
                            page_num=page_num,
                            segment_id=next_seg_id,
                            entities=entities,
                            page_rect=page.rect,
                            target_rect=None,
                            dpi=active_analyzer.config.ocr_dpi,
                            analyzer=active_analyzer,
                            precomputed_ocr_lines=ocr_cache.get((page_num, 0)),
                        )
                        next_seg_id += 1
                        if ocr_seg is not None:
                            ocr_segments.append(ocr_seg)
                        scan_items.extend(ocr_hits)

                self._apply_document_consistency_and_propagation(
                    scan_items=scan_items,
                    native_segments=native_segments,
                    ocr_segments=ocr_segments,
                    entities=entities,
                    analyzer=active_analyzer,
                )
                hits = self._finalize_hits(scan_items, analyzer=active_analyzer)

            create_pdf_preview(src, hits, preview_path)
        else:
            page_count = 1
            rgb = load_normalized_image(src, mode="RGB")
            precomputed = self.ocr_engine.recognize_image(rgb) if self._auto_scenarios else None
            if self._auto_scenarios and precomputed is not None:
                active_analyzer = self._resolve_auto_analyzer_for_text(
                    "\n".join(line.text for line in precomputed)
                )
            else:
                active_analyzer = self.analyzer

            ocr_seg, ocr_hits = self._scan_ocr_segment_items(
                image=rgb,
                page_num=1,
                segment_id=next_seg_id,
                entities=entities,
                page_rect=None,
                target_rect=None,
                dpi=None,
                analyzer=active_analyzer,
                precomputed_ocr_lines=precomputed,
            )
            if ocr_seg is not None:
                ocr_segments.append(ocr_seg)
            scan_items.extend(ocr_hits)

            self._apply_document_consistency_and_propagation(
                scan_items=scan_items,
                native_segments=native_segments,
                ocr_segments=ocr_segments,
                entities=entities,
                analyzer=active_analyzer,
            )
            hits = self._finalize_hits(scan_items, analyzer=active_analyzer)
            create_image_preview(src, hits, preview_path)

        active_scenarios = list(active_analyzer.config.active_scenarios)
        auto_detected = dict(self._auto_detected_scenarios)
        manifest = RedactManifest(
            input_path=str(src),
            input_sha256=_sha256_file(src),
            input_type=input_type,  # type: ignore[arg-type]
            preview_path=str(preview_path),
            page_count=page_count,
            ocr_dpi=active_analyzer.config.ocr_dpi,
            scenarios=active_scenarios,
            scenario_mode=self._scenario_mode,
            auto_detected_scenarios=auto_detected,
            hits=hits,
        )
        manifest_path.write_text(
            manifest.model_dump_json(indent=2),
            encoding="utf-8",
        )

        counts = dict(Counter(h.entity_type for h in hits if h.enabled))
        enabled_count = sum(1 for h in hits if h.enabled)
        skipped_count = len(hits) - enabled_count

        return ScanResult(
            input_path=str(src),
            input_type=input_type,  # type: ignore[arg-type]
            preview_path=str(preview_path),
            manifest_path=str(manifest_path),
            page_count=page_count,
            total_hits=len(hits),
            enabled_hits=enabled_count,
            skipped_hits=skipped_count,
            scenarios=active_scenarios,
            scenario_mode=self._scenario_mode,
            auto_detected_scenarios=auto_detected,
            counts_by_type=counts,
            hits=hits,
        )

    def _scan_native_pdf_page_items(
        self,
        page: fitz.Page,
        page_num: int,
        segment_id: int,
        entities: list[str] | None,
        analyzer: ZhAnalyzer | None = None,
    ) -> tuple[_NativeSegmentData, list[_ScanHitItem]]:
        active_analyzer = analyzer or self.analyzer
        cfg = active_analyzer.config
        text, char_bboxes = extract_native_page_text_and_bboxes(
            page,
            extra_label_keywords=cfg.context_exclusion_keywords,
            known_labels=cfg.known_form_labels,
            staff_role_patterns=cfg.staff_role_patterns,
            positive_subject_labels=cfg.positive_subject_labels,
        )
        page_lines = extract_native_page_lines(page)
        raw_hits = active_analyzer.analyze_text(text, entities=entities)
        items: list[_ScanHitItem] = []

        for rh in raw_hits:
            rects = span_to_rects(rh.start, rh.end, char_bboxes, page, rh.text)
            if not rects:
                continue
            if (
                rh.enabled
                and rh.source == "SpacyRecognizer"
                and rh.entity_type in cfg.context_exclusion_entity_types
            ):
                spatial_reason = _find_spatial_left_exclusion(
                    active_analyzer,
                    rects[0],
                    page_lines,
                )
                if spatial_reason:
                    rh.enabled = False
                    rh.skip_reason = spatial_reason
            items.append(
                _ScanHitItem(
                    raw=rh,
                    page_num=page_num,
                    channel="native",
                    rects=rects,
                    coord_space="pdf_pt",
                    dpi=None,
                    segment_id=segment_id,
                )
            )

        seg = _NativeSegmentData(
            segment_id=segment_id,
            page_num=page_num,
            text=text,
            char_bboxes=char_bboxes,
            page=page,
            page_lines=page_lines,
        )
        return seg, items

    def _scan_ocr_segment_items(
        self,
        image: Image.Image,
        page_num: int,
        segment_id: int,
        entities: list[str] | None,
        page_rect: fitz.Rect | None,
        target_rect: fitz.Rect | None,
        dpi: int | None,
        analyzer: ZhAnalyzer | None = None,
        precomputed_ocr_lines: list[OcrLine] | None = None,
    ) -> tuple[_OcrSegmentData | None, list[_ScanHitItem]]:
        active_analyzer = analyzer or self.analyzer
        cfg = active_analyzer.config
        raw_ocr_lines = (
            precomputed_ocr_lines
            if precomputed_ocr_lines is not None
            else self.ocr_engine.recognize_image(image)
        )
        ordered_pairs = _order_ocr_lines_visually(raw_ocr_lines)
        if not ordered_pairs:
            return None, []

        ocr_lines = [p[0] for p in ordered_pairs]
        px_boxes = [p[1] for p in ordered_pairs]

        # Join OCR lines with 2D same-row label -> value merging while preserving per-line spans
        joined_parts: list[str] = []
        line_spans: list[tuple[int, int, int]] = []
        cursor = 0
        for idx, (line, box) in enumerate(ordered_pairs):
            if idx > 0:
                prev_line, prev_box = ordered_pairs[idx - 1]
                prev_cy = (prev_box[1] + prev_box[3]) / 2.0
                prev_h = max(prev_box[3] - prev_box[1], 4.0)
                cur_cy = (box[1] + box[3]) / 2.0
                cur_h = max(box[3] - box[1], 4.0)
                row_h = max(prev_h, cur_h)
                same_row = abs(cur_cy - prev_cy) <= row_h * 0.65
                gap_ok = (box[0] >= prev_box[2] - 2.0) and ((box[0] - prev_box[2]) <= row_h * 6.5)
                if (
                    same_row
                    and gap_ok
                    and active_analyzer.is_label_fragment(prev_line.text)
                    and not active_analyzer.is_label_fragment(line.text)
                ):
                    joined_parts.append(" ")
                else:
                    joined_parts.append("\n")
                cursor += 1

            txt = line.text
            joined_parts.append(txt)
            line_spans.append((cursor, cursor + len(txt), idx))
            cursor += len(txt)

        full_text = "".join(joined_parts)
        raw_hits = active_analyzer.analyze_text(full_text, entities=entities)

        coord_space: Literal["pdf_pt", "image_px"] = (
            "pdf_pt" if (target_rect is not None or page_rect is not None) else "image_px"
        )
        ocr_line_items: list[tuple[str, list[float]]] = []
        for line, px_box in zip(ocr_lines, px_boxes):
            stripped = line.text.strip()
            if not stripped:
                continue
            mapped_box = self._map_ocr_box(px_box, image.size, page_rect, target_rect, dpi)
            ocr_line_items.append((stripped, mapped_box))

        items: list[_ScanHitItem] = []
        for rh in raw_hits:
            rects = self._ocr_span_to_rects(
                start=rh.start,
                end=rh.end,
                ocr_lines=ocr_lines,
                line_spans=line_spans,
                image_size=image.size,
                page_rect=page_rect,
                target_rect=target_rect,
                dpi=dpi,
            )
            if not rects:
                continue

            if (
                rh.enabled
                and rh.source == "SpacyRecognizer"
                and rh.entity_type in cfg.context_exclusion_entity_types
            ):
                spatial_reason = _find_spatial_left_exclusion(
                    active_analyzer,
                    rects[0],
                    ocr_line_items,
                )
                if spatial_reason:
                    rh.enabled = False
                    rh.skip_reason = spatial_reason

            items.append(
                _ScanHitItem(
                    raw=rh,
                    page_num=page_num,
                    channel="ocr",
                    rects=rects,
                    coord_space=coord_space,
                    dpi=dpi,
                    segment_id=segment_id,
                )
            )

        seg = _OcrSegmentData(
            segment_id=segment_id,
            page_num=page_num,
            full_text=full_text,
            ocr_lines=ocr_lines,
            line_spans=line_spans,
            image_size=image.size,
            coord_space=coord_space,
            dpi=dpi,
            page_rect=page_rect,
            target_rect=target_rect,
            ocr_line_items=ocr_line_items,
        )
        return seg, items

    @staticmethod
    def _map_ocr_box(
        px_box: list[float],
        image_size: tuple[int, int],
        page_rect: fitz.Rect | None,
        target_rect: fitz.Rect | None,
        dpi: int | None,
    ) -> list[float]:
        if target_rect is not None:
            return image_box_to_rect(px_box, image_size, target_rect)
        if page_rect is not None and dpi is not None:
            return image_px_to_pdf_pt(px_box, page_rect, dpi)
        return px_box

    def _ocr_span_to_rects(
        self,
        start: int,
        end: int,
        ocr_lines: list[OcrLine],
        line_spans: list[tuple[int, int, int]],
        image_size: tuple[int, int],
        page_rect: fitz.Rect | None,
        target_rect: fitz.Rect | None,
        dpi: int | None,
    ) -> list[list[float]]:
        rects: list[list[float]] = []
        for l_start, l_end, l_idx in line_spans:
            ov_start = max(start, l_start)
            ov_end = min(end, l_end)
            if ov_start >= ov_end:
                continue
            ocr_line = ocr_lines[l_idx]
            local_start = ov_start - l_start
            local_end = ov_end - l_start
            px_rect = compute_substring_bbox(
                text=ocr_line.text,
                polygon=ocr_line.polygon,
                start=local_start,
                end=local_end,
                pad_px=2.0,
                image_size=image_size,
            )
            rects.append(self._map_ocr_box(px_rect, image_size, page_rect, target_rect, dpi))
        return rects

    def _apply_document_consistency_and_propagation(
        self,
        scan_items: list[_ScanHitItem],
        native_segments: list[_NativeSegmentData],
        ocr_segments: list[_OcrSegmentData],
        entities: list[str] | None,
        analyzer: ZhAnalyzer | None = None,
    ) -> None:
        """Pass 2: unify staff exclusions and propagate confirmed subject PII across all pages."""
        active_analyzer = analyzer or self.analyzer
        cfg = active_analyzer.config
        propagate_types = cfg.propagatable_entity_types

        confirmed_names: set[str] = {
            item.raw.text
            for item in scan_items
            if item.raw.enabled
            and item.raw.entity_type == "PERSON"
            and item.raw.source != "SpacyRecognizer"
            and len(item.raw.text.strip()) >= 2
            and (len(item.raw.text.strip()) <= 4 or "·" in item.raw.text)
            and not active_analyzer.is_label_fragment(item.raw.text)
            and not any(kw in item.raw.text for kw in cfg.context_exclusion_keywords)
        }
        confirmed_ids: dict[str, str] = {}
        for item in scan_items:
            if (
                item.raw.enabled
                and item.raw.entity_type in propagate_types
                and _is_propagatable_id(item.raw.text, item.raw.entity_type)
            ):
                confirmed_ids.setdefault(item.raw.text, item.raw.entity_type)

        confirmed_staff: set[str] = {
            item.raw.text
            for item in scan_items
            if not item.raw.enabled
            and (item.raw.skip_reason or "").startswith("context_excluded")
            and len(item.raw.text.strip()) >= 2
        } - confirmed_names

        # 1. Staff consistency: suppress bare staff names mis-flagged elsewhere in the document
        if confirmed_staff:
            for item in scan_items:
                if (
                    item.raw.enabled
                    and item.raw.source == "SpacyRecognizer"
                    and item.raw.entity_type in cfg.context_exclusion_entity_types
                    and item.raw.text in confirmed_staff
                ):
                    item.raw.enabled = False
                    item.raw.skip_reason = "doc_consistent_staff"

        # 2. Subject propagation: recall unflagged occurrences of confirmed subject names & IDs
        allowed_entities = set(entities) if entities is not None else None
        prop_terms: list[tuple[str, str, bool]] = [
            (name, "PERSON", False) for name in confirmed_names
        ] + [(val, etype, True) for val, etype in confirmed_ids.items()]
        prop_terms.sort(key=lambda t: len(t[0]), reverse=True)
        if not prop_terms:
            return

        compiled_terms: list[tuple[str, str, re.Pattern[str]]] = []
        for term, etype, is_id in prop_terms:
            if allowed_entities is not None and etype not in allowed_entities:
                continue
            if is_id or term.isascii():
                pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])")
            else:
                pat = re.compile(re.escape(term))
            compiled_terms.append((term, etype, pat))

        if not compiled_terms:
            return

        for seg in native_segments:
            self._propagate_into_segment(
                seg_id=seg.segment_id,
                page_num=seg.page_num,
                seg_text=seg.text,
                channel="native",
                coord_space="pdf_pt",
                dpi=None,
                compiled_terms=compiled_terms,
                scan_items=scan_items,
                rect_fn=lambda s, e, t, seg=seg: span_to_rects(s, e, seg.char_bboxes, seg.page, t),
                left_items=seg.page_lines,
                analyzer=active_analyzer,
            )

        for seg in ocr_segments:
            self._propagate_into_segment(
                seg_id=seg.segment_id,
                page_num=seg.page_num,
                seg_text=seg.full_text,
                channel="ocr",
                coord_space=seg.coord_space,
                dpi=seg.dpi,
                compiled_terms=compiled_terms,
                scan_items=scan_items,
                rect_fn=lambda s, e, _t, seg=seg: self._ocr_span_to_rects(
                    start=s,
                    end=e,
                    ocr_lines=seg.ocr_lines,
                    line_spans=seg.line_spans,
                    image_size=seg.image_size,
                    page_rect=seg.page_rect,
                    target_rect=seg.target_rect,
                    dpi=seg.dpi,
                ),
                left_items=seg.ocr_line_items,
                analyzer=active_analyzer,
            )

    def _propagate_into_segment(
        self,
        seg_id: int,
        page_num: int,
        seg_text: str,
        channel: Literal["native", "ocr"],
        coord_space: Literal["pdf_pt", "image_px"],
        dpi: int | None,
        compiled_terms: list[tuple[str, str, re.Pattern[str]]],
        scan_items: list[_ScanHitItem],
        rect_fn,
        left_items: list[tuple[str, list[float]]],
        analyzer: ZhAnalyzer | None = None,
    ) -> None:
        active_analyzer = analyzer or self.analyzer
        cfg = active_analyzer.config
        for term, etype, pat in compiled_terms:
            for match in pat.finditer(seg_text):
                s, e = match.span()
                if any(
                    it.segment_id == seg_id and not (e <= it.raw.start or s >= it.raw.end)
                    for it in scan_items
                ):
                    continue

                raw = RawHit(
                    start=s,
                    end=e,
                    text=term,
                    entity_type=etype,
                    score=0.95,
                    enabled=True,
                    skip_reason=None,
                    source="DocumentSubjectPropagator",
                )
                excl = active_analyzer._check_context_exclusion(seg_text, raw)
                if excl:
                    continue

                rects = rect_fn(s, e, term)
                if not rects:
                    continue

                if etype in cfg.context_exclusion_entity_types:
                    spatial_excl = _find_spatial_left_exclusion(active_analyzer, rects[0], left_items)
                    if spatial_excl:
                        continue

                if any(
                    it.page_num == page_num and _rects_overlap(rects, it.rects)
                    for it in scan_items
                ):
                    continue

                scan_items.append(
                    _ScanHitItem(
                        raw=raw,
                        page_num=page_num,
                        channel=channel,
                        rects=rects,
                        coord_space=coord_space,
                        dpi=dpi,
                        segment_id=seg_id,
                    )
                )

    def _finalize_hits(
        self,
        scan_items: list[_ScanHitItem],
        analyzer: ZhAnalyzer | None = None,
    ) -> list[EntityHit]:
        active_analyzer = analyzer or self.analyzer
        ordered = sorted(
            scan_items,
            key=lambda it: (
                it.page_num,
                min(r[1] for r in it.rects),
                min(r[0] for r in it.rects),
            ),
        )
        return [
            self._to_entity_hit(
                hit_id=idx,
                raw=it.raw,
                page_num=it.page_num,
                channel=it.channel,
                rects=it.rects,
                coord_space=it.coord_space,
                dpi=it.dpi,
                analyzer=active_analyzer,
            )
            for idx, it in enumerate(ordered, start=1)
        ]

    @staticmethod
    def _to_entity_hit(
        hit_id: int,
        raw: RawHit,
        page_num: int,
        channel: str,
        rects: list[list[float]],
        coord_space: str,
        dpi: int | None,
        analyzer: ZhAnalyzer | None = None,
    ) -> EntityHit:
        masked = (
            analyzer.mask_text(raw.text, raw.entity_type)
            if analyzer is not None
            else raw.text
        )
        return EntityHit(
            id=hit_id,
            entity_type=raw.entity_type,
            masked_text=masked,
            page=page_num,
            channel=channel,  # type: ignore[arg-type]
            score=raw.score,
            enabled=raw.enabled,
            skip_reason=raw.skip_reason,
            source=raw.source,
            rects=rects,
            coord_space=coord_space,  # type: ignore[arg-type]
            dpi=dpi,
            text_length=len(raw.text),
            text_sha256=_sha256_text(raw.text),
        )

    def apply(
        self,
        input_path: str | Path,
        manifest_path: str | Path,
        output_path: str | Path | None = None,
    ) -> ApplyResult:
        """Stage 2: execute true redaction using an existing manifest and verify zero leakage."""
        src = Path(input_path).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"Input file not found: {src}")

        m_path = Path(manifest_path).expanduser().resolve()
        if not m_path.is_file():
            raise FileNotFoundError(f"Manifest file not found: {m_path}")

        manifest = RedactManifest.model_validate_json(m_path.read_text(encoding="utf-8"))
        input_type = _detect_input_type(src)
        out_ext = ".pdf" if input_type == "pdf" else ".png"
        out = (
            Path(output_path).expanduser().resolve()
            if output_path
            else src.with_name(f"{src.stem}.redacted{out_ext}")
        )
        if out == src:
            raise ValueError("Refusing to overwrite original input file. Choose a distinct output path.")

        enabled_hits = [h for h in manifest.hits if h.enabled]
        skipped_hits = len(manifest.hits) - len(enabled_hits)
        counts = dict(Counter(h.entity_type for h in enabled_hits))

        if input_type == "pdf":
            native_expectations = self._collect_native_expectations(src, enabled_hits)
            ocr_page_is_mixed: dict[int, bool] = {}
            with fitz.open(src) as src_doc:
                for pno in range(len(src_doc)):
                    ocr_page_is_mixed[pno + 1] = is_native_page(
                        src_doc[pno], min_chars=self.config.native_text_min_chars
                    )

            redact_pdf(
                src,
                manifest.hits,
                out,
                ocr_dpi=manifest.ocr_dpi or self.config.ocr_dpi,
                native_text_min_chars=self.config.native_text_min_chars,
            )
            verification = self._verify_redacted_pdf(
                output_path=out,
                enabled_hits=enabled_hits,
                all_hits=manifest.hits,
                native_expectations=native_expectations,
                ocr_page_is_mixed=ocr_page_is_mixed,
                ocr_dpi=manifest.ocr_dpi or self.config.ocr_dpi,
            )
        else:
            redact_image(src, manifest.hits, out)
            verification = self._verify_redacted_image(out, enabled_hits, all_hits=manifest.hits)

        return ApplyResult(
            status="ok" if verification.passed else "failed",
            input_path=str(src),
            output_path=str(out),
            manifest_path=str(m_path),
            applied_hits=len(enabled_hits),
            skipped_hits=skipped_hits,
            scenarios=list(manifest.scenarios),
            scenario_mode=manifest.scenario_mode,
            auto_detected_scenarios=dict(manifest.auto_detected_scenarios),
            counts_by_type=counts,
            verification=verification,
        )

    def redact(
        self,
        input_path: str | Path,
        output_path: str | Path | None = None,
        entities: list[str] | None = None,
        keep_manifest: bool = False,
    ) -> ApplyResult:
        """One-step redaction: scan + apply without manual confirmation."""
        src = Path(input_path).expanduser().resolve()
        input_type = _detect_input_type(src)
        out_ext = ".pdf" if input_type == "pdf" else ".png"
        out = (
            Path(output_path).expanduser().resolve()
            if output_path
            else src.with_name(f"{src.stem}.redacted{out_ext}")
        )

        if keep_manifest:
            scan_res = self.scan(src, output_dir=out.parent, entities=entities)
            return self.apply(src, scan_res.manifest_path, output_path=out)

        tmp_dir = Path(tempfile.mkdtemp(prefix="zeroleak_"))
        try:
            scan_res = self.scan(src, output_dir=tmp_dir, entities=entities)
            result = self.apply(src, scan_res.manifest_path, output_path=out)
            result.manifest_path = None
            return result
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @staticmethod
    def _collect_native_expectations(
        src_pdf: Path,
        enabled_hits: Iterable[EntityHit],
    ) -> dict[int, dict[str, object]]:
        """Extract in-memory target texts and baseline page counts prior to redaction."""
        expectations: dict[int, dict[str, object]] = {}
        native_by_page: dict[int, list[EntityHit]] = {}
        for hit in enabled_hits:
            if hit.channel == "native":
                native_by_page.setdefault(hit.page, []).append(hit)

        if not native_by_page:
            return expectations

        with fitz.open(src_pdf) as doc:
            for page_num, page_hits in native_by_page.items():
                if not (1 <= page_num <= len(doc)):
                    continue
                page = doc[page_num - 1]
                full_text = page.get_text("text")
                term_expected_removed: Counter[str] = Counter()
                clip_rects: list[tuple[int, list[float]]] = []

                for hit in page_hits:
                    for r in hit.rects:
                        clip_rects.append((hit.id, r))
                        frag = page.get_text("text", clip=fitz.Rect(r)).strip()
                        if len(frag) >= 2:
                            term_expected_removed[frag] += 1

                baseline_counts = {term: full_text.count(term) for term in term_expected_removed}
                expectations[page_num] = {
                    "clip_rects": clip_rects,
                    "baseline_counts": baseline_counts,
                    "expected_removed": dict(term_expected_removed),
                }
        return expectations

    def _verify_redacted_pdf(
        self,
        output_path: Path,
        enabled_hits: list[EntityHit],
        all_hits: list[EntityHit],
        native_expectations: dict[int, dict[str, object]],
        ocr_page_is_mixed: dict[int, bool],
        ocr_dpi: int,
    ) -> VerificationResult:
        leaked_terms = 0
        checked_items = 0
        details: list[str] = []

        with fitz.open(output_path) as out_doc:
            # 0. Verify sensitive PDF metadata fields were scrubbed
            meta = out_doc.metadata or {}
            for key in ("title", "author", "subject", "keywords", "creator"):
                checked_items += 1
                if (meta.get(key) or "").strip():
                    leaked_terms += 1
                    details.append(f"PDF metadata field '{key}' is non-empty after redaction")

            # 1. Verify native pages: clipped rects must be empty and term counts must decrease
            for page_num, exp in native_expectations.items():
                page = out_doc[page_num - 1]
                for hit_id, raw_rect in exp["clip_rects"]:  # type: ignore[attr-defined]
                    checked_items += 1
                    remaining = page.get_text("text", clip=fitz.Rect(raw_rect)).strip()
                    if remaining:
                        leaked_terms += 1
                        details.append(f"Page {page_num} hit #{hit_id} clip still contains extractable text")

                out_text = page.get_text("text")
                baseline_counts: dict[str, int] = exp["baseline_counts"]  # type: ignore[assignment]
                expected_removed: dict[str, int] = exp["expected_removed"]  # type: ignore[assignment]
                for term, base_cnt in baseline_counts.items():
                    removed = expected_removed[term]
                    max_allowed = max(0, base_cnt - removed)
                    actual_cnt = out_text.count(term)
                    checked_items += 1
                    if actual_cnt > max_allowed:
                        leaked_terms += actual_cnt - max_allowed
                        details.append(
                            f"Page {page_num} term occurrence count did not decrease as expected "
                            f"(remaining={actual_cnt}, max_allowed={max_allowed})"
                        )

            # 2. Verify OCR & mixed pages: black boxes + re-OCR hash check
            ocr_by_page: dict[int, list[EntityHit]] = {}
            for hit in enabled_hits:
                if hit.channel == "ocr":
                    ocr_by_page.setdefault(hit.page, []).append(hit)

            all_by_page: dict[int, list[EntityHit]] = {}
            for hit in all_hits:
                all_by_page.setdefault(hit.page, []).append(hit)

            for page_num, page_hits in ocr_by_page.items():
                page = out_doc[page_num - 1]
                if not ocr_page_is_mixed.get(page_num, False):
                    checked_items += 1
                    if page.get_text("text").strip():
                        leaked_terms += 1
                        details.append(f"Page {page_num} OCR page unexpectedly has extractable text")

                dpi = next((h.dpi for h in page_hits if h.dpi), ocr_dpi)
                img = render_pdf_page_image(page, dpi=dpi)
                for hit in page_hits:
                    for r in hit.rects:
                        checked_items += 1
                        px = (
                            pdf_pt_to_image_px(r, page.rect, dpi)
                            if hit.coord_space == "pdf_pt"
                            else (int(round(r[0])), int(round(r[1])), int(round(r[2])), int(round(r[3])))
                        )
                        if not _verify_box_black(img, px):
                            leaked_terms += 1
                            details.append(f"Page {page_num} hit #{hit.id} pixel region is not black")

                hash_leaks = _verify_ocr_image_no_hash_leak(
                    self.ocr_engine,
                    img,
                    enabled_hits=page_hits,
                    all_page_hits=all_by_page.get(page_num, page_hits),
                    scope_label=f"Page {page_num}",
                )
                checked_items += 1
                if hash_leaks:
                    leaked_terms += len(hash_leaks)
                    details.extend(hash_leaks)

        return VerificationResult(
            passed=(leaked_terms == 0),
            leaked_terms=leaked_terms,
            checked_items=checked_items,
            details=details,
        )

    def _verify_redacted_image(
        self,
        output_path: Path,
        enabled_hits: list[EntityHit],
        all_hits: list[EntityHit] | None = None,
    ) -> VerificationResult:
        leaked_terms = 0
        checked_items = 0
        details: list[str] = []

        rgb = load_normalized_image(output_path, mode="RGB")
        for hit in enabled_hits:
            for r in hit.rects:
                checked_items += 1
                box = (int(round(r[0])), int(round(r[1])), int(round(r[2])), int(round(r[3])))
                if not _verify_box_black(rgb, box):
                    leaked_terms += 1
                    details.append(f"Image hit #{hit.id} pixel region is not black")

        hash_leaks = _verify_ocr_image_no_hash_leak(
            self.ocr_engine,
            rgb,
            enabled_hits=enabled_hits,
            all_page_hits=all_hits if all_hits is not None else enabled_hits,
            scope_label="Image",
        )
        checked_items += 1
        if hash_leaks:
            leaked_terms += len(hash_leaks)
            details.extend(hash_leaks)

        return VerificationResult(
            passed=(leaked_terms == 0),
            leaked_terms=leaked_terms,
            checked_items=checked_items,
            details=details,
        )


def _verify_ocr_image_no_hash_leak(
    ocr_engine: OcrEngine,
    image: Image.Image,
    enabled_hits: list[EntityHit],
    all_page_hits: list[EntityHit],
    scope_label: str,
) -> list[str]:
    """Re-run OCR on a redacted image and fail if any enabled hit hash still appears."""
    targets_by_len: dict[int, set[str]] = defaultdict(set)
    hit_meta: dict[str, EntityHit] = {}
    for hit in enabled_hits:
        if hit.text_length >= 2:
            targets_by_len[hit.text_length].add(hit.text_sha256)
            hit_meta.setdefault(hit.text_sha256, hit)

    if not targets_by_len:
        return []

    max_allowed: Counter[str] = Counter(
        h.text_sha256 for h in all_page_hits if not h.enabled and h.text_sha256 in hit_meta
    )

    ocr_lines = ocr_engine.recognize_image(image)
    observed: Counter[str] = Counter()

    for line in ocr_lines:
        raw = line.text
        compact = re.sub(r"\s+", "", raw)
        variants = [raw] if raw == compact else [raw, compact]
        line_counts: Counter[str] = Counter()

        for text_var in variants:
            var_len = len(text_var)
            var_counts: Counter[str] = Counter()
            for length, hashes in targets_by_len.items():
                if var_len < length:
                    continue
                for i in range(var_len - length + 1):
                    digest = _sha256_text(text_var[i : i + length])
                    if digest in hashes:
                        var_counts[digest] += 1
            for digest, cnt in var_counts.items():
                if cnt > line_counts[digest]:
                    line_counts[digest] = cnt

        for digest, cnt in line_counts.items():
            observed[digest] += cnt

    leaks: list[str] = []
    for digest, cnt in observed.items():
        allowed = max_allowed.get(digest, 0)
        if cnt > allowed:
            sample_hit = hit_meta[digest]
            for _ in range(cnt - allowed):
                leaks.append(
                    f"{scope_label} re-OCR still detects redacted {sample_hit.entity_type} "
                    f"({sample_hit.masked_text}, hash={digest[:10]})"
                )
    return leaks


def _verify_box_black(image: Image.Image, box: tuple[int, int, int, int]) -> bool:
    """Verify sampled pixels inside `box` are pure black (<= 15 per channel after rasterization)."""
    w, h = image.size
    x0 = max(0, min(box[0], w - 1))
    y0 = max(0, min(box[1], h - 1))
    x1 = max(x0 + 1, min(box[2], w))
    y1 = max(y0 + 1, min(box[3], h))

    # Sample interior points (avoid 1px border anti-aliasing when PDF rescales PNG)
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    ix0 = min(x1 - 1, x0 + max(1, (x1 - x0) // 4))
    ix1 = max(x0, x1 - max(1, (x1 - x0) // 4) - 1)
    iy0 = min(y1 - 1, y0 + max(1, (y1 - y0) // 4))
    iy1 = max(y0, y1 - max(1, (y1 - y0) // 4) - 1)

    sample_pts = [(cx, cy), (ix0, iy0), (ix1, iy1), (ix0, iy1), (ix1, iy0)]
    for px, py in sample_pts:
        r, g, b = image.getpixel((px, py))[:3]
        if r > 15 or g > 15 or b > 15:
            return False
    return True
