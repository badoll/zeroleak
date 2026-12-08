"""PaddleOCR 2.x/3.x compatible wrapper and CJK width-weighted bounding box splitter."""

from __future__ import annotations

import contextlib
import inspect
import io
import os
import unicodedata
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np
from PIL import Image

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")


@dataclass
class OcrLine:
    """Normalized OCR line containing text, confidence, and 4-point polygon."""

    text: str
    score: float
    polygon: list[list[float]]  # 4 points: [[x0,y0], [x1,y1], [x2,y2], [x3,y3]]


def char_display_width(ch: str) -> float:
    """Return display width weight: 1.0 for fullwidth/wide CJK, 0.55 for halfwidth."""
    return 1.0 if unicodedata.east_asian_width(ch) in ("W", "F") else 0.55


def compute_substring_bbox(
    text: str,
    polygon: Sequence[Sequence[float]],
    start: int,
    end: int,
    pad_px: float = 2.0,
    image_size: tuple[int, int] | None = None,
) -> list[float]:
    """Compute [x0, y0, x1, y1] for text[start:end] inside an OCR polygon."""
    if not text or start >= end or len(polygon) < 4:
        xs = [float(p[0]) for p in polygon]
        ys = [float(p[1]) for p in polygon]
        return [min(xs), min(ys), max(xs), max(ys)]

    start = max(0, min(start, len(text)))
    end = max(start, min(end, len(text)))

    cum_widths: list[float] = [0.0]
    total = 0.0
    for ch in text:
        total += char_display_width(ch)
        cum_widths.append(total)

    if total <= 0.0:
        f0, f1 = 0.0, 1.0
    else:
        f0 = cum_widths[start] / total
        f1 = cum_widths[end] / total

    p0 = (float(polygon[0][0]), float(polygon[0][1]))
    p1 = (float(polygon[1][0]), float(polygon[1][1]))
    p2 = (float(polygon[2][0]), float(polygon[2][1]))
    p3 = (float(polygon[3][0]), float(polygon[3][1]))

    def _lerp(a: tuple[float, float], b: tuple[float, float], t: float) -> tuple[float, float]:
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

    top_left = _lerp(p0, p1, f0)
    top_right = _lerp(p0, p1, f1)
    bot_left = _lerp(p3, p2, f0)
    bot_right = _lerp(p3, p2, f1)

    xs = [top_left[0], top_right[0], bot_left[0], bot_right[0]]
    ys = [top_left[1], top_right[1], bot_left[1], bot_right[1]]

    x0 = min(xs) - pad_px
    y0 = min(ys) - pad_px
    x1 = max(xs) + pad_px
    y1 = max(ys) + pad_px

    if image_size is not None:
        width, height = image_size
        x0 = max(0.0, min(x0, float(width)))
        y0 = max(0.0, min(y0, float(height)))
        x1 = max(x0, min(x1, float(width)))
        y1 = max(y0, min(y1, float(height)))

    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


def _poly_to_list(poly: Any) -> list[list[float]]:
    if hasattr(poly, "tolist"):
        poly = poly.tolist()
    return [[float(pt[0]), float(pt[1])] for pt in poly]


def inverse_rotate_polygon(
    polygon: Sequence[Sequence[float]],
    angle: int,
    orig_size: tuple[int, int],
) -> list[list[float]]:
    """Map polygon points from PaddleX doc_ori rotated coordinates back to original image pixels."""
    if not polygon:
        return []
    a = int(angle) % 360
    if a == 0 or angle < 0:
        return [[float(p[0]), float(p[1])] for p in polygon]

    w, h = float(orig_size[0]), float(orig_size[1])

    def _clamp(v: float, hi: float) -> float:
        return max(0.0, min(v, hi))

    mapped: list[list[float]] = []
    for pt in polygon:
        px, py = float(pt[0]), float(pt[1])
        if a == 90:
            nx, ny = _clamp(w - py, w), _clamp(px, h)
        elif a == 180:
            nx, ny = _clamp(w - px, w), _clamp(h - py, h)
        elif a == 270:
            nx, ny = _clamp(py, w), _clamp(h - px, h)
        else:
            nx, ny = _clamp(px, w), _clamp(py, h)
        mapped.append([round(nx, 2), round(ny, 2)])
    return mapped


