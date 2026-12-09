"""Unit, integration, and CLI tests for ZeroLeak's scenario plugin architecture."""

from __future__ import annotations

import importlib.metadata
import json
from pathlib import Path
from types import SimpleNamespace

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont
from typer.testing import CliRunner

from tests.fixtures.generate_fixtures import find_cjk_font_path, make_valid_id
from zeroleak.analyzer import ZhAnalyzer
from zeroleak.cli import app
from zeroleak.pipeline import ZeroLeakPipeline
from zeroleak.scenarios import ScenarioRegistry


def test_builtin_scenario_discovery_and_defaults() -> None:
    registry = ScenarioRegistry.discover()
    names = [p.name for p in registry.list_plugins()]
    assert names == ["contract", "finance", "insurance", "medical", "resume"]

    default_plugins, is_auto = registry.resolve(None)
    assert is_auto is True
    assert default_plugins == []

    pinned_auto, is_auto_mode, mode = registry.resolve_with_mode(None)
    assert pinned_auto == []
    assert is_auto_mode is True
    assert mode == "auto"

    base_plugins, is_auto_base = registry.resolve("base")
    assert is_auto_base is False
    assert base_plugins == []

    all_plugins, is_auto_all = registry.resolve("all")
    assert is_auto_all is False
    assert len(all_plugins) == 5


def test_dropin_yaml_plugin_detection_mask_propagation_and_exclusion(tmp_path: Path) -> None:
    plugin_file = tmp_path / "campus.yaml"
    plugin_file.write_text(
        r"""
name: campus
display_name: 校园档案
description: 学生档案与教务单据脱敏
default_enabled: false
auto_detect_min_hits: 2
auto_detect_keywords:
  - 学号
  - 学院
  - 辅导员
entities:
  CN_STUDENT_ID:
    description: 学号
    mask_style: keep_3_3
    propagate: true
positive_subject_labels:
  - 学生姓名
known_form_labels:
  - 学号
  - 学生姓名
context_exclusions:
  entity_types: [PERSON, LOC]
  keywords:
    - 辅导员
    - 班主任
regex_rules:
  - entity_type: CN_STUDENT_ID
    pattern: "(?:学号)[ \\t]*[:：][ \\t]*([A-Za-z0-9]{8,14})"
    capture_group: 1
    score: 0.92
form_context_rules:
  - entity_type: PERSON
    pattern: "(?:学生姓名)[ \\t]*[:：][ \\t]*([\\u4e00-\\u9fff·]{2,6})"
    capture_group: 1
    score: 0.90
""",
        encoding="utf-8",
    )

    pdf_path = tmp_path / "campus_doc.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        fontname = "cjk" if font_path else "china-s"
        p1 = doc.new_page(width=595, height=842)
        if font_path:
            p1.insert_font(fontname="cjk", fontfile=font_path)
        p1.insert_text((56, 80), "学院教务档案", fontname=fontname, fontsize=12)
        p1.insert_text((56, 110), "学生姓名：沈墨", fontname=fontname, fontsize=12)
        p1.insert_text((56, 140), "学号：2025010899", fontname=fontname, fontsize=12)
        p1.insert_text((56, 170), "辅导员：陈雪", fontname=fontname, fontsize=12)

        p2 = doc.new_page(width=595, height=842)
        if font_path:
            p2.insert_font(fontname="cjk", fontfile=font_path)
        p2.insert_text((56, 80), "附页登记 2025010899 沈墨", fontname=fontname, fontsize=12)
        doc.save(pdf_path, deflate=True)

    pipeline = ZeroLeakPipeline(scenarios="campus", scenarios_dirs=[tmp_path])
    scan_res = pipeline.scan(pdf_path, output_dir=tmp_path / "out")

    assert scan_res.scenarios == ["base", "campus"]
    p1_sid = [h for h in scan_res.hits if h.page == 1 and h.entity_type == "CN_STUDENT_ID"]
    p2_sid = [h for h in scan_res.hits if h.page == 2 and h.entity_type == "CN_STUDENT_ID"]
    p2_stu = [h for h in scan_res.hits if h.page == 2 and h.masked_text == "沈*"]
    counselor = [h for h in scan_res.hits if h.masked_text == "陈*"]

    assert len(p1_sid) == 1
    assert p1_sid[0].masked_text == "202****899"
    assert len(p2_sid) == 1
    assert p2_sid[0].source == "DocumentSubjectPropagator"
    assert len(p2_stu) == 1
    assert p2_stu[0].enabled is True
    assert p2_stu[0].source in {"DocumentSubjectPropagator", "SpacyRecognizer"}
    assert len(counselor) == 1
    assert counselor[0].enabled is False
    assert counselor[0].skip_reason == "context_excluded:辅导员"

    runner = CliRunner()
    list_res = runner.invoke(
        app, ["scenarios", "list", "--scenarios-dir", str(tmp_path), "--json"]
    )
    assert list_res.exit_code == 0, list_res.output
    payload = json.loads(list_res.stdout)
    assert any(item["name"] == "campus" for item in payload["scenarios"])


