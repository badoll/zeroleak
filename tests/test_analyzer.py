"""Unit tests for Chinese PII validators, masking, rules, and context exclusions."""

from __future__ import annotations

from zeroleak.analyzer import (
    ZhAnalyzer,
    is_valid_cn_id_card,
    is_valid_luhn,
    mask_text,
)
from tests.fixtures.generate_fixtures import make_valid_id


def test_cn_id_card_checksum_validation() -> None:
    valid_numeric = make_valid_id("11010519900307641")  # check digit 9
    valid_x = make_valid_id("11010519900307643")  # compute valid check digit
    # Find an actual 'X' check digit prefix dynamically
    x_prefix = next(
        f"1101051990030764{i}"
        for i in range(10)
        if make_valid_id(f"1101051990030764{i}").endswith("X")
    )
    valid_with_x = make_valid_id(x_prefix)

    assert is_valid_cn_id_card(valid_numeric) is True
    assert is_valid_cn_id_card(valid_with_x) is True
    assert is_valid_cn_id_card(valid_with_x.lower()) is True
    assert is_valid_cn_id_card(valid_x) is True

    # Invalid check digit (barcode false positive)
    assert is_valid_cn_id_card("110105199003076414") is False
    # Invalid calendar date (Feb 30)
    assert is_valid_cn_id_card(make_valid_id("11010519900230641")) is False
    # Invalid province code 99
    assert is_valid_cn_id_card(make_valid_id("99010519900307641")) is False
    # Wrong length
    assert is_valid_cn_id_card("11010519900307641") is False


def test_luhn_bank_card_validation() -> None:
    # Construct valid 16-digit UnionPay card starting with 62
    prefix = "622202020001234"
    digits = [int(c) for c in prefix]
    # Compute Luhn check digit
    total = 0
    for idx, d in enumerate(reversed(digits)):
        if idx % 2 == 0:
            v = d * 2
            total += v - 9 if v > 9 else v
        else:
            total += d
    check = (10 - (total % 10)) % 10
    valid_card = prefix + str(check)
    bad_card = prefix + str((check + 1) % 10)

    assert is_valid_luhn(valid_card) is True
    assert is_valid_luhn(f"{valid_card[:4]} {valid_card[4:8]} {valid_card[8:12]} {valid_card[12:]}") is True
    assert is_valid_luhn(bad_card) is False
    assert is_valid_luhn("622202020001") is False


def test_mask_text_hides_raw_pii() -> None:
    id_num = make_valid_id("11010519900307641")
    masked_id = mask_text(id_num, "CN_ID_CARD")
    assert id_num not in masked_id
    assert "*" in masked_id
    assert masked_id.startswith("1101")

    phone = "13812345678"
    masked_phone = mask_text(phone, "CN_PHONE")
    assert phone not in masked_phone
    assert masked_phone == "138****5678"

    name = "林知秋"
    masked_name = mask_text(name, "PERSON")
    assert name not in masked_name
    assert masked_name == "林*秋"
    assert mask_text("张三", "PERSON") == "张*"


def test_analyzer_rules_and_exclusions() -> None:
    analyzer = ZhAnalyzer(scenarios="medical,insurance")
    valid_id = make_valid_id("11010519900307641")
    sample = (
        "北京协和医院 个人健康体检报告\n"
        "姓名：林知秋 性别：女\n"
        f"身份证号：{valid_id}\n"
        "样本条码：110105199003076414\n"
        "手机号：13812345678\n"
        "医保卡号：YB2024009876\n"
        "保单号：P20260888991234\n"
        "家庭住址：北京市朝阳区建国路88号院3号楼1201室\n"
        "主检医师：王建国\n"
        "审核医生：李梅\n"
    )
    hits = analyzer.analyze_text(sample)

    # Labels must NOT be included in matched spans; values MUST be matched
    by_text = {h.text: h for h in hits}
    assert "林知秋" in by_text
    assert by_text["林知秋"].entity_type == "PERSON"
    assert by_text["林知秋"].enabled is True

    assert valid_id in by_text
    assert by_text[valid_id].entity_type == "CN_ID_CARD"
    assert by_text[valid_id].enabled is True

    # Invalid-checksum barcode must NOT be detected as CN_ID_CARD
    assert "110105199003076414" not in by_text

    assert "13812345678" in by_text
    assert by_text["13812345678"].entity_type == "CN_PHONE"

    assert "YB2024009876" in by_text
    assert by_text["YB2024009876"].entity_type == "CN_MEDICAL_CARD"

    assert "P20260888991234" in by_text
    assert by_text["P20260888991234"].entity_type == "CN_POLICY_NO"

    assert "北京市朝阳区建国路88号院3号楼1201室" in by_text
    assert by_text["北京市朝阳区建国路88号院3号楼1201室"].entity_type == "LOC"

    # Hospital ORG must be excluded
    assert all("协和医院" not in h.text for h in hits)

    # Doctor/reviewer names must be preserved in manifest with enabled=False
    assert "王建国" in by_text
    assert by_text["王建国"].enabled is False
    assert by_text["王建国"].skip_reason is not None

    assert "李梅" in by_text
    assert by_text["李梅"].enabled is False
    assert by_text["李梅"].skip_reason is not None


