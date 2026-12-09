"""Dual-channel PDF and image redaction engine (PyMuPDF vector redaction + Pillow pixel masking)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

from zeroleak.analyzer import is_label_fragment
from zeroleak.models import EntityHit


@dataclass
class EmbeddedImageRegion:
    """An embedded raster image region found on a native PDF page."""

    xref: int
    rect: fitz.Rect
    image: Image.Image
    is_clip_render: bool = False


def load_normalized_image(path: Path, mode: str = "RGB") -> Image.Image:
    """Open an image file, apply EXIF orientation transpose, and convert to `mode`."""
    with Image.open(path) as img:
        transposed = ImageOps.exif_transpose(img)
        return transposed.convert(mode)


def is_native_page(page: fitz.Page, min_chars: int = 20) -> bool:
    """Return True if a PDF page has an extractable native text layer."""
    return len(page.get_text("text").strip()) >= min_chars


def extract_native_page_text_and_bboxes(
    page: fitz.Page,
    extra_label_keywords: Iterable[str] = (),
    *,
    known_labels: Iterable[str] | None = None,
    staff_role_patterns: Iterable[str] | None = None,
    positive_subject_labels: Iterable[str] | None = None,
) -> tuple[str, list[tuple[float, float, float, float] | None]]:
    """Extract page text and a 1-to-1 aligned per-character bounding box list with 2D label merging."""
    raw = page.get_text("rawdict")
    extra_kws = tuple(extra_label_keywords)

    @dataclass
    class _RawLineRec:
        chars: list[str]
        bboxes: list[tuple[float, float, float, float] | None]
        text: str
        rect: list[float]
        consumed: bool = False

    records: list[_RawLineRec] = []
    blocks = raw.get("blocks", [])
    for block in blocks:
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            l_chars: list[str] = []
            l_bboxes: list[tuple[float, float, float, float] | None] = []
            xs0: list[float] = []
            ys0: list[float] = []
            xs1: list[float] = []
            ys1: list[float] = []

            for span in line.get("spans", []):
                span_chars = span.get("chars")
                if span_chars:
                    for ch_info in span_chars:
                        ch = ch_info.get("c", "")
                        if not ch:
                            continue
                        bbox = ch_info.get("bbox")
                        l_chars.append(ch)
                        if bbox and len(bbox) == 4:
                            b_tuple = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
                            l_bboxes.append(b_tuple)
                            xs0.append(b_tuple[0])
                            ys0.append(b_tuple[1])
                            xs1.append(b_tuple[2])
                            ys1.append(b_tuple[3])
                        else:
                            l_bboxes.append(None)
                else:
                    span_text = span.get("text", "")
                    sb = span.get("bbox")
                    if span_text:
                        n = len(span_text)
                        for idx, ch in enumerate(span_text):
                            l_chars.append(ch)
                            if sb and len(sb) == 4 and n > 0:
                                w = (float(sb[2]) - float(sb[0])) / n
                                x0 = float(sb[0]) + idx * w
                                b_tuple = (x0, float(sb[1]), x0 + w, float(sb[3]))
                                l_bboxes.append(b_tuple)
                                xs0.append(b_tuple[0])
                                ys0.append(b_tuple[1])
                                xs1.append(b_tuple[2])
                                ys1.append(b_tuple[3])
                            else:
                                l_bboxes.append(None)

            if not l_chars:
                continue
            line_text = "".join(l_chars)
            lb = line.get("bbox")
            if xs0:
                rect = [min(xs0), min(ys0), max(xs1), max(ys1)]
            elif lb and len(lb) == 4:
                rect = [float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])]
            else:
                rect = [0.0, 0.0, 0.0, 0.0]

            records.append(_RawLineRec(chars=l_chars, bboxes=l_bboxes, text=line_text, rect=rect))

    # Safe 2D same-row label -> value merging so split columns join logically
    for idx, rec in enumerate(records):
        if rec.consumed or not rec.text.strip():
            continue
        if not is_label_fragment(
            rec.text,
            extra_kws,
            known_labels=known_labels,
            staff_role_patterns=staff_role_patterns,
            positive_subject_labels=positive_subject_labels,
        ):
            continue
        rx0, ry0, rx1, ry1 = rec.rect
        if rx1 <= rx0 and ry1 <= ry0:
            continue
        rcy = (ry0 + ry1) / 2.0
        rh = max(ry1 - ry0, 4.0)

        best_j: int | None = None
        best_x0 = float("inf")
        for j, cand in enumerate(records):
            if j == idx or cand.consumed or not cand.text.strip():
                continue
            if is_label_fragment(
                cand.text,
                extra_kws,
                known_labels=known_labels,
                staff_role_patterns=staff_role_patterns,
                positive_subject_labels=positive_subject_labels,
            ):
                continue
            cx0, cy0, cx1, cy1 = cand.rect
            if cx1 <= cx0 and cy1 <= cy0:
                continue
            ccy = (cy0 + cy1) / 2.0
            ch = max(cy1 - cy0, 4.0)
            row_h = max(rh, ch)
            if abs(ccy - rcy) > row_h * 0.65:
                continue
            if cx0 >= rx1 - 2.0 and (cx0 - rx1) <= row_h * 6.5:
                if cx0 < best_x0:
                    best_x0 = cx0
                    best_j = j

        if best_j is not None:
            partner = records[best_j]
            rec.chars.append(" ")
            rec.bboxes.append(None)
            rec.chars.extend(partner.chars)
            rec.bboxes.extend(partner.bboxes)
            rec.text = "".join(rec.chars)
            rec.rect = [
                min(rec.rect[0], partner.rect[0]),
                min(rec.rect[1], partner.rect[1]),
                max(rec.rect[2], partner.rect[2]),
                max(rec.rect[3], partner.rect[3]),
            ]
            partner.consumed = True

    chars_out: list[str] = []
    bboxes_out: list[tuple[float, float, float, float] | None] = []
    for rec in records:
        if rec.consumed:
            continue
        chars_out.extend(rec.chars)
        bboxes_out.extend(rec.bboxes)
        chars_out.append("\n")
        bboxes_out.append(None)

    return "".join(chars_out), bboxes_out


def extract_native_page_lines(page: fitz.Page) -> list[tuple[str, list[float]]]:
    """Extract non-empty text lines and their [x0, y0, x1, y1] PDF point boxes."""
    raw = page.get_text("rawdict")
    lines_out: list[tuple[str, list[float]]] = []

    for block in raw.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            parts: list[str] = []
            xs0: list[float] = []
            ys0: list[float] = []
            xs1: list[float] = []
            ys1: list[float] = []
            for span in line.get("spans", []):
                span_chars = span.get("chars")
                if span_chars:
                    for ch_info in span_chars:
                        ch = ch_info.get("c", "")
                        if ch:
                            parts.append(ch)
                        bbox = ch_info.get("bbox")
                        if bbox and len(bbox) == 4:
                            xs0.append(float(bbox[0]))
                            ys0.append(float(bbox[1]))
                            xs1.append(float(bbox[2]))
                            ys1.append(float(bbox[3]))
                else:
                    span_text = span.get("text", "")
                    if span_text:
                        parts.append(span_text)
                    sb = span.get("bbox")
                    if sb and len(sb) == 4:
                        xs0.append(float(sb[0]))
                        ys0.append(float(sb[1]))
                        xs1.append(float(sb[2]))
                        ys1.append(float(sb[3]))

            text = "".join(parts).strip()
            if not text:
                continue
            lb = line.get("bbox")
            if xs0:
                rect = [round(min(xs0), 2), round(min(ys0), 2), round(max(xs1), 2), round(max(ys1), 2)]
            elif lb and len(lb) == 4:
                rect = [round(float(lb[0]), 2), round(float(lb[1]), 2), round(float(lb[2]), 2), round(float(lb[3]), 2)]
            else:
                continue
            lines_out.append((text, rect))

    return lines_out


def span_to_rects(
    start: int,
    end: int,
    char_bboxes: list[tuple[float, float, float, float] | None],
    page: fitz.Page,
    fallback_text: str,
    pad_pt: float = 0.5,
) -> list[list[float]]:
    """Convert a character slice [start:end] into merged per-line PDF point rectangles."""
    slice_boxes = char_bboxes[start:end]
    valid_groups: list[list[tuple[float, float, float, float]]] = []
    current_group: list[tuple[float, float, float, float]] = []

    for box in slice_boxes:
        if box is None:
            if current_group:
                valid_groups.append(current_group)
                current_group = []
            continue
        if current_group:
            prev = current_group[-1]
            prev_cy = (prev[1] + prev[3]) / 2.0
            cur_cy = (box[1] + box[3]) / 2.0
            line_h = max(prev[3] - prev[1], box[3] - box[1], 4.0)
            if abs(cur_cy - prev_cy) > line_h * 0.75:
                valid_groups.append(current_group)
                current_group = []
        current_group.append(box)

    if current_group:
        valid_groups.append(current_group)

    rects: list[list[float]] = []
    for grp in valid_groups:
        x0 = min(b[0] for b in grp) - pad_pt
        y0 = min(b[1] for b in grp) - pad_pt
        x1 = max(b[2] for b in grp) + pad_pt
        y1 = max(b[3] for b in grp) + pad_pt
        if x1 > x0 and y1 > y0:
            rects.append([round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)])

    if not rects and fallback_text.strip():
        for r in page.search_for(fallback_text.strip()):
            rects.append(
                [
                    round(r.x0 - pad_pt, 2),
                    round(r.y0 - pad_pt, 2),
                    round(r.x1 + pad_pt, 2),
                    round(r.y1 + pad_pt, 2),
                ]
            )

    return rects


def render_pdf_page_image(page: fitz.Page, dpi: int = 200) -> Image.Image:
    """Render a PDF page into an RGB Pillow image at the given DPI."""
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def render_pdf_clip_image(page: fitz.Page, clip: fitz.Rect, dpi: int = 200) -> Image.Image:
    """Render a specific clipped PDF rectangle into an RGB Pillow image."""
    pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def image_box_to_rect(
    px_rect: list[float],
    img_size: tuple[int, int],
    target_rect: fitz.Rect,
) -> list[float]:
    """Map an image pixel box [x0, y0, x1, y1] linearly onto a PDF target rectangle."""
    w = max(float(img_size[0]), 1.0)
    h = max(float(img_size[1]), 1.0)
    sx = target_rect.width / w
    sy = target_rect.height / h
    return [
        round(target_rect.x0 + px_rect[0] * sx, 2),
        round(target_rect.y0 + px_rect[1] * sy, 2),
        round(target_rect.x0 + px_rect[2] * sx, 2),
        round(target_rect.y0 + px_rect[3] * sy, 2),
    ]


def _rect_iou(a: fitz.Rect, b: fitz.Rect) -> float:
    inter = a & b
    if inter.is_empty:
        return 0.0
    inter_area = inter.get_area()
    union_area = a.get_area() + b.get_area() - inter_area
    return inter_area / union_area if union_area > 0 else 0.0


def extract_embedded_images(
    doc: fitz.Document,
    page: fitz.Page,
    dpi: int = 200,
    min_width_pt: float = 120.0,
    min_height_pt: float = 60.0,
) -> list[EmbeddedImageRegion]:
    """Extract substantial non-uniform embedded images on a native PDF page for OCR."""
    regions: list[EmbeddedImageRegion] = []
    seen_rects: list[fitz.Rect] = []
    page_rect = page.rect

    for img_info in page.get_images(full=True):
        xref = int(img_info[0])
        try:
            placements = page.get_image_rects(xref, transform=True)
        except Exception:
            continue

        for item in placements:
            if isinstance(item, tuple) and len(item) == 2:
                raw_rect, matrix = item
            else:
                raw_rect, matrix = item, fitz.Identity

            clipped = fitz.Rect(raw_rect) & page_rect
            if clipped.is_empty or clipped.width < min_width_pt or clipped.height < min_height_pt:
                continue
            if any(_rect_iou(clipped, prev) > 0.85 for prev in seen_rects):
                continue

            is_upright = (
                abs(float(matrix.b)) <= 1e-3
                and abs(float(matrix.c)) <= 1e-3
                and float(matrix.a) > 0
                and float(matrix.d) > 0
                and fitz.Rect(raw_rect) == clipped
            )

            img: Image.Image | None = None
            is_clip_render = False
            if is_upright:
                try:
                    extracted = doc.extract_image(xref)
                    raw_bytes = extracted.get("image") if extracted else None
                    if raw_bytes:
                        with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                            img = pil_img.convert("RGB")
                except Exception:
                    img = None

            if img is None:
                img = render_pdf_clip_image(page, clipped, dpi=dpi)
                is_clip_render = True

            # Skip uniform/blank decorative shading images
            if ImageStat.Stat(img.convert("L")).stddev[0] < 3.0:
                continue

            seen_rects.append(clipped)
            regions.append(
                EmbeddedImageRegion(
                    xref=xref,
                    rect=clipped,
                    image=img,
                    is_clip_render=is_clip_render,
                )
            )

    return regions


def pdf_pt_to_image_px(
    rect: list[float],
    page_rect: fitz.Rect,
    dpi: int,
) -> tuple[int, int, int, int]:
    """Convert PDF point rect to pixel box for a page rendered at `dpi`."""
    scale = dpi / 72.0
    x0 = int(round((rect[0] - page_rect.x0) * scale))
    y0 = int(round((rect[1] - page_rect.y0) * scale))
    x1 = int(round((rect[2] - page_rect.x0) * scale))
    y1 = int(round((rect[3] - page_rect.y0) * scale))
    return (x0, y0, x1, y1)


def image_px_to_pdf_pt(
    rect: list[float],
    page_rect: fitz.Rect,
    dpi: int,
) -> list[float]:
    """Convert pixel box on a rendered page image back to PDF points."""
    scale = 72.0 / dpi
    return [
        round(page_rect.x0 + rect[0] * scale, 2),
        round(page_rect.y0 + rect[1] * scale, 2),
        round(page_rect.x0 + rect[2] * scale, 2),
        round(page_rect.y0 + rect[3] * scale, 2),
    ]


def create_pdf_preview(
    input_path: Path,
    hits: Iterable[EntityHit],
    output_path: Path,
) -> None:
    """Create a preview PDF with semi-transparent yellow highlights and hit ID badges."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    hits_by_page: dict[int, list[EntityHit]] = {}
    for hit in hits:
        hits_by_page.setdefault(hit.page, []).append(hit)

    with fitz.open(input_path) as doc:
        for page_num, page_hits in hits_by_page.items():
            if not (1 <= page_num <= len(doc)):
                continue
            page = doc[page_num - 1]
            for hit in page_hits:
                if hit.enabled:
                    stroke = (0.85, 0.65, 0.0)
                    fill = (1.0, 0.92, 0.23)
                    opacity = 0.45
                    label = f"#{hit.id}"
                else:
                    stroke = (0.45, 0.45, 0.45)
                    fill = (0.72, 0.72, 0.72)
                    opacity = 0.35
                    label = f"#{hit.id}(skip)"

                for idx, raw_rect in enumerate(hit.rects):
                    rect = fitz.Rect(raw_rect)
                    page.draw_rect(
                        rect,
                        color=stroke,
                        fill=fill,
                        fill_opacity=opacity,
                        width=0.9,
                    )
                    if idx == 0:
                        label_pt = fitz.Point(rect.x0, max(9.0, rect.y0 - 2.0))
                        page.insert_text(
                            label_pt,
                            label,
                            fontsize=7,
                            color=(0.1, 0.1, 0.1),
                        )

        doc.save(output_path, deflate=True)