def _extract_mapping(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        return obj
    # PaddleX OCRResult in PaddleOCR 3.x behaves like a mapping or has `.res` / `json`
    if hasattr(obj, "res") and isinstance(obj.res, dict):
        return obj.res
    if hasattr(obj, "keys") and callable(obj.keys):
        try:
            return {k: obj[k] for k in obj.keys()}
        except Exception:
            return None
    return None


def normalize_paddle_output(
    raw_output: Any,
    orig_size: tuple[int, int] | None = None,
) -> list[OcrLine]:
    """Normalize PaddleOCR 2.x and 3.x inference outputs into a flat list of OcrLine."""
    if not raw_output:
        return []

    lines: list[OcrLine] = []

    # Check if raw_output is PaddleOCR 3.x format: list of dict / OCRResult
    first = raw_output[0] if isinstance(raw_output, (list, tuple)) and raw_output else raw_output
    mapping = _extract_mapping(first)
    if mapping is not None and (
        "rec_texts" in mapping or "dt_polys" in mapping or "rec_polys" in mapping
    ):
        items = raw_output if isinstance(raw_output, (list, tuple)) else [raw_output]
        for item in items:
            m = _extract_mapping(item)
            if not m:
                continue
            doc_pre = _extract_mapping(m.get("doc_preprocessor_res"))
            doc_angle = 0
            if doc_pre is not None and doc_pre.get("angle") is not None:
                try:
                    doc_angle = int(doc_pre["angle"])
                except (TypeError, ValueError):
                    doc_angle = 0

            texts = m.get("rec_texts") or []
            polys = m.get("rec_polys")
            if polys is None:
                polys = m.get("dt_polys") or []
            scores = m.get("rec_scores") or [1.0] * len(texts)
            for idx, txt in enumerate(texts):
                if not txt or idx >= len(polys):
                    continue
                score = float(scores[idx]) if idx < len(scores) else 1.0
                poly = _poly_to_list(polys[idx])
                if orig_size is not None and (doc_angle % 360) in (90, 180, 270):
                    poly = inverse_rotate_polygon(poly, doc_angle, orig_size)
                lines.append(
                    OcrLine(
                        text=str(txt),
                        score=score,
                        polygon=poly,
                    )
                )
        return lines

    # PaddleOCR 2.x format: [ [ [poly, (text, score)], ... ] ] or [ [poly, (text, score)], ... ]
    def _consume_v2_entries(entries: Any) -> None:
        if not isinstance(entries, (list, tuple)):
            return
        for entry in entries:
            if not isinstance(entry, (list, tuple)):
                continue
            if (
                len(entry) >= 2
                and isinstance(entry[1], (list, tuple))
                and len(entry[1]) == 2
                and isinstance(entry[1][0], str)
            ):
                poly, rec = entry[0], entry[1]
                lines.append(
                    OcrLine(
                        text=rec[0],
                        score=float(rec[1]),
                        polygon=_poly_to_list(poly),
                    )
                )
            else:
                _consume_v2_entries(entry)

    _consume_v2_entries(raw_output)
    return lines


class OcrEngine:
    """Lazy-initialized PaddleOCR engine compatible with both 2.x and 3.x."""

    def __init__(self, lang: str = "ch") -> None:
        self.lang = lang
        self._ocr: Any = None
        self._is_v3: bool = False

    def _ensure_loaded(self) -> Any:
        if self._ocr is not None:
            return self._ocr

        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        with contextlib.redirect_stdout(io.StringIO()):
            from paddleocr import PaddleOCR  # type: ignore

            sig = inspect.signature(PaddleOCR.__init__)
            params = set(sig.parameters.keys())
            kwargs: dict[str, Any] = {"lang": self.lang}

            if "use_doc_orientation_classify" in params:
                kwargs["use_doc_orientation_classify"] = True
            if "use_doc_unwarping" in params:
                kwargs["use_doc_unwarping"] = False
            if "use_textline_orientation" in params:
                kwargs["use_textline_orientation"] = True
                self._is_v3 = True
            elif "use_angle_cls" in params:
                kwargs["use_angle_cls"] = True
                self._is_v3 = False

            if "show_log" in params:
                kwargs["show_log"] = False
            if "enable_mkldnn" in params and os.uname().machine == "arm64":
                kwargs["enable_mkldnn"] = False

            self._ocr = PaddleOCR(**kwargs)
        return self._ocr

    def warmup(self) -> None:
        """Download/verify local OCR models and run a tiny dummy inference."""
        self._ensure_loaded()
        dummy = Image.new("RGB", (64, 32), color=(255, 255, 255))
        self.recognize_image(dummy)

    def recognize_image(self, image: Image.Image) -> list[OcrLine]:
        """Run OCR on a PIL image and return normalized OcrLine entries."""
        ocr = self._ensure_loaded()
        rgb = image.convert("RGB")
        arr = np.array(rgb)

        with contextlib.redirect_stdout(io.StringIO()):
            if hasattr(ocr, "predict") and self._is_v3:
                raw = ocr.predict(arr)
            else:
                call_sig = inspect.signature(ocr.ocr)
                if "cls" in call_sig.parameters:
                    raw = ocr.ocr(arr, cls=True)
                else:
                    raw = ocr.ocr(arr)

        return normalize_paddle_output(raw, orig_size=rgb.size)

    def check_ready(self) -> dict[str, Any]:
        """Check PaddleOCR and PaddlePaddle availability for doctor."""
        try:
            import paddle  # type: ignore
            import paddleocr  # type: ignore

            paddle_ver = getattr(paddle, "__version__", "unknown")
            ocr_ver = getattr(paddleocr, "__version__", "unknown")
            self._ensure_loaded()
            return {
                "ready": True,
                "backend": f"paddleocr=={ocr_ver}, paddlepaddle=={paddle_ver}",
                "v3_api": self._is_v3,
            }
        except Exception as exc:  # pragma: no cover
            return {
                "ready": False,
                "backend": None,
                "error": str(exc),
            }
