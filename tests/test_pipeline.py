"""End-to-end pipeline, true-redaction verification, and CLI --json contract tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf as fitz
from typer.testing import CliRunner

from tests.fixtures.generate_fixtures import (
    SYNTHETIC_ADDRESS,
    SYNTHETIC_DOCTOR_1,
    SYNTHETIC_DOCTOR_2,
    SYNTHETIC_HOSPITAL,
    SYNTHETIC_INVALID_BARCODE,
    SYNTHETIC_MEDICAL_CARD,
    SYNTHETIC_PATIENT_NAME,
    SYNTHETIC_PHONE,
    SYNTHETIC_POLICY_NO,
    SYNTHETIC_VALID_ID,
    find_cjk_font_path,
    generate_sample_report,
    generate_sample_scan,
)
from zeroleak.cli import app
from zeroleak.models import RedactManifest
from zeroleak.pipeline import ZeroLeakPipeline


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_two_stage_mixed_pdf_true_redaction(tmp_path: Path) -> None:
    pdf_path = generate_sample_report(tmp_path / "sample_report.pdf")
    orig_hash = _sha256(pdf_path)

    out_dir = tmp_path / "stage1"
    pipeline = ZeroLeakPipeline()
    scan_res = pipeline.scan(pdf_path, output_dir=out_dir)

    assert Path(scan_res.preview_path).is_file()
    assert Path(scan_res.manifest_path).is_file()
    assert scan_res.page_count == 2
    assert scan_res.enabled_hits >= 5
    assert scan_res.skipped_hits >= 2  # Doctors / agent excluded by context

    # Manifest must NEVER contain raw PII plaintext
    manifest_raw = Path(scan_res.manifest_path).read_text(encoding="utf-8")
    for secret in (
        SYNTHETIC_PATIENT_NAME,
        SYNTHETIC_VALID_ID,
        SYNTHETIC_PHONE,
        SYNTHETIC_MEDICAL_CARD,
        SYNTHETIC_ADDRESS,
        SYNTHETIC_POLICY_NO,
    ):
        assert secret not in manifest_raw

    manifest = RedactManifest.model_validate_json(manifest_raw)
    assert any(h.channel == "native" and h.page == 1 and h.enabled for h in manifest.hits)
    assert any(h.channel == "ocr" and h.page == 2 and h.enabled for h in manifest.hits)

    # Toggle one non-critical item? No, leave defaults and verify apply redacts enabled only
    redacted_pdf = tmp_path / "sample_report.redacted.pdf"
    apply_res = pipeline.apply(pdf_path, scan_res.manifest_path, output_path=redacted_pdf)

    assert apply_res.status == "ok"
    assert apply_res.verification.passed is True
    assert apply_res.verification.leaked_terms == 0
    assert redacted_pdf.is_file()
    # Original must remain untouched
    assert _sha256(pdf_path) == orig_hash

    # Independent PyMuPDF verification of true text removal and preservation of non-PII/excluded items
    with fitz.open(redacted_pdf) as doc:
        p1_text = doc[0].get_text("text")
        p2_text = doc[1].get_text("text")

    for secret in (
        SYNTHETIC_PATIENT_NAME,
        SYNTHETIC_VALID_ID,
        SYNTHETIC_PHONE,
        SYNTHETIC_MEDICAL_CARD,
        SYNTHETIC_ADDRESS,
    ):
        assert secret not in p1_text

    # Preserved items on Page 1
    assert SYNTHETIC_HOSPITAL in p1_text
    assert SYNTHETIC_DOCTOR_1 in p1_text
    assert SYNTHETIC_DOCTOR_2 in p1_text
    assert SYNTHETIC_INVALID_BARCODE in p1_text

    # Page 2 must remain an image-only page with zero extractable text
    assert p2_text.strip() == ""


def test_one_step_redact_pdf_and_image(tmp_path: Path) -> None:
    pdf_path = generate_sample_report(tmp_path / "report.pdf")
    png_path = generate_sample_scan(tmp_path / "scan.png")
    pipeline = ZeroLeakPipeline()

    pdf_out = tmp_path / "report.redacted.pdf"
    pdf_res = pipeline.redact(pdf_path, output_path=pdf_out, keep_manifest=False)
    assert pdf_res.status == "ok"
    assert pdf_res.verification.passed is True
    assert pdf_res.verification.leaked_terms == 0
    assert pdf_res.manifest_path is None
    assert pdf_out.is_file()

    png_out = tmp_path / "scan.redacted.png"
    png_res = pipeline.redact(png_path, output_path=png_out, keep_manifest=False)
    assert png_res.status == "ok"
    assert png_res.applied_hits >= 3  # patient name, ID card, phone
    assert png_res.verification.passed is True
    assert png_res.verification.leaked_terms == 0
    assert png_out.is_file()


def test_cli_json_contracts(tmp_path: Path) -> None:
    runner = CliRunner()
    pdf_path = generate_sample_report(tmp_path / "cli_sample.pdf")

    res_doc = runner.invoke(app, ["doctor", "--json"])
    assert res_doc.exit_code == 0, res_doc.output
    doc_payload = json.loads(res_doc.stdout)
    assert doc_payload["status"] == "ok"
    assert doc_payload["redaction_selftest_passed"] is True

    out_dir = tmp_path / "cli_out"
    res_scan = runner.invoke(app, ["scan", str(pdf_path), "-o", str(out_dir), "--json"])
    assert res_scan.exit_code == 0, res_scan.output
    scan_payload = json.loads(res_scan.stdout)
    assert scan_payload["status"] == "ok"
    assert scan_payload["enabled_hits"] >= 5
    assert SYNTHETIC_VALID_ID not in res_scan.stdout
    assert SYNTHETIC_PATIENT_NAME not in res_scan.stdout

    redacted_out = tmp_path / "cli_redacted.pdf"
    res_apply = runner.invoke(
        app,
        [
            "apply",
            str(pdf_path),
            "-m",
            scan_payload["manifest_path"],
            "-o",
            str(redacted_out),
            "--json",
        ],
    )
    assert res_apply.exit_code == 0, res_apply.output
    apply_payload = json.loads(res_apply.stdout)
    assert apply_payload["status"] == "ok"
    assert apply_payload["verification"]["passed"] is True
    assert apply_payload["verification"]["leaked_terms"] == 0


def test_cli_scan_open_preview(tmp_path: Path, monkeypatch) -> None:
    opened_paths: list[Path] = []
    monkeypatch.setattr(
        "zeroleak.cli._open_file_locally",
        lambda path: opened_paths.append(path) or True,
    )

    runner = CliRunner()
    pdf_path = generate_sample_report(tmp_path / "preview_open.pdf")
    out_dir = tmp_path / "preview_out"

    res = runner.invoke(
        app,
        ["scan", str(pdf_path), "-o", str(out_dir), "--open-preview", "--json"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["status"] == "ok"
    assert payload["preview_opened"] is True
    assert len(opened_paths) == 1
    assert str(opened_paths[0]) == payload["preview_path"]


def test_native_pdf_spatial_positive_and_negative_layout(tmp_path: Path) -> None:
    pdf_path = tmp_path / "spatial_layout.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
            fontname = "cjk"
        else:
            fontname = "china-s"
        # Wide-gap positive subject field: label and rare/short name in separate PDF runs
        page.insert_text((56, 100), "姓名：", fontname=fontname, fontsize=12)
        page.insert_text((112, 100), "林知秋", fontname=fontname, fontsize=12)
        # Wide-gap negative examiner field: label and examiner name in separate PDF runs
        page.insert_text((210, 180), "检查者：", fontname=fontname, fontsize=11)
        page.insert_text((290, 180), SYNTHETIC_DOCTOR_1, fontname=fontname, fontsize=11)
        doc.save(pdf_path, deflate=True)

    pipeline = ZeroLeakPipeline()
    scan_res = pipeline.scan(pdf_path, output_dir=tmp_path / "out")

    patient_hits = [h for h in scan_res.hits if h.masked_text == "林*秋"]
    examiner_hits = [h for h in scan_res.hits if h.masked_text == "王*国"]

    assert len(patient_hits) == 1
    assert patient_hits[0].enabled is True

    assert len(examiner_hits) == 1
    assert examiner_hits[0].enabled is False
    assert examiner_hits[0].skip_reason == "context_excluded:检查者"


def test_mixed_native_and_embedded_image_pdf_redaction(tmp_path: Path) -> None:
    import io
    from PIL import Image, ImageDraw, ImageFont

    font_path = find_cjk_font_path()
    img = Image.new("RGB", (900, 360), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(font_path, 38) if font_path else ImageFont.load_default()
    draw.text((40, 40), "超声影像附件", fill=(10, 10, 10), font=font)
    draw.text((40, 120), f"姓名:{SYNTHETIC_PATIENT_NAME}", fill=(10, 10, 10), font=font)
    draw.text((40, 200), "诊疗号:MZ202500881", fill=(10, 10, 10), font=font)
    img_buf = io.BytesIO()
    img.save(img_buf, format="PNG")

    pdf_path = tmp_path / "mixed_page.pdf"
    with fitz.open() as doc:
        doc.set_metadata({"title": f"{SYNTHETIC_PATIENT_NAME}体检报告", "author": "测试医院"})
        page = doc.new_page(width=595, height=842)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
            fontname = "cjk"
        else:
            fontname = "china-s"
        page.insert_text((56, 70), f"{SYNTHETIC_HOSPITAL} 个人健康体检报告页眉", fontname=fontname, fontsize=12)
        page.insert_text((56, 100), f"身份证号：{SYNTHETIC_VALID_ID}", fontname=fontname, fontsize=12)
        page.insert_image(fitz.Rect(56, 140, 506, 320), stream=img_buf.getvalue())
        doc.save(pdf_path, deflate=True)

    pipeline = ZeroLeakPipeline()
    out_dir = tmp_path / "mixed_out"
    scan_res = pipeline.scan(pdf_path, output_dir=out_dir)

    assert any(h.channel == "native" and h.entity_type == "CN_ID_CARD" and h.enabled for h in scan_res.hits)
    assert any(h.channel == "ocr" and h.masked_text == "林*秋" and h.enabled for h in scan_res.hits)
    assert any(h.channel == "ocr" and h.entity_type == "CN_MEDICAL_CARD" and h.enabled for h in scan_res.hits)

    redacted_pdf = tmp_path / "mixed_page.redacted.pdf"
    apply_res = pipeline.apply(pdf_path, scan_res.manifest_path, output_path=redacted_pdf)
    assert apply_res.status == "ok"
    assert apply_res.verification.passed is True
    assert apply_res.verification.leaked_terms == 0

    with fitz.open(redacted_pdf) as out_doc:
        assert not (out_doc.metadata.get("title") or "").strip()
        assert not (out_doc.metadata.get("author") or "").strip()
        page_text = out_doc[0].get_text("text")
        assert SYNTHETIC_HOSPITAL in page_text
        assert SYNTHETIC_VALID_ID not in page_text


def test_document_subject_propagation_and_staff_consistency(tmp_path: Path) -> None:
    pdf_path = tmp_path / "multi_page_prop.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        for pno in range(2):
            page = doc.new_page(width=595, height=842)
            if font_path:
                page.insert_font(fontname="cjk", fontfile=font_path)
                fontname = "cjk"
            else:
                fontname = "china-s"
            if pno == 0:
                page.insert_text((56, 80), "姓名：沈墨", fontname=fontname, fontsize=12)
                page.insert_text((56, 105), "诊疗号：MZ202500881", fontname=fontname, fontsize=12)
                page.insert_text((56, 130), f"审核医生：{SYNTHETIC_DOCTOR_1}", fontname=fontname, fontsize=12)
            else:
                # Bare occurrences where Pass-1 NER/regex miss both subject name & ID, while NER flags staff
                page.insert_text((56, 80), "超声页眉 MZ202500881 沈墨", fontname=fontname, fontsize=12)
                page.insert_text((56, 120), f"附页备注：{SYNTHETIC_DOCTOR_1}", fontname=fontname, fontsize=12)
        doc.save(pdf_path, deflate=True)

    pipeline = ZeroLeakPipeline()
    scan_res = pipeline.scan(pdf_path, output_dir=tmp_path / "prop_out")

    p2_patient = [h for h in scan_res.hits if h.page == 2 and h.masked_text == "沈*"]
    p2_med_id = [h for h in scan_res.hits if h.page == 2 and h.entity_type == "CN_MEDICAL_CARD"]
    p2_doctor = [h for h in scan_res.hits if h.page == 2 and h.masked_text == "王*国"]

    assert len(p2_patient) == 1
    assert p2_patient[0].enabled is True
    assert p2_patient[0].source == "DocumentSubjectPropagator"

    assert len(p2_med_id) == 1
    assert p2_med_id[0].enabled is True
    assert p2_med_id[0].source == "DocumentSubjectPropagator"

    assert len(p2_doctor) == 1
    assert p2_doctor[0].enabled is False
    assert p2_doctor[0].skip_reason == "doc_consistent_staff"


def test_exif_rotated_photo_redaction(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    font_path = find_cjk_font_path()
    upright = Image.new("RGB", (1000, 600), color=(255, 255, 255))
    draw = ImageDraw.Draw(upright)
    font = ImageFont.truetype(font_path, 42) if font_path else ImageFont.load_default()
    draw.text((80, 100), f"姓名：{SYNTHETIC_PATIENT_NAME}", fill=(10, 10, 10), font=font)
    draw.text((80, 200), f"手机号：{SYNTHETIC_PHONE}", fill=(10, 10, 10), font=font)

    # Store pixels rotated 90° CCW with EXIF Orientation=6 (90° CW to restore upright)
    stored = upright.transpose(Image.Transpose.ROTATE_90)
    exif = stored.getexif()
    exif[0x0112] = 6
    jpg_path = tmp_path / "exif_photo.jpg"
    stored.save(jpg_path, format="JPEG", exif=exif.tobytes(), quality=95)

    pipeline = ZeroLeakPipeline()
    out_png = tmp_path / "exif_photo.redacted.png"
    res = pipeline.redact(jpg_path, output_path=out_png, keep_manifest=False)
    assert res.status == "ok"
    assert res.applied_hits >= 2
    assert res.verification.passed is True
    assert res.verification.leaked_terms == 0


def test_ocr_verification_catches_misaligned_redaction_box(tmp_path: Path) -> None:
    from tests.fixtures.generate_fixtures import generate_sample_scan

    png_path = generate_sample_scan(tmp_path / "misaligned.png")
    pipeline = ZeroLeakPipeline()
    scan_res = pipeline.scan(png_path, output_dir=tmp_path / "mis_out")

    manifest_path = Path(scan_res.manifest_path)
    manifest = RedactManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    # Tamper all enabled hit boxes to cover blank top-right whitespace instead of real PII
    for h in manifest.hits:
        if h.enabled:
            h.rects = [[1200.0, 10.0, 1380.0, 50.0]]
    manifest_path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    apply_res = pipeline.apply(png_path, manifest_path, output_path=tmp_path / "misaligned.redacted.png")
    assert apply_res.status == "failed"
    assert apply_res.verification.passed is False
    assert apply_res.verification.leaked_terms >= 1


def test_compound_staff_labels_and_blank_signatures_never_propagate(tmp_path: Path) -> None:
    pdf_path = tmp_path / "staff_labels.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        p1 = doc.new_page(width=595, height=842)
        if font_path:
            p1.insert_font(fontname="cjk", fontfile=font_path)
            fontname = "cjk"
        else:
            fontname = "china-s"

        p1.insert_text((56, 80), f"姓名：{SYNTHETIC_PATIENT_NAME}", fontname=fontname, fontsize=12)
        p1.insert_text((56, 140), "记录员：陈雪", fontname=fontname, fontsize=11)
        p1.insert_text((210, 140), "医生姓名：", fontname=fontname, fontsize=11)
        p1.insert_text((360, 140), "审核医生：", fontname=fontname, fontsize=11)

        p2 = doc.new_page(width=595, height=842)
        if font_path:
            p2.insert_font(fontname="cjk", fontfile=font_path)
        p2.insert_text((56, 80), f"检查医生：{SYNTHETIC_DOCTOR_1}", fontname=fontname, fontsize=11)
        p2.insert_text((260, 80), "审核医生：", fontname=fontname, fontsize=11)
        p2.insert_text((330, 80), "孙晓晴", fontname=fontname, fontsize=11)
        doc.save(pdf_path, deflate=True)

    pipeline = ZeroLeakPipeline()
    scan_res = pipeline.scan(pdf_path, output_dir=tmp_path / "staff_out")

    assert not any(h.masked_text == "审**生" for h in scan_res.hits)
    assert not any(h.masked_text == "医**名" for h in scan_res.hits)

    rec_hits = [h for h in scan_res.hits if h.masked_text == "陈*"]
    assert len(rec_hits) == 1
    assert rec_hits[0].enabled is False
    assert rec_hits[0].skip_reason == "context_excluded:记录员"

    p2_doc = [h for h in scan_res.hits if h.page == 2 and h.masked_text == "孙*晴"]
    if p2_doc:
        assert all(not h.enabled for h in p2_doc)
