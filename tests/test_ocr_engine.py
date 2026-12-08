"""Unit tests for OCR CJK width-weighted bounding box splitting and 2.x/3.x normalization."""

from __future__ import annotations

import sys
import types

import pymupdf as fitz
from PIL import Image

from tests.fixtures.generate_fixtures import find_cjk_font_path
from zeroleak.ocr_engine import (
    OcrEngine,
    char_display_width,
    compute_substring_bbox,
    inverse_rotate_polygon,
    normalize_paddle_output,
)
from zeroleak.pdf_engine import image_px_to_pdf_pt, render_pdf_page_image


def test_char_display_width() -> None:
    assert char_display_width("林") == 1.0
    assert char_display_width("：") == 1.0
    assert char_display_width("A") == 0.55
    assert char_display_width("1") == 0.55
    assert char_display_width(":") == 0.55


def test_compute_substring_bbox_weighted_split() -> None:
    text = "姓名：林知秋"
    # Width weights: 姓(1)+名(1)+：(1)+林(1)+知(1)+秋(1) = 6.0
    # "林知秋" starts at 3.0/6.0 = 0.5, ends at 1.0
    polygon = [[100.0, 200.0], [400.0, 200.0], [400.0, 240.0], [100.0, 240.0]]
    bbox = compute_substring_bbox(text, polygon, start=3, end=6, pad_px=0.0)
    assert bbox == [250.0, 200.0, 400.0, 240.0]


def test_compute_substring_bbox_mixed_cjk_ascii_and_tilt() -> None:
    text = "手机号:13812345678"
    # Prefix "手机号:" has width 1+1+1+0.55 = 3.55
    # Digits "13812345678" has width 11*0.55 = 6.05 -> total = 9.60
    # Start fraction = 3.55 / 9.60 ~= 0.36979
    polygon = [[0.0, 10.0], [960.0, 20.0], [960.0, 60.0], [0.0, 50.0]]
    bbox = compute_substring_bbox(text, polygon, start=4, end=len(text), pad_px=2.0, image_size=(1000, 100))
    assert 350.0 <= bbox[0] <= 356.0
    assert bbox[1] >= 10.0
    assert bbox[2] == 962.0
    assert bbox[3] == 62.0


def test_normalize_paddle_output_v2_and_v3() -> None:
    poly = [[10.0, 20.0], [110.0, 20.0], [110.0, 50.0], [10.0, 50.0]]

    raw_v2 = [[[poly, ("姓名：林知秋", 0.98)]]]
    lines_v2 = normalize_paddle_output(raw_v2)
    assert len(lines_v2) == 1
    assert lines_v2[0].text == "姓名：林知秋"
    assert abs(lines_v2[0].score - 0.98) < 1e-6
    assert lines_v2[0].polygon == poly

    raw_v3 = [
        {
            "rec_texts": ["保单号：P20260888991234"],
            "rec_scores": [0.95],
            "rec_polys": [poly],
        }
    ]
    lines_v3 = normalize_paddle_output(raw_v3)
    assert len(lines_v3) == 1
    assert lines_v3[0].text == "保单号：P20260888991234"
    assert abs(lines_v3[0].score - 0.95) < 1e-6
    assert lines_v3[0].polygon == poly


def test_ocr_engine_disables_unwarping_and_enables_orientation(monkeypatch) -> None:
    captured_kwargs: dict[str, object] = {}

    class DummyPaddleOCR:
        def __init__(
            self,
            lang=None,
            use_doc_orientation_classify=None,
            use_doc_unwarping=None,
            use_textline_orientation=None,
            **kwargs,
        ) -> None:
            captured_kwargs.update(
                {
                    "lang": lang,
                    "use_doc_orientation_classify": use_doc_orientation_classify,
                    "use_doc_unwarping": use_doc_unwarping,
                    "use_textline_orientation": use_textline_orientation,
                    **kwargs,
                }
            )

    fake_mod = types.ModuleType("paddleocr")
    fake_mod.PaddleOCR = DummyPaddleOCR  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paddleocr", fake_mod)

    engine = OcrEngine(lang="ch")
    engine._ensure_loaded()

    assert captured_kwargs["use_doc_orientation_classify"] is True
    assert captured_kwargs["use_doc_unwarping"] is False
    assert captured_kwargs["use_textline_orientation"] is True