def test_false_positive_guardrails_and_exclusions() -> None:
    from zeroleak.analyzer import RawHit
    from zeroleak.pipeline import _is_propagatable_id

    analyzer = ZhAnalyzer(scenarios="medical,insurance")

    # 1. Prose containing "患者" without colon must not match following words as PERSON
    prose_hits = analyzer.analyze_text("多数患者暂无明显\n不适，常在体检时发现。")
    assert all(h.entity_type != "PERSON" for h in prose_hits)

    # 2. Trailing title and ignore_terms must prevent "总检" from being flagged
    chief_hits = analyzer.analyze_text("总检医师：\n总检日期：2025-05-01")
    assert not any(h.text == "总检" and h.enabled for h in chief_hits)

    # 3. Anatomical terms must not be misclassified as LOC
    anatomy_hits = analyzer.analyze_text("左肺下叶未见明显异常。")
    assert all(h.entity_type != "LOC" for h in anatomy_hits)

    # 4. Synthetic ECG report: keep patient name and medical/order numbers, drop hospital city and ECG leads
    ecg_text = (
        "东海市第一人民医院\n"
        "心电图报告单\n"
        "姓名:林知秋\n"
        "诊疗号:MZ202500881\n"
        "申请单号:SQ900412\n"
        "P:86ms\n"
        "QRS:104ms\n"
        "P-R:162ms"
    )
    ecg_hits = analyzer.analyze_text(ecg_text)
    ecg_by_text = {h.text: h for h in ecg_hits}
    assert "林知秋" in ecg_by_text
    assert ecg_by_text["林知秋"].entity_type == "PERSON"
    assert ecg_by_text["林知秋"].enabled is True
    assert "MZ202500881" in ecg_by_text
    assert ecg_by_text["MZ202500881"].entity_type == "CN_MEDICAL_CARD"
    assert ecg_by_text["MZ202500881"].enabled is True
    assert "SQ900412" in ecg_by_text
    assert ecg_by_text["SQ900412"].entity_type == "CN_MEDICAL_CARD"
    assert ecg_by_text["SQ900412"].enabled is True
    for fp in ("东海", "东海市", "P:", "R", "QRS"):
        assert fp not in ecg_by_text

    # 5. Cross-line exclusion label ("检查者：\n王建国")
    cross_line_hits = analyzer.analyze_text("检查者：\n王建国\n检查日期：2025-05-01")
    cross_by_text = {h.text: h for h in cross_line_hits}
    assert "王建国" in cross_by_text
    assert cross_by_text["王建国"].enabled is False
    assert cross_by_text["王建国"].skip_reason == "context_excluded:检查者"

    # 6. Adjacent 1-char split PERSON hits merge cleanly (up to length 4)
    merged = ZhAnalyzer._merge_adjacent_single_cjk_persons(
        [(10, 11, 0.6, "SpacyRecognizer"), (11, 12, 0.6, "SpacyRecognizer")]
    )
    assert merged == [(10, 12, 0.6, "SpacyRecognizer")]

    # 7. LOC is included in context_exclusions and helper methods match doctor labels
    assert "LOC" in analyzer.config.context_exclusion_entity_types
    assert analyzer.check_prefix_exclusion("审核医生:") == "context_excluded:医生"
    assert analyzer.check_label_only_exclusion("审核医生：") == "context_excluded:医生"
    assert analyzer.check_label_only_exclusion("姓名：") is None
    doc_loc_hit = RawHit(
        start=5,
        end=8,
        text="周明远",
        entity_type="LOC",
        score=0.6,
        source="SpacyRecognizer",
    )
    assert analyzer._check_context_exclusion("审核医生:周明远", doc_loc_hit) == "context_excluded:医生"

    # 8. Address containing institution name is kept while bare city before hospital is rejected
    addr_with_inst = "北京市朝阳区协和医院家属院3号楼"
    assert ZhAnalyzer._is_valid_spacy_hit(addr_with_inst, 0, len(addr_with_inst), "LOC") is True
    assert ZhAnalyzer._is_valid_spacy_hit("东海市第一人民医院", 0, 3, "LOC") is False

    # 9. Residential compound without road/district suffix is accepted
    compound = "阳光锦绣园3期"
    assert ZhAnalyzer._is_valid_spacy_hit(compound, 0, len(compound), "LOC") is True

    # 10. Cross-newline colon fields & OCR-dropped-colon subject/address fields
    newline_hits = analyzer.analyze_text(
        "姓名：\n林知秋\n保单号：\nP20260888991234\n家庭住址：\n北京市朝阳区建国路88号"
    )
    nl_by_text = {h.text: h for h in newline_hits}
    assert nl_by_text["林知秋"].entity_type == "PERSON"
    assert nl_by_text["P20260888991234"].entity_type == "CN_POLICY_NO"
    assert nl_by_text["北京市朝阳区建国路88号"].entity_type == "LOC"

    space_hits = analyzer.analyze_text("被保险人 林知秋\n家庭住址 北京市朝阳区建国路88号")
    sp_by_text = {h.text: h for h in space_hits}
    assert sp_by_text["林知秋"].entity_type == "PERSON"
    assert sp_by_text["北京市朝阳区建国路88号"].entity_type == "LOC"

    # 11. English/Pinyin full names (mixed, all-caps, comma) pass while device/medical tokens fail
    for valid_latin in ("John Smith", "ZHANG SAN", "LIN, ZHIQIU", "Mary O'Connor"):
        assert ZhAnalyzer._is_valid_spacy_hit(valid_latin, 0, len(valid_latin), "PERSON") is True
    for code in ("QRS", "Hp", "ALT", "EchoProH", "Doppler", "E1012H", "Sinus Rhythm"):
        assert ZhAnalyzer._is_valid_spacy_hit(code, 0, len(code), "PERSON") is False

    # 12. Insurance policy subject signatures must stay enabled (never excluded by 签名/签字)
    for sig_line in ("投保人签名：林知秋", "被保险人签字：林知秋", "主检医师：王建国 投保人签名：林知秋"):
        sig_hits = analyzer.analyze_text(sig_line)
        lin_hits = [h for h in sig_hits if h.text == "林知秋"]
        assert len(lin_hits) == 1
        assert lin_hits[0].enabled is True

    # 13. Compound staff labels (known & unknown) never match as subject PERSON and exclude staff
    for staff_text in ("医生姓名: 审核医生: 陈雪", "医生姓名:\n审核医生: 陈雪"):
        staff_hits = analyzer.analyze_text(staff_text)
        assert not any(h.text == "审核医生" for h in staff_hits)
        chen = [h for h in staff_hits if h.text == "陈雪"]
        if chen:
            assert chen[0].enabled is False
            assert chen[0].skip_reason == "context_excluded:医生"

    for unknown_staff in ("药师姓名：王建国", "麻醉师姓名：赵明"):
        uhits = analyzer.analyze_text(unknown_staff)
        assert len(uhits) == 1
        assert uhits[0].enabled is False
        assert (uhits[0].skip_reason or "").startswith("context_excluded:")

    assert analyzer.check_prefix_exclusion("医生姓名:") == "context_excluded:医生"
    assert analyzer.check_label_only_exclusion("医生姓名：") == "context_excluded:医生"

    # 14. Productive morphological staff roles (e.g. 导检员, 理赔员, 记录员) are excluded automatically
    for role_line, expected_name in (
        ("记录员: 陈雪", "陈雪"),
        ("导检员：孙晓晴", "孙晓晴"),
        ("理赔员：王建国", "王建国"),
    ):
        rhits = analyzer.analyze_text(role_line)
        found = [h for h in rhits if h.text == expected_name]
        assert len(found) == 1
        assert found[0].enabled is False
        assert (found[0].skip_reason or "").startswith("context_excluded:")

    # 15. Clinical history context suppresses disease false positives while keeping real names
    for hist in ("家族史:父亲糖尿病", "既往史:母亲高血压"):
        assert all(h.entity_type != "PERSON" for h in analyzer.analyze_text(hist))
    assert ZhAnalyzer._is_valid_spacy_hit("张炎", 0, 2, "PERSON") is True

    # 16. Document propagation ID guardrail rejects dates and non-numeric words
    assert _is_propagatable_id("2025-05-01", "CN_MEDICAL_CARD") is False
    assert _is_propagatable_id("MEDICALCODE", "CN_MEDICAL_CARD") is False
    assert _is_propagatable_id("MZ202500881", "CN_MEDICAL_CARD") is True
    assert _is_propagatable_id("alice@example.com", "EMAIL") is True