def create_image_preview(
    input_path: Path,
    hits: Iterable[EntityHit],
    output_path: Path,
) -> None:
    """Create a preview PNG image with semi-transparent highlights and hit ID badges."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    base = load_normalized_image(input_path, mode="RGBA")

    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = ImageFont.load_default()

    for hit in hits:
        if hit.enabled:
            fill = (255, 235, 59, 115)
            outline = (210, 150, 0, 255)
            label = f"#{hit.id}"
        else:
            fill = (160, 160, 160, 95)
            outline = (110, 110, 110, 255)
            label = f"#{hit.id}(skip)"

        for idx, r in enumerate(hit.rects):
            box = [int(round(r[0])), int(round(r[1])), int(round(r[2])), int(round(r[3]))]
            draw.rectangle(box, fill=fill, outline=outline, width=2)
            if idx == 0:
                tx = box[0]
                ty = max(0, box[1] - 14)
                draw.rectangle([tx, ty, tx + len(label) * 7 + 4, ty + 13], fill=(255, 255, 255, 220))
                draw.text((tx + 2, ty + 1), label, fill=(20, 20, 20, 255), font=font)

    combined = Image.alpha_composite(base, overlay).convert("RGB")
    combined.save(output_path, format="PNG")


def redact_pdf(
    input_path: Path,
    hits: Iterable[EntityHit],
    output_path: Path,
    ocr_dpi: int = 200,
    native_text_min_chars: int = 20,
) -> None:
    """Apply physical true redaction to a PDF (vector/pixel redaction on native/mixed pages, raster wipe on OCR pages)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    enabled_by_page: dict[int, list[EntityHit]] = {}
    for hit in hits:
        if hit.enabled:
            enabled_by_page.setdefault(hit.page, []).append(hit)

    with fitz.open(input_path) as doc:
        # Iterate from last page to first so page replacement does not shift earlier indices
        for pno in range(len(doc) - 1, -1, -1):
            page_num = pno + 1
            page_hits = enabled_by_page.get(page_num, [])
            if not page_hits:
                continue

            page = doc[pno]
            page_is_native = is_native_page(page, min_chars=native_text_min_chars)
            has_ocr_hit = any(h.channel == "ocr" for h in page_hits)
            has_native_hit = any(h.channel == "native" for h in page_hits)

            if has_native_hit:
                for hit in page_hits:
                    if hit.channel != "native":
                        continue
                    for r in hit.rects:
                        page.add_redact_annot(fitz.Rect(r), fill=(0, 0, 0))
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)

            if has_ocr_hit:
                if page_is_native:
                    # Mixed page: scrub embedded image pixels in place while keeping native vector text intact
                    for hit in page_hits:
                        if hit.channel != "ocr":
                            continue
                        for r in hit.rects:
                            page.add_redact_annot(fitz.Rect(r), fill=(0, 0, 0))
                    page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
                else:
                    dpi = next((h.dpi for h in page_hits if h.channel == "ocr" and h.dpi), ocr_dpi)
                    page_rect = page.rect
                    img = render_pdf_page_image(page, dpi=dpi)
                    draw = ImageDraw.Draw(img)
                    for hit in page_hits:
                        if hit.channel != "ocr":
                            continue
                        for r in hit.rects:
                            if hit.coord_space == "pdf_pt":
                                px_box = pdf_pt_to_image_px(r, page_rect, dpi)
                            else:
                                px_box = (
                                    int(round(r[0])),
                                    int(round(r[1])),
                                    int(round(r[2])),
                                    int(round(r[3])),
                                )
                            draw.rectangle(px_box, fill=(0, 0, 0))

                    buf = io.BytesIO()
                    img.save(buf, format="PNG")
                    png_bytes = buf.getvalue()

                    # Replace original page with clean lossless image page so unredacted scan stream is gone
                    new_page = doc.new_page(pno=pno, width=page_rect.width, height=page_rect.height)
                    new_page.insert_image(new_page.rect, stream=png_bytes)
                    doc.delete_page(pno + 1)

        doc.set_metadata({})
        try:
            doc.del_xml_metadata()
        except Exception:
            pass
        doc.save(output_path, garbage=4, deflate=True, clean=True)