def test_inverse_rotate_polygon_all_angles() -> None:
    import numpy as np
    from paddlex.inference.pipelines.doc_preprocessor.pipeline import rotate_image

    w, h = 120, 80
    img = np.zeros((h, w, 3), dtype=np.uint8)
    # Draw a marker rectangle at original coords x=[20, 50], y=[10, 26]
    img[10:27, 20:51] = 255

    for angle in (0, 90, 180, 270):
        rot = rotate_image(img, angle)
        ys, xs = np.where(rot[:, :, 0] > 128)
        rot_poly = [
            [float(xs.min()), float(ys.min())],
            [float(xs.max()), float(ys.min())],
            [float(xs.max()), float(ys.max())],
            [float(xs.min()), float(ys.max())],
        ]
        inv_poly = inverse_rotate_polygon(rot_poly, angle, (w, h))
        ixs = [p[0] for p in inv_poly]
        iys = [p[1] for p in inv_poly]
        assert abs(min(ixs) - 20.0) <= 2.0
        assert abs(max(ixs) - 50.0) <= 2.0
        assert abs(min(iys) - 10.0) <= 2.0
        assert abs(max(iys) - 26.0) <= 2.0


def test_ocr_90deg_rotated_image_maps_bbox_to_original_coords() -> None:
    from PIL import ImageDraw, ImageFont

    font_path = find_cjk_font_path()
    upright = Image.new("RGB", (800, 400), color=(255, 255, 255))
    draw = ImageDraw.Draw(upright)
    font = ImageFont.truetype(font_path, 42) if font_path else ImageFont.load_default()
    draw.text((120, 140), "姓名:张三", fill=(10, 10, 10), font=font)
    gt_upright = draw.textbbox((120, 140), "姓名:张三", font=font)

    # Rotate 90° CCW (Image.ROTATE_90): upright (800x400) -> rotated (400x800)
    # Upright box (ux0, uy0, ux1, uy1) maps to rotated (uy0, 800-ux1, uy1, 800-ux0)
    rotated = upright.transpose(Image.Transpose.ROTATE_90)
    gt_rot = [gt_upright[1], 800 - gt_upright[2], gt_upright[3], 800 - gt_upright[0]]

    engine = OcrEngine(lang="ch")
    lines = engine.recognize_image(rotated)
    match_line = next((l for l in lines if "张三" in l.text), None)
    assert match_line is not None

    xs = [float(p[0]) for p in match_line.polygon]
    ys = [float(p[1]) for p in match_line.polygon]
    assert abs(min(xs) - gt_rot[0]) <= 15.0
    assert abs(min(ys) - gt_rot[1]) <= 15.0
    assert abs(max(xs) - gt_rot[2]) <= 15.0
    assert abs(max(ys) - gt_rot[3]) <= 15.0


def test_ocr_landscape_pdf_coordinate_accuracy() -> None:
    font_path = find_cjk_font_path()
    dpi = 200
    with fitz.open() as doc:
        page = doc.new_page(width=842, height=595)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
            fontname = "cjk"
        else:
            fontname = "china-s"
        page.draw_line((60, 40), (780, 40), color=(0, 0, 0), width=1.5)
        page.draw_rect((50, 150, 790, 540), color=(0.8, 0.4, 0.4), width=1.5)
        page.insert_text((430, 100), "测试医院心电图报告单", fontname=fontname, fontsize=18)
        page.insert_text((80, 140), "姓名:张三", fontname=fontname, fontsize=14)
        gt_rects = page.search_for("姓名:张三")
        assert gt_rects
        gt = gt_rects[0]
        page_rect = page.rect
        img = render_pdf_page_image(page, dpi=dpi)

    engine = OcrEngine(lang="ch")
    lines = engine.recognize_image(img)
    match_line = next((l for l in lines if "张三" in l.text), None)
    assert match_line is not None

    xs = [float(p[0]) for p in match_line.polygon]
    ys = [float(p[1]) for p in match_line.polygon]
    det_pt = image_px_to_pdf_pt([min(xs), min(ys), max(xs), max(ys)], page_rect, dpi)

    assert abs(det_pt[0] - gt.x0) <= 8.0
    assert abs(det_pt[1] - gt.y0) <= 8.0
    assert abs(det_pt[2] - gt.x1) <= 8.0
    assert abs(det_pt[3] - gt.y1) <= 8.0