def test_dropin_python_plugin_hooks_and_priority_override(tmp_path: Path) -> None:
    custom_dir = tmp_path / "plugins"
    custom_dir.mkdir()
    py_plugin = custom_dir / "custom_hr.py"
    py_plugin.write_text(
        '''
from presidio_analyzer import Pattern, PatternRecognizer
from zeroleak.scenarios import EntitySpec, ScenarioPlugin

class BadgeRecognizer(PatternRecognizer):
    def __init__(self) -> None:
        super().__init__(
            supported_entity="EMP_BADGE",
            patterns=[Pattern(name="emp", regex=r"EMP-\\d{6}", score=0.95)],
            supported_language="zh",
            name="BadgeRecognizer",
        )

class CustomHrScenario(ScenarioPlugin):
    def __init__(self) -> None:
        super().__init__(
            name="custom_hr",
            display_name="HR工牌场景",
            entities={
                "EMP_BADGE": EntitySpec("EMP_BADGE", "员工工牌号", mask_style="keep_4_4", propagate=True)
            },
        )

    def get_recognizers(self):
        return [BadgeRecognizer()]

    def filter_hit(self, text, hit):
        if hit.entity_type == "EMP_BADGE" and hit.text == "EMP-000000":
            return False
        return True

    def check_exclusion(self, text, hit):
        if hit.entity_type == "EMP_BADGE" and "测试工号" in text[max(0, hit.start - 10):hit.start]:
            return "plugin_test_badge"
        return None

    def mask_value(self, text, entity_type):
        if entity_type == "EMP_BADGE":
            return f"BADGE({text[-2:]})"
        return None
''',
        encoding="utf-8",
    )

    analyzer = ZhAnalyzer(scenarios="custom_hr", scenarios_dirs=[custom_dir])
    sample = "员工工号 EMP-123456 样例 EMP-000000 测试工号: EMP-654321"
    hits = analyzer.analyze_text(sample)
    by_text = {h.text: h for h in hits}

    assert "EMP-000000" not in by_text
    assert by_text["EMP-123456"].enabled is True
    assert analyzer.mask_text("EMP-123456", "EMP_BADGE") == "BADGE(56)"
    assert by_text["EMP-654321"].enabled is False
    assert by_text["EMP-654321"].skip_reason == "plugin_test_badge"

    # Override built-in 'contract' plugin from custom_dir
    override_file = custom_dir / "contract.yaml"
    override_file.write_text(
        """
name: contract
display_name: 自定义合同覆盖版
description: Overridden by user dir
version: "2.0"
""",
        encoding="utf-8",
    )
    reg = ScenarioRegistry.discover(extra_dirs=[custom_dir])
    assert reg.get("contract").version == "2.0"
    assert reg.get("contract").display_name == "自定义合同覆盖版"


def test_entrypoint_discovery(monkeypatch) -> None:
    from zeroleak.scenarios import ScenarioPlugin

    class EpPlugin(ScenarioPlugin):
        def __init__(self) -> None:
            super().__init__(name="ep_demo", display_name="EntryPoint Demo")

    fake_ep = SimpleNamespace(name="ep_demo", value="demo_pkg:EpPlugin", load=lambda: EpPlugin)
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda group=None: [fake_ep])

    reg = ScenarioRegistry.discover(include_user_dirs=False, include_entrypoints=True)
    plugin = reg.get("ep_demo")
    assert plugin.source_type == "entrypoint"
    assert plugin.display_name == "EntryPoint Demo"