def redact_image(
    input_path: Path,
    hits: Iterable[EntityHit],
    output_path: Path,
) -> None:
    """Apply pixel-level black rectangle redaction to an image and save as lossless PNG."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out_img = load_normalized_image(input_path, mode="RGB")

    draw = ImageDraw.Draw(out_img)
    for hit in hits:
        if not hit.enabled:
            continue
        for r in hit.rects:
            box = (
                int(round(r[0])),
                int(round(r[1])),
                int(round(r[2])),
                int(round(r[3])),
            )
            draw.rectangle(box, fill=(0, 0, 0))

    out_img.save(output_path, format="PNG")


def run_redaction_selftest() -> bool:
    """Run an in-memory PyMuPDF true-redaction round-trip test for `doctor`."""
    secret = "SECRET_110105199003076414"
    keep = "KEEP_HOSPITAL"

    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), f"{keep}\n{secret}", fontsize=12)
        rects = page.search_for(secret)
        if not rects:
            return False
        for r in rects:
            page.add_redact_annot(r, fill=(0, 0, 0))
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
        pdf_bytes = doc.tobytes(garbage=4, deflate=True)

    with fitz.open(stream=pdf_bytes, filetype="pdf") as reloaded:
        extracted = reloaded[0].get_text("text")
        return (secret not in extracted) and (keep in extracted)
