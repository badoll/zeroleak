"""Built-in finance/invoice/bank-statement scenario plugin (single-file Python plugin example)."""

from __future__ import annotations

import re

from presidio_analyzer import Pattern, PatternRecognizer

from zeroleak.analyzer import is_valid_cn_id_card
from zeroleak.scenarios import EntitySpec, RegexRuleConfig, ScenarioPlugin, SpacyGuardrails

_USCC_CHARSET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
_USCC_CHAR_TO_VAL = {ch: idx for idx, ch in enumerate(_USCC_CHARSET)}
_USCC_WEIGHTS = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)


def is_valid_cn_uscc(value: str) -> bool:
    """Validate 18-character Chinese Unified Social Credit Code (GB 32100-2015)."""
    cleaned = re.sub(r"\s+", "", value).upper()
    if len(cleaned) != 18:
        return False
    if not re.fullmatch(r"[159Y][1239][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10}", cleaned):
        return False
    # Never misclassify a valid 18-digit Resident ID starting with 91
    if is_valid_cn_id_card(cleaned):
        return False

    total = 0
    for idx in range(17):
        val = _USCC_CHAR_TO_VAL.get(cleaned[idx])
        if val is None:
            return False
        total += val * _USCC_WEIGHTS[idx]

    check_val = (31 - (total % 31)) % 31
    return _USCC_CHARSET[check_val] == cleaned[17]


class ChineseUsccRecognizer(PatternRecognizer):
    """Presidio recognizer for 18-char Unified Social Credit Code (GB 32100-2015)."""

    PATTERNS = [
        Pattern(
            name="cn_uscc_18",
            regex=r"(?<![A-Za-z0-9])([159Y][1239][0-9]{6}[0-9A-HJ-NPQRTUWXY]{10})(?![A-Za-z0-9])",
            score=0.92,
        )
    ]

    def __init__(self) -> None:
        super().__init__(
            supported_entity="CN_USCC",
            patterns=self.PATTERNS,
            supported_language="zh",
            name="ChineseUsccRecognizer",
        )

    def validate_result(self, pattern_text: str) -> bool:
        return is_valid_cn_uscc(pattern_text)


class FinanceScenario(ScenarioPlugin):
    """Finance, invoice, tax, and bank-statement redaction scenario."""

    def __init__(self) -> None:
        super().__init__(
            name="finance",
            display_name="财务、发票与银行流水",
            description="银行流水、增值税发票、纳税凭证、报销单据脱敏规则（含 GB 32100-2015 统一社会信用代码校验）。",
            version="1.0",
            default_enabled=False,
            auto_detect_min_hits=2,
            auto_detect_keywords=[
                "银行流水",
                "交易明细",
                "发票号码",
                "发票代码",
                "纳税人识别号",
                "统一社会信用代码",
                "开户行",
                "银行账号",
                "价税合计",
                "对账单",
                "交易流水",
            ],
            entities={
                "CN_USCC": EntitySpec(
                    entity_type="CN_USCC",
                    description="18位统一社会信用代码（GB 32100-2015 模31校验）",
                    mask_style="keep_4_4",
                    propagate=True,
                ),
                "CN_INVOICE_NO": EntitySpec(
                    entity_type="CN_INVOICE_NO",
                    description="发票号码/发票代码",
                    mask_style="keep_3_3",
                    propagate=True,
                ),
                "CN_BANK_ACCOUNT": EntitySpec(
                    entity_type="CN_BANK_ACCOUNT",
                    description="银行账号/对公账号/收付款账号",
                    mask_style="keep_4_4",
                    propagate=True,
                ),
                "CN_TAX_ID": EntitySpec(
                    entity_type="CN_TAX_ID",
                    description="纳税人识别号/税号",
                    mask_style="keep_4_4",
                    propagate=True,
                ),
            },
            positive_subject_labels=[
                "户名",
                "账户名",
                "开户人",
                "付款人",
                "收款人",
                "汇款人",
            ],
            known_form_labels=[
                "统一社会信用代码",
                "纳税人识别号",
                "税号",
                "发票号码",
                "发票代码",
                "银行账号",
                "开户账号",
                "对公账号",
                "收款账号",
                "付款账号",
                "户名",
                "账户名",
                "开户人",
                "付款人",
                "收款人",
                "汇款人",
            ],
            context_exclusion_entity_types={"PERSON", "LOC"},
            context_exclusion_keywords=[
                "复核人",
                "收款员",
                "开票人",
                "制单人",
                "会计",
                "出纳",
                "柜员",
                "经办柜员",
                "理财经理",
                "客户经理",
            ],
            context_exclusion_trailing_keywords=["会计", "出纳", "柜员"],
            ignore_terms={
                "借方",
                "贷方",
                "发生额",
                "余额",
                "摘要",
                "币种",
                "人民币",
                "税额",
                "价税合计",
                "增值税专用发票",
                "电子普通发票",
                "交易流水",
            },
            spacy_guardrails=SpacyGuardrails(
                loc_org_suffixes=["支行", "分行", "营业部", "税务局", "财政局"],
            ),
            regex_rules=[
                RegexRuleConfig(
                    entity_type="CN_INVOICE_NO",
                    description="Invoice number or invoice code following explicit label",
                    pattern=r"(?:发票号码|发票代码|电子发票号)[ \t]*(?:[:：][ \t]*(?:\n[ \t]*)?|[ \t]+)([A-Za-z0-9]{8,24})",
                    capture_group=1,
                    score=0.92,
                ),
                RegexRuleConfig(
                    entity_type="CN_BANK_ACCOUNT",
                    description="Bank / corporate account number following explicit label",
                    pattern=r"(?:银行账号|对公账号|开户账号|收款账号|付款账号|卡/账号|账号)[ \t]*(?:[:：][ \t]*(?:\n[ \t]*)?|[ \t]+)([0-9][0-9\-\s]{7,26}[0-9])",
                    capture_group=1,
                    score=0.90,
                ),
                RegexRuleConfig(
                    entity_type="CN_TAX_ID",
                    description="Taxpayer identification number following explicit label",
                    pattern=r"(?:纳税人识别号|税号|统一社会信用代码)[ \t]*(?:[:：][ \t]*(?:\n[ \t]*)?|[ \t]+)([0-9A-Za-z]{15,20})",
                    capture_group=1,
                    score=0.90,
                ),
            ],
            form_context_rules=[
                RegexRuleConfig(
                    entity_type="PERSON",
                    description="Account holder / payer / payee name following explicit finance label",
                    pattern=r"(?:户名|账户名|开户人|付款人|收款人|汇款人)[ \t]*[:：][ \t]*(?:\n[ \t]*)?([\u4e00-\u9fff·]{2,6})",
                    capture_group=1,
                    score=0.89,
                    stop_suffixes=["开户行", "账号", "银行", "金额", "电话", "手机", "日期"],
                ),
            ],
        )

    def get_recognizers(self) -> list[PatternRecognizer]:
        return [ChineseUsccRecognizer()]