def test_scenario_isolation_base_vs_medical_vs_contract() -> None:
    text = (
        "病历号：BL20250011\n"
        "保单号：P20260888991234\n"
        "合同编号：HT-2025-0088\n"
        "主检医师：王建国\n"
    )

    base_hits = ZhAnalyzer(scenarios="base").analyze_text(text)
    base_types = {h.entity_type for h in base_hits}
    assert "CN_MEDICAL_CARD" not in base_types
    assert "CN_POLICY_NO" not in base_types
    assert "CN_CONTRACT_NO" not in base_types
    wang_base = [h for h in base_hits if h.text == "王建国"]
    if wang_base:
        assert wang_base[0].enabled is True  # medical exclusion not active in base-only

    med_hits = ZhAnalyzer(scenarios="medical").analyze_text(text)
    med_by_text = {h.text: h for h in med_hits}
    assert med_by_text["BL20250011"].entity_type == "CN_MEDICAL_CARD"
    assert "P20260888991234" not in med_by_text
    assert "HT-2025-0088" not in med_by_text
    assert med_by_text["王建国"].enabled is False


def test_contract_scenario_rules_and_exclusions() -> None:
    analyzer = ZhAnalyzer(scenarios="contract")
    sample = (
        "北京市海淀区人民法院\n"
        "案号：（2025）京0105民初12345号\n"
        "合同编号：HT-2025-BJ-0091\n"
        "承租人：林知秋\n"
        "法定代表人：张明远\n"
        "送达地址：北京市朝阳区建国路88号院3号楼1201室\n"
        "经办律师：李梅\n"
        "公证员：王建国\n"
    )
    hits = analyzer.analyze_text(sample)
    by_text = {h.text: h for h in hits}

    assert by_text["（2025）京0105民初12345号"].entity_type == "CN_CASE_NO"
    assert by_text["HT-2025-BJ-0091"].entity_type == "CN_CONTRACT_NO"
    assert by_text["林知秋"].entity_type == "PERSON" and by_text["林知秋"].enabled is True
    assert by_text["张明远"].entity_type == "PERSON" and by_text["张明远"].enabled is True
    assert by_text["北京市朝阳区建国路88号院3号楼1201室"].entity_type == "LOC"

    assert by_text["李梅"].enabled is False
    assert by_text["李梅"].skip_reason == "context_excluded:律师"
    assert by_text["王建国"].enabled is False
    assert by_text["王建国"].skip_reason == "context_excluded:公证员"
    assert all("人民法院" not in h.text for h in hits)


def test_finance_scenario_uscc_and_exclusions() -> None:
    from configs.scenarios.finance import is_valid_cn_uscc

    # Construct a mathematically valid GB 32100-2015 USCC
    charset = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
    prefix17 = "91110105MA01ABC12"
    total = sum(charset.index(ch) * w for ch, w in zip(prefix17, weights))
    valid_uscc = prefix17 + charset[(31 - (total % 31)) % 31]
    bad_uscc = prefix17 + charset[(charset.index(valid_uscc[-1]) + 1) % len(charset)]
    valid_91_id = make_valid_id("91010519900307641")

    assert is_valid_cn_uscc(valid_uscc) is True
    assert is_valid_cn_uscc(bad_uscc) is False
    assert is_valid_cn_uscc(valid_91_id) is False

    analyzer = ZhAnalyzer(scenarios="finance")
    sample = (
        f"统一社会信用代码：{valid_uscc}\n"
        f"无效信用代码：{bad_uscc}\n"
        f"经办人身份证：{valid_91_id}\n"
        "发票号码：24112000018899223344\n"
        "银行账号：6222020200012345678\n"
        "户名：林知秋\n"
        "开票人：陈雪\n"
        "复核人：王建国\n"
    )
    hits = analyzer.analyze_text(sample)
    by_text = {h.text: h for h in hits}

    assert by_text[valid_uscc].entity_type == "CN_USCC"
    assert bad_uscc not in by_text
    assert by_text[valid_91_id].entity_type == "CN_ID_CARD"
    assert by_text["24112000018899223344"].entity_type == "CN_INVOICE_NO"
    assert by_text["6222020200012345678"].entity_type == "CN_BANK_ACCOUNT"
    assert by_text["林知秋"].enabled is True
    assert by_text["陈雪"].enabled is False
    assert by_text["王建国"].enabled is False


