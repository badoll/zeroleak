"""Generate synthetic Chinese medical/insurance test fixtures (no real PII)."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

FIXTURES_DIR = Path(__file__).resolve().parent

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_MAP = "10X98765432"


def make_valid_id(prefix17: str = "11010519900307641") -> str:
    """Compute valid 18-digit GB 11643-1999 ID card number from 17-digit prefix."""
    assert len(prefix17) == 17 and prefix17.isdigit()
    checksum = sum(int(prefix17[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11
    return prefix17 + _ID_CHECK_MAP[checksum]


SYNTHETIC_PATIENT_NAME = "林知秋"
SYNTHETIC_VALID_ID = make_valid_id("11010519900307641")  # 110105199003076419
SYNTHETIC_INVALID_BARCODE = "110105199003076414"  # Invalid check digit
SYNTHETIC_PHONE = "13812345678"
SYNTHETIC_MEDICAL_CARD = "YB2024009876"
SYNTHETIC_ADDRESS = "北京市朝阳区建国路88号院3号楼1201室"
SYNTHETIC_POLICY_NO = "P20260888991234"
SYNTHETIC_DOCTOR_1 = "王建国"
SYNTHETIC_DOCTOR_2 = "李梅"
SYNTHETIC_AGENT_NAME = "赵明"
SYNTHETIC_HOSPITAL = "北京协和医院"
SYNTHETIC_INSURER = "中国平安人寿保险"


def find_cjk_font_path() -> str | None:
    """Find an installed CJK-capable font file on macOS or Linux."""
    candidates = [
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Songti.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def _render_scanned_page_image(lines: list[str], size: tuple[int, int] = (1654, 2339)) -> Image.Image:
    font_path = find_cjk_font_path()
    img = Image.new("RGB", size, color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    if font_path:
        title_font = ImageFont.truetype(font_path, 44)
        body_font = ImageFont.truetype(font_path, 36)
    else:  # pragma: no cover
        title_font = ImageFont.load_default()
        body_font = ImageFont.load_default()

    y = 140
    for idx, line in enumerate(lines):
        if not line:
            y += 42
            continue
        font = title_font if idx == 0 else body_font
        draw.text((120, y), line, fill=(20, 20, 20), font=font)
        y += 88 if idx == 0 else 76
    return img


def generate_sample_report(output_path: Path | None = None) -> Path:
    """Generate 2-page mixed PDF (Page 1: native vector text, Page 2: 200 DPI scanned image)."""
    out = output_path or (FIXTURES_DIR / "sample_report.pdf")
    out.parent.mkdir(parents=True, exist_ok=True)
    font_path = find_cjk_font_path()

    page1_lines = [
        f"{SYNTHETIC_HOSPITAL} 个人健康体检报告",
        "",
        f"姓名：{SYNTHETIC_PATIENT_NAME}",
        f"身份证号：{SYNTHETIC_VALID_ID}",
        f"样本条码：{SYNTHETIC_INVALID_BARCODE}",
        f"手机号：{SYNTHETIC_PHONE}",
        f"医保卡号：{SYNTHETIC_MEDICAL_CARD}",
        f"家庭住址：{SYNTHETIC_ADDRESS}",
        "",
        "检查项目：血常规、肝功能、胸部CT — 结果：未见异常（阴性）",
        f"主检医师：{SYNTHETIC_DOCTOR_1}",
        f"审核医生：{SYNTHETIC_DOCTOR_2}",
    ]

    page2_lines = [
        f"{SYNTHETIC_INSURER} 电子保单摘要",
        "",
        f"被保险人：{SYNTHETIC_PATIENT_NAME}",
        f"保单号：{SYNTHETIC_POLICY_NO}",
        f"联系电话：{SYNTHETIC_PHONE}",
        f"经办人：{SYNTHETIC_AGENT_NAME}",
    ]

    with fitz.open() as doc:
        # Page 1: native vector text
        p1 = doc.new_page(width=595, height=842)
        if font_path:
            p1.insert_font(fontname="cjk", fontfile=font_path)
            fontname = "cjk"
        else:
            fontname = "china-s"

        y = 72
        for idx, line in enumerate(page1_lines):
            if not line:
                y += 18
                continue
            fontsize = 16 if idx == 0 else 12
            p1.insert_text((56, y), line, fontname=fontname, fontsize=fontsize, color=(0.1, 0.1, 0.1))
            y += 32 if idx == 0 else 26

        # Page 2: embedded 200 DPI scanned image (A4 at 200 DPI = 1654 x 2339 px)
        p2 = doc.new_page(width=595, height=842)
        scan_img = _render_scanned_page_image(page2_lines, size=(1654, 2339))
        buf = io.BytesIO()
        scan_img.save(buf, format="PNG")
        p2.insert_image(p2.rect, stream=buf.getvalue())

        doc.save(out, deflate=True)
    return out


def generate_sample_scan(output_path: Path | None = None) -> Path:
    """Generate a standalone high-contrast scanned PNG fixture."""
    out = output_path or (FIXTURES_DIR / "sample_scan.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"{SYNTHETIC_HOSPITAL} 门诊检验报告单",
        "",
        f"患者：{SYNTHETIC_PATIENT_NAME}",
        f"身份证号：{SYNTHETIC_VALID_ID}",
        f"手机号：{SYNTHETIC_PHONE}",
        f"检验者：{SYNTHETIC_DOCTOR_1}",
    ]
    img = _render_scanned_page_image(lines, size=(1400, 1000))
    img.save(out, format="PNG")
    return out


def main() -> None:
    pdf_path = generate_sample_report()
    png_path = generate_sample_scan()
    print(f"Generated {pdf_path}")
    print(f"Generated {png_path}")


if __name__ == "__main__":
    main()