def test_resume_scenario_rules_and_exclusions() -> None:
    analyzer = ZhAnalyzer(scenarios="resume")
    sample = (
        "个人简历\n"
        "候选人：林知秋\n"
        "微信号：linzq_dev2025\n"
        "QQ号：123456789\n"
        "个人主页：https://github.com/linzq-dev\n"
        "现居地：上海市浦东新区张江路88号\n"
        "内推人：王建国\n"
        "面试官：李梅\n"
    )
    hits = analyzer.analyze_text(sample)
    by_text = {h.text: h for h in hits}

    assert by_text["林知秋"].entity_type == "PERSON" and by_text["林知秋"].enabled is True
    assert by_text["linzq_dev2025"].entity_type == "WECHAT_ID"
    assert by_text["123456789"].entity_type == "QQ_NUMBER"
    assert by_text["https://github.com/linzq-dev"].entity_type == "SOCIAL_URL"
    assert by_text["上海市浦东新区张江路88号"].entity_type == "LOC"
    assert by_text["王建国"].enabled is False
    assert by_text["李梅"].enabled is False


def test_auto_scenario_detection_native_and_single_pass_ocr(tmp_path: Path) -> None:
    # 1. Native contract PDF -> auto selects contract
    contract_pdf = tmp_path / "contract_auto.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
        fontname = "cjk" if font_path else "china-s"
        page.insert_text((56, 80), "房屋租赁合同", fontname=fontname, fontsize=13)
        page.insert_text((56, 110), "合同编号：HT-2025-998811", fontname=fontname, fontsize=12)
        page.insert_text((56, 140), "承租人：林知秋", fontname=fontname, fontsize=12)
        doc.save(contract_pdf, deflate=True)

    auto_pipe = ZeroLeakPipeline(scenarios="auto")
    res_contract = auto_pipe.scan(contract_pdf, output_dir=tmp_path / "auto_contract")
    assert res_contract.scenario_mode == "auto"
    assert "contract" in res_contract.scenarios
    assert "contract" in res_contract.auto_detected_scenarios
    assert set(["合同编号", "承租人"]).issubset(res_contract.auto_detected_scenarios["contract"])
    assert any(h.entity_type == "CN_CONTRACT_NO" for h in res_contract.hits)

    # 2. Image resume -> auto selects resume AND invokes OCR recognize_image only ONCE
    img = Image.new("RGB", (900, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype(font_path, 32) if font_path else ImageFont.load_default()
    draw.text((40, 40), "个人简历", fill=(10, 10, 10), font=font)
    draw.text((40, 110), "候选人：林知秋", fill=(10, 10, 10), font=font)
    draw.text((40, 180), "求职意向：后端工程师", fill=(10, 10, 10), font=font)
    draw.text((40, 250), "微信号：linzq_dev2025", fill=(10, 10, 10), font=font)
    img_path = tmp_path / "resume_auto.png"
    img.save(img_path, format="PNG")

    img_pipe = ZeroLeakPipeline(scenarios="auto")
    orig_recognize = img_pipe.ocr_engine.recognize_image
    ocr_calls = 0

    def spy_recognize(image):
        nonlocal ocr_calls
        ocr_calls += 1
        return orig_recognize(image)

    img_pipe.ocr_engine.recognize_image = spy_recognize  # type: ignore[method-assign]
    res_resume = img_pipe.scan(img_path, output_dir=tmp_path / "auto_resume")
    assert ocr_calls == 1
    assert res_resume.scenario_mode == "auto"
    assert "resume" in res_resume.scenarios
    assert "resume" in res_resume.auto_detected_scenarios
    assert any(h.entity_type == "WECHAT_ID" for h in res_resume.hits)

    # 3. Generic PDF with no domain keywords -> falls back to ["base"]
    generic_pdf = tmp_path / "generic.pdf"
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
        fontname = "cjk" if font_path else "china-s"
        page.insert_text((56, 80), "姓名：林知秋", fontname=fontname, fontsize=12)
        page.insert_text((56, 110), "手机号：13812345678", fontname=fontname, fontsize=12)
        doc.save(generic_pdf, deflate=True)

    generic_pipe = ZeroLeakPipeline()
    res_generic = generic_pipe.scan(generic_pdf, output_dir=tmp_path / "auto_generic")
    assert res_generic.scenario_mode == "auto"
    assert res_generic.scenarios == ["base"]
    assert res_generic.auto_detected_scenarios == {}


def test_cli_scenarios_and_doctor_contracts(tmp_path: Path) -> None:
    runner = CliRunner()

    res_list = runner.invoke(app, ["scenarios", "list", "--json"])
    assert res_list.exit_code == 0, res_list.output
    list_payload = json.loads(res_list.stdout)
    assert list_payload["status"] == "ok"
    names = [s["name"] for s in list_payload["scenarios"]]
    assert set(["medical", "insurance", "contract", "finance", "resume"]).issubset(names)

    res_show = runner.invoke(app, ["scenarios", "show", "finance", "--json"])
    assert res_show.exit_code == 0, res_show.output
    show_payload = json.loads(res_show.stdout)
    assert show_payload["scenario"]["name"] == "finance"
    assert show_payload["scenario"]["source_type"] == "python"
    assert "CN_USCC" in show_payload["scenario"]["entities"]

    res_doc = runner.invoke(app, ["doctor", "--json"])
    assert res_doc.exit_code == 0, res_doc.output
    doc_payload = json.loads(res_doc.stdout)
    assert doc_payload["status"] == "ok"
    assert "medical" in doc_payload["scenarios"]

    contract_pdf = tmp_path / "cli_contract.pdf"
    font_path = find_cjk_font_path()
    with fitz.open() as doc:
        page = doc.new_page(width=595, height=842)
        if font_path:
            page.insert_font(fontname="cjk", fontfile=font_path)
        fontname = "cjk" if font_path else "china-s"
        page.insert_text((56, 80), "合同编号：HT-2025-889900", fontname=fontname, fontsize=12)
        page.insert_text((56, 110), "法定代表人：林知秋", fontname=fontname, fontsize=12)
        doc.save(contract_pdf, deflate=True)

    res_scan = runner.invoke(
        app,
        ["scan", str(contract_pdf), "-s", "contract", "-o", str(tmp_path / "cli_out"), "--json"],
    )
    assert res_scan.exit_code == 0, res_scan.output
    scan_payload = json.loads(res_scan.stdout)
    assert scan_payload["scenarios"] == ["base", "contract"]
    assert scan_payload["scenario_mode"] == "explicit"
    assert scan_payload["counts_by_type"].get("CN_CONTRACT_NO") == 1

    # Default scan without -s runs in auto mode, prints matched scenario & keywords, and shows -s rerun tip
    res_auto_rich = runner.invoke(
        app,
        ["scan", str(contract_pdf), "-o", str(tmp_path / "cli_auto_rich")],
    )
    assert res_auto_rich.exit_code == 0, res_auto_rich.output
    assert "contract" in res_auto_rich.output
    assert "Auto-Detect:" in res_auto_rich.output
    assert "-s <场景名>" in res_auto_rich.output

    # Default redact without -s runs in auto mode and records scenario metadata
    res_auto_redact = runner.invoke(
        app,
        [
            "redact",
            str(contract_pdf),
            "-o",
            str(tmp_path / "cli_contract.redacted.pdf"),
            "--json",
        ],
    )
    assert res_auto_redact.exit_code == 0, res_auto_redact.output
    redact_payload = json.loads(res_auto_redact.stdout)
    assert redact_payload["scenario_mode"] == "auto"
    assert "contract" in redact_payload["scenarios"]
    assert "contract" in redact_payload["auto_detected_scenarios"]
