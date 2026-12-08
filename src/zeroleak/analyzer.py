"""Chinese PII detection engine built on Presidio + spaCy + YAML rules."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import Iterable

from presidio_analyzer import (
    AnalysisExplanation,
    AnalyzerEngine,
    EntityRecognizer,
    Pattern,
    PatternRecognizer,
    RecognizerRegistry,
    RecognizerResult,
)
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_analyzer.predefined_recognizers import SpacyRecognizer

from zeroleak.config import RegexRuleConfig, ZeroLeakConfig, load_config, resolve_spacy_model

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_MAP = "10X98765432"
_VALID_PROVINCE_PREFIXES = {
    "11", "12", "13", "14", "15",
    "21", "22", "23",
    "31", "32", "33", "34", "35", "36", "37",
    "41", "42", "43", "44", "45", "46",
    "50", "51", "52", "53", "54",
    "61", "62", "63", "64", "65",
    "71", "81", "82", "91",
}

_POSITIVE_SUBJECT_LABELS = (
    "姓名",
    "受检者",
    "受检人",
    "体检人",
    "患者姓名",
    "患者",
    "被保险人",
    "被保人",
    "投保人",
    "受益人",
    "客户姓名",
    "持卡人",
    "参保人",
)

_PRIORITY_STRONG_RULES = {"ChineseIdCardRecognizer", "ChineseBankCardRecognizer"}
_PRIORITY_REGEX_RULES = {"GroupPatternRecognizer"}

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_SINGLE_CJK_CHAR_RE = re.compile(r"^[\u4e00-\u9fff]$")
_LATIN_INVALID_CHARS_RE = re.compile(r"[^A-Za-z \t,'\-]")
_LATIN_SPACE_NAME_RE = re.compile(
    r"^[A-Z][A-Za-z'\-]{1,15}(?: [A-Z][A-Za-z'\-]{1,15}){1,3}$"
)
_LATIN_COMMA_NAME_RE = re.compile(
    r"^[A-Z][A-Za-z'\-]{1,15}, ?[A-Z][A-Za-z'\-]{1,15}(?: [A-Z][A-Za-z'\-]{1,15})?$"
)
_LATIN_MEDICAL_PHRASES = {
    "sinus rhythm",
    "normal sinus rhythm",
    "normal ecg",
    "color doppler",
    "left ventricle",
    "right ventricle",
    "heart rate",
    "blood pressure",
    "reference range",
    "normal range",
    "test result",
}
_MEDICAL_PERSON_REJECT_RE = re.compile(
    r"(?:[癌瘤疝]$|囊肿|结节|增生|钙化|反流|狭窄|扩张|积液|息肉|糜烂|溃疡|"
    r"硬化|梗死|血栓|衰竭|畸形|综合征|结石|肌瘤|贫血|水肿|充血|回声|阴性|阳性|病史)"
)
_CLINICAL_HISTORY_CONTEXT_RE = re.compile(
    r"(?:家族史|既往史|过敏史|现病史|手术史|个人史|婚育史|月经史|外伤史|输血史|"
    r"诊断意见|检查描述|健康指导|临床提示|异常提示)"
)
_KINSHIP_PREFIX_RE = re.compile(
    r"(?:父亲|母亲|父母|哥哥|弟弟|姐姐|妹妹|祖父|祖母|外祖父|外祖母|家属|直系亲属)[ \t:：、，,]*$"
)
_POSITIVE_SUBJECT_EXTENDED = (*_POSITIVE_SUBJECT_LABELS, "本人", "申请人")
_POSITIVE_PREFIX_END_RE = re.compile(
    r"(?:(?<![\u4e00-\u9fff])姓名|患者姓名|受检人姓名|受检者姓名|体检人姓名|被保险人姓名|"
    r"被保人姓名|投保人姓名|受益人姓名|客户姓名|参保人姓名|持卡人姓名|申请人姓名|本人姓名|"
    r"(?:患者|受检者|受检人|体检人|被保险人|被保人|投保人|受益人|持卡人|参保人|本人|申请人)(?:签名|签字|姓名)?)"
    r"[ \t:：;；]*$"
)
_POSITIVE_EXPLICIT_LABEL_RE = re.compile(
    r"(?:(?<![\u4e00-\u9fff])姓名|患者姓名|受检者|受检人|体检人|被保险人|投保人)[ \t]*[:：]"
)
_STAFF_ROLE_SUFFIX_RE = re.compile(
    r"((?:[\u4e00-\u9fff]{0,3}(?:医生|医师|大夫|护师|护士|技师|技士|药师|麻醉师|检验师)|[\u4e00-\u9fff]{1,3}(?:员|者)))"
    r"(?:签名|签字|姓名)?[ \t:：;；]*$"
)
_PERSON_INVALID_CHARS_RE = re.compile(r"[0-9:：/()（）↑↓]")
_LOC_ORG_SUFFIXES = (
    "医院",
    "诊所",
    "卫生院",
    "体检中心",
    "健康管理中心",
    "医学检验",
    "保险",
    "人寿",
    "银行",
    "有限公司",
    "集团",
    "公司",
    "学院",
    "大学",
)
_LOC_ADDR_INDICATORS_RE = re.compile(
    r"(?:省|市|区|县|镇|乡|村|路|街|道|巷|弄|胡同|号|栋|幢|单元|室|楼|院|社区|花园|小区|家园|广场|大厦|公寓|新村|工业园|科技园|城|园|苑|府|邸|里|庄|湾|居|阁|轩|座|期|家属|宿舍)"
)
_LOC_BUILDING_MARKERS_RE = re.compile(
    r"(?:号|栋|幢|单元|室|楼|院|社区|花园|小区|家园|村|弄|巷|胡同|公寓|家属|宿舍)"
)
_KNOWN_FORM_LABELS = (
    *_POSITIVE_SUBJECT_LABELS,
    "保单号",
    "保单编号",
    "合同号",
    "体检号",
    "体检编号",
    "病历号",
    "诊疗号",
    "诊疗卡号",
    "医保卡号",
    "申请单号",
    "手机号",
    "联系电话",
    "电话",
    "身份证号",
    "身份证",
    "家庭住址",
    "联系地址",
    "通讯地址",
    "住址",
    "地址",
    "电子邮箱",
    "邮箱",
)


def _match_morphological_staff_role(text: str) -> str | None:
    """Detect productive Chinese staff-role suffixes (e.g., 导检员, 药师) while protecting subjects."""
    if not text or _POSITIVE_PREFIX_END_RE.search(text):
        return None
    cleaned = text.rstrip(" \t:：;；")
    if not cleaned:
        return None
    stem = re.sub(r"(?:签名|签字|姓名)$", "", cleaned)
    for label in _POSITIVE_SUBJECT_EXTENDED:
        if label == "姓名":
            continue
        if cleaned.endswith(label) or (stem and stem.endswith(label)):
            return None
    m = _STAFF_ROLE_SUFFIX_RE.search(text)
    if not m:
        return None
    role = m.group(1)
    for label in _POSITIVE_SUBJECT_EXTENDED:
        if role == label or role.endswith(label):
            return None
    return role


def _is_valid_latin_person_name(matched: str) -> bool:
    """Accept 2-4 word English/Pinyin full names (mixed or all-caps) and reject device/medical tokens."""
    if _LATIN_INVALID_CHARS_RE.search(matched):
        return False
    compact = re.sub(r"[ \t]+", " ", matched.strip())
    if compact.lower() in _LATIN_MEDICAL_PHRASES:
        return False
    return bool(_LATIN_SPACE_NAME_RE.match(compact) or _LATIN_COMMA_NAME_RE.match(compact))


def is_label_fragment(text: str, extra_keywords: Iterable[str] = ()) -> bool:
    """Return True if `text` looks like a standalone field label waiting for a right-side value."""
    stripped = text.strip()
    if not stripped or len(stripped) > 20:
        return False
    if stripped.endswith((":", "：", ";", "；")):
        return True
    for label in _KNOWN_FORM_LABELS:
        if stripped.endswith(label):
            return True
    for kw in extra_keywords:
        if kw and stripped.endswith(kw):
            return True
    if _match_morphological_staff_role(stripped) is not None:
        return True
    return False


@dataclass
class RawHit:
    """In-memory detection result (never serialized directly to disk/stdout)."""

    start: int
    end: int
    text: str
    entity_type: str
    score: float
    enabled: bool = True
    skip_reason: str | None = None
    source: str = "unknown"


def is_valid_cn_id_card(value: str) -> bool:
    """Validate 18-digit Mainland China Resident ID (GB 11643-1999)."""
    cleaned = re.sub(r"\s+", "", value).upper()
    if not re.fullmatch(r"\d{17}[0-9X]", cleaned):
        return False
    if cleaned[:2] not in _VALID_PROVINCE_PREFIXES:
        return False
    try:
        year = int(cleaned[6:10])
        month = int(cleaned[10:12])
        day = int(cleaned[12:14])
        birth = datetime.date(year, month, day)
    except ValueError:
        return False
    if birth.year < 1900 or birth > datetime.date.today():
        return False

    checksum = sum(int(cleaned[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11
    return _ID_CHECK_MAP[checksum] == cleaned[17]


def is_valid_luhn(value: str) -> bool:
    """Validate 16-19 digit bank card number using Luhn mod-10 algorithm."""
    digits = re.sub(r"[\s\-]", "", value)
    if not digits.isdigit() or not (16 <= len(digits) <= 19):
        return False
    # Reject trivial repeated digits like 0000... or 1111...
    if len(set(digits)) == 1:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        num = int(ch)
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def mask_text(text: str, entity_type: str) -> str:
    """Return a masked representation safe for manifests and Agent logs."""
    cleaned = text.strip()
    if not cleaned:
        return "***"

    if entity_type == "CN_ID_CARD":
        compact = re.sub(r"\s+", "", cleaned)
        if len(compact) >= 8:
            return f"{compact[:4]}{'*' * (len(compact) - 8)}{compact[-4:]}"
        return "*" * len(compact)

    if entity_type == "CN_PHONE":
        digits = re.sub(r"\D", "", cleaned)
        if len(digits) >= 7:
            return f"{digits[:3]}{'*' * (len(digits) - 7)}{digits[-4:]}"
        return "*" * len(cleaned)

    if entity_type in {"CN_BANK_CARD", "CN_POLICY_NO", "CN_MEDICAL_CARD"}:
        if len(cleaned) > 6:
            return f"{cleaned[:3]}{'*' * (len(cleaned) - 6)}{cleaned[-3:]}"
        if len(cleaned) > 2:
            return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"
        return "*" * len(cleaned)

    if entity_type == "EMAIL":
        if "@" in cleaned:
            local, domain = cleaned.split("@", 1)
            prefix = local[:1] if local else "*"
            return f"{prefix}***@{domain}"
        return "***"

    if entity_type == "PERSON":
        if len(cleaned) <= 1:
            return "*"
        if len(cleaned) == 2:
            return f"{cleaned[0]}*"
        return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"

    if entity_type == "LOC":
        if len(cleaned) <= 3:
            return f"{cleaned[0]}**"
        return f"{cleaned[:3]}***"

    if len(cleaned) <= 2:
        return "*" * len(cleaned)
    return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"


class ChineseIdCardRecognizer(PatternRecognizer):
    """Presidio recognizer for 18-digit Chinese ID cards with GB 11643-1999 validation."""

    PATTERNS = [
        Pattern(
            name="cn_id_18",
            regex=r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx])(?!\d)",
            score=0.95,
        )
    ]

    def __init__(self) -> None:
        super().__init__(
            supported_entity="CN_ID_CARD",
            patterns=self.PATTERNS,
            supported_language="zh",
            name="ChineseIdCardRecognizer",
        )

    def validate_result(self, pattern_text: str) -> bool:
        return is_valid_cn_id_card(pattern_text)


class ChineseBankCardRecognizer(PatternRecognizer):
    """Presidio recognizer for 16-19 digit bank cards with Luhn check."""

    PATTERNS = [
        Pattern(
            name="cn_bank_card_compact",
            regex=r"(?<!\d)([3-6]\d{15,18})(?!\d)",
            score=0.85,
        ),
        Pattern(
            name="cn_bank_card_spaced",
            regex=r"(?<!\d)([3-6]\d{3}(?:[-\s]\d{4}){3}(?:[-\s]\d{1,4})?)(?!\d)",
            score=0.85,
        ),
    ]

    def __init__(self) -> None:
        super().__init__(
            supported_entity="CN_BANK_CARD",
            patterns=self.PATTERNS,
            supported_language="zh",
            name="ChineseBankCardRecognizer",
        )

    def validate_result(self, pattern_text: str) -> bool:
        compact = re.sub(r"[\s\-]", "", pattern_text)
        if len(compact) == 18 and is_valid_cn_id_card(compact):
            return False
        return is_valid_luhn(pattern_text)


class GroupPatternRecognizer(EntityRecognizer):
    """Custom recognizer extracting a specific regex capture group and trimming stop suffixes."""

    def __init__(self, rules: Iterable[RegexRuleConfig]) -> None:
        self._compiled_rules: list[tuple[RegexRuleConfig, re.Pattern[str]]] = [
            (rule, re.compile(rule.pattern)) for rule in rules
        ]
        supported_entities = sorted({rule.entity_type for rule, _ in self._compiled_rules})
        super().__init__(
            supported_entities=supported_entities or ["PERSON"],
            supported_language="zh",
            name="GroupPatternRecognizer",
        )

    def load(self) -> None:  # pragma: no cover - no external state to load
        return None

    def analyze(self, text: str, entities: list[str], nlp_artifacts=None) -> list[RecognizerResult]:
        results: list[RecognizerResult] = []
        wanted = set(entities) if entities else set(self.supported_entities)

        for rule, regex in self._compiled_rules:
            if rule.entity_type not in wanted:
                continue
            for match in regex.finditer(text):
                grp = rule.capture_group if rule.capture_group <= match.re.groups else 0
                start, end = match.span(grp)
                if start < 0 or end <= start:
                    continue
                end = self._trim_stop_suffixes(text, start, end, rule.stop_suffixes)
                while start < end and text[start].isspace():
                    start += 1
                while end > start and text[end - 1].isspace():
                    end -= 1
                if end <= start:
                    continue

                explanation = AnalysisExplanation(
                    recognizer=self.name,
                    original_score=rule.score,
                    textual_explanation=rule.description or f"Matched rule {rule.entity_type}",
                )
                results.append(
                    RecognizerResult(
                        entity_type=rule.entity_type,
                        start=start,
                        end=end,
                        score=rule.score,
                        analysis_explanation=explanation,
                    )
                )
        return results

    @staticmethod
    def _trim_stop_suffixes(text: str, start: int, end: int, stop_suffixes: list[str]) -> int:
        if not stop_suffixes:
            return end
        snippet = text[start:end]
        earliest = len(snippet)
        for suffix in stop_suffixes:
            # Look for suffix optionally preceded by whitespace/punctuation or immediately appended
            idx = snippet.find(suffix)
            if idx > 0 and idx < earliest:
                earliest = idx
        trimmed = snippet[:earliest].rstrip(" \t:：,，;；")
        return start + len(trimmed)


class ZhAnalyzer:
    """High-precision Chinese PII analyzer combining Presidio, spaCy NER, and YAML rules."""

    def __init__(
        self,
        config: ZeroLeakConfig | None = None,
        config_path: str | None = None,
        spacy_model: str | None = None,
    ) -> None:
        self.config = config or load_config(config_path=config_path, spacy_model=spacy_model)
        self.spacy_model_name = resolve_spacy_model(spacy_model or self.config.spacy_model)
        self.engine = self._build_engine(self.spacy_model_name)

    def _build_engine(self, model_name: str) -> AnalyzerEngine:
        nlp_config = {
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "zh", "model_name": model_name}],
            "ner_model_configuration": {
                "model_to_presidio_entity_mapping": {
                    "PERSON": "PERSON",
                    "PER": "PERSON",
                    "LOC": "LOC",
                    "GPE": "LOC",
                    "FAC": "LOC",
                    "ORG": "ORG",
                },
                "labels_to_ignore": [
                    "CARDINAL",
                    "DATE",
                    "EVENT",
                    "LAW",
                    "LANGUAGE",
                    "MONEY",
                    "NORP",
                    "ORDINAL",
                    "ORG",
                    "PERCENT",
                    "PRODUCT",
                    "QUANTITY",
                    "TIME",
                    "WORK_OF_ART",
                ],
                "low_score_entity_names": [],
                "low_confidence_score_multiplier": 0.4,
                "default_score": 0.6,
            },
        }
        nlp_engine = NlpEngineProvider(nlp_configuration=nlp_config).create_engine()

        registry = RecognizerRegistry(supported_languages=["zh"])
        spacy_recognizer = SpacyRecognizer(
            supported_language="zh",
            supported_entities=["PERSON", "LOC"],
        )
        registry.add_recognizer(spacy_recognizer)
        registry.add_recognizer(ChineseIdCardRecognizer())
        registry.add_recognizer(ChineseBankCardRecognizer())
        registry.add_recognizer(
            GroupPatternRecognizer([*self.config.regex_rules, *self.config.form_context_rules])
        )

        return AnalyzerEngine(
            nlp_engine=nlp_engine,
            registry=registry,
            supported_languages=["zh"],
            default_score_threshold=self.config.default_score,
        )

    def supported_entities(self) -> list[str]:
        return sorted(self.engine.get_supported_entities(language="zh"))

    def analyze_text(self, text: str, entities: list[str] | None = None) -> list[RawHit]:
        if not text or not text.strip():
            return []

        target_entities = entities or [
            "CN_ID_CARD",
            "CN_PHONE",
            "CN_BANK_CARD",
            "CN_POLICY_NO",
            "CN_MEDICAL_CARD",
            "EMAIL",
            "PERSON",
            "LOC",
        ]

        results = self.engine.analyze(
            text=text,
            language="zh",
            entities=target_entities,
            score_threshold=self.config.default_score,
        )

        # Separate SpacyRecognizer 1-char CJK PERSON hits so adjacent split names (e.g. 2-char split) can merge
        spacy_single_person: list[tuple[int, int, float, str]] = []
        other_items: list[tuple[int, int, str, float, str]] = []

        for res in results:
            if res.entity_type in self.config.excluded_entities:
                continue
            start = res.start
            end = res.end
            while start < end and text[start].isspace():
                start += 1
            while end > start and text[end - 1].isspace():
                end -= 1
            if end <= start:
                continue

            source = (
                res.recognition_metadata.get("recognizer_name")
                if res.recognition_metadata
                else None
            ) or (res.analysis_explanation.recognizer if res.analysis_explanation else "unknown")

            matched_clean = text[start:end]
            if (
                source == "SpacyRecognizer"
                and res.entity_type == "PERSON"
                and _SINGLE_CJK_CHAR_RE.match(matched_clean)
            ):
                spacy_single_person.append((start, end, float(res.score), source))
            else:
                other_items.append((start, end, res.entity_type, float(res.score), source))

        merged_single_person = self._merge_adjacent_single_cjk_persons(spacy_single_person)
        all_items = other_items + [
            (s, e, "PERSON", sc, src) for s, e, sc, src in merged_single_person
        ]

        candidates: list[RawHit] = []
        for start, end, entity_type, score, source in all_items:
            matched_clean = text[start:end]
            if not matched_clean or matched_clean in self.config.ignore_terms:
                continue

            if entity_type == "PERSON":
                if is_label_fragment(matched_clean, self.config.context_exclusion_keywords):
                    continue
                if any(kw in matched_clean for kw in self.config.context_exclusion_keywords):
                    continue

            if source == "SpacyRecognizer":
                if not self._is_valid_spacy_hit(text, start, end, entity_type):
                    continue
            elif entity_type == "PERSON" and len(matched_clean) < 2:
                continue

            candidates.append(
                RawHit(
                    start=start,
                    end=end,
                    text=matched_clean,
                    entity_type=entity_type,
                    score=round(score, 4),
                    enabled=True,
                    skip_reason=None,
                    source=source,
                )
            )

        resolved = self._resolve_overlaps(candidates)
        for hit in resolved:
            skip_reason = self._check_context_exclusion(text, hit)
            if skip_reason:
                hit.enabled = False
                hit.skip_reason = skip_reason
        return resolved

    @staticmethod
    def _merge_adjacent_single_cjk_persons(
        items: list[tuple[int, int, float, str]],
    ) -> list[tuple[int, int, float, str]]:
        """Merge immediately adjacent 1-char CJK SpacyRecognizer PERSON hits (length <= 4)."""
        if not items:
            return []
        ordered = sorted(items, key=lambda x: (x[0], x[1]))
        merged: list[tuple[int, int, float, str]] = [ordered[0]]
        for start, end, score, source in ordered[1:]:
            p_start, p_end, p_score, p_source = merged[-1]
            if start == p_end and (end - p_start) <= 4:
                merged[-1] = (p_start, end, min(p_score, score), p_source)
            else:
                merged.append((start, end, score, source))
        # Discard any remaining unmerged 1-char hits
        return [item for item in merged if (item[1] - item[0]) >= 2]

    @staticmethod
    def _is_valid_spacy_hit(text: str, start: int, end: int, entity_type: str) -> bool:
        """Apply precision guardrails on SpacyRecognizer PERSON and LOC hits."""
        matched = text[start:end]
        if entity_type == "PERSON":
            if len(matched) < 2:
                return False
            if _PERSON_INVALID_CHARS_RE.search(matched):
                return False
            if not _CJK_CHAR_RE.search(matched):
                return _is_valid_latin_person_name(matched)
            if _MEDICAL_PERSON_REJECT_RE.search(matched):
                return False
            line_start = text.rfind("\n", 0, start) + 1
            line_prefix = text[line_start:start]
            hist_matches = list(_CLINICAL_HISTORY_CONTEXT_RE.finditer(line_prefix))
            kin_matches = list(_KINSHIP_PREFIX_RE.finditer(line_prefix))
            last_clin_end = max(
                [m.end() for m in hist_matches] + [m.end() for m in kin_matches],
                default=-1,
            )
            if last_clin_end >= 0:
                pos_matches = list(_POSITIVE_EXPLICIT_LABEL_RE.finditer(line_prefix))
                last_pos_end = max((m.end() for m in pos_matches), default=-1)
                if last_pos_end < last_clin_end:
                    return False
            return True

        if entity_type == "LOC":
            if len(matched) < 4 or not _CJK_CHAR_RE.search(matched):
                return False
            line_end = text.find("\n", end)
            if line_end == -1:
                line_end = len(text)
            lookahead = text[start : min(line_end, end + 12)]
            if (
                any(suffix in lookahead for suffix in _LOC_ORG_SUFFIXES)
                and not _LOC_BUILDING_MARKERS_RE.search(matched)
            ):
                return False
            if not _LOC_ADDR_INDICATORS_RE.search(matched):
                return False
            return True

        return True

    @staticmethod
    def _source_priority(source: str) -> int:
        if source in _PRIORITY_STRONG_RULES:
            return 3
        if source in _PRIORITY_REGEX_RULES:
            return 2
        return 1

    def _resolve_overlaps(self, hits: list[RawHit]) -> list[RawHit]:
        """Deduplicate and resolve overlapping spans by recognizer priority, score, and length."""
        ordered = sorted(
            hits,
            key=lambda h: (
                self._source_priority(h.source),
                h.score,
                h.end - h.start,
            ),
            reverse=True,
        )
        kept: list[RawHit] = []
        for candidate in ordered:
            overlaps = any(
                not (candidate.end <= existing.start or candidate.start >= existing.end)
                for existing in kept
            )
            if not overlaps:
                kept.append(candidate)
        kept.sort(key=lambda h: (h.start, h.end))
        return kept

    def check_prefix_exclusion(self, prefix: str) -> str | None:
        """Return exclusion reason if `prefix` ends closer to an exclusion keyword/role than a subject label."""
        if not prefix:
            return None

        if _POSITIVE_PREFIX_END_RE.search(prefix):
            return None

        best_excl_pos = -1
        best_excl_kw: str | None = None
        for kw in self.config.context_exclusion_keywords:
            pos = prefix.rfind(kw)
            if pos > best_excl_pos:
                best_excl_pos = pos
                best_excl_kw = kw

        if best_excl_kw is None:
            role = _match_morphological_staff_role(prefix)
            return f"context_excluded:{role}" if role is not None else None

        # If a positive subject label appears closer to the entity than the exclusion keyword,
        # keep the entity enabled (e.g., "主检医师：王建国 患者：林知秋").
        # Do not let "姓名" override if immediately attached to the exclusion keyword (e.g. "医生姓名:").
        best_pos_label = -1
        for label in _POSITIVE_SUBJECT_LABELS:
            pos = prefix.rfind(label)
            if label == "姓名" and pos == best_excl_pos + len(best_excl_kw):
                continue
            if pos > best_pos_label:
                best_pos_label = pos

        if best_pos_label > best_excl_pos:
            return None

        return f"context_excluded:{best_excl_kw}"

    def check_label_only_exclusion(self, label_text: str) -> str | None:
        """Check whether a standalone left-side label ends with an exclusion keyword or staff role."""
        if _POSITIVE_PREFIX_END_RE.search(label_text):
            return None
        cleaned = label_text.rstrip(" \t:：;；")
        if not cleaned:
            return None
        stem = re.sub(r"(?:签名|签字|姓名)$", "", cleaned)
        for label in _POSITIVE_SUBJECT_EXTENDED:
            if cleaned.endswith(label) or (stem and stem.endswith(label)):
                if label == "姓名":
                    matched_staff_kw = next(
                        (kw for kw in self.config.context_exclusion_keywords if stem.endswith(kw)),
                        None,
                    )
                    if matched_staff_kw is not None:
                        return f"context_excluded:{matched_staff_kw}"
                return None

        matched_kw: str | None = None
        for target in (cleaned, stem):
            if not target:
                continue
            for kw in self.config.context_exclusion_keywords:
                if target.endswith(kw):
                    if matched_kw is None or len(kw) > len(matched_kw):
                        matched_kw = kw
        if matched_kw is not None:
            return f"context_excluded:{matched_kw}"

        role = _match_morphological_staff_role(label_text)
        return f"context_excluded:{role}" if role is not None else None

    def _check_context_exclusion(self, text: str, hit: RawHit) -> str | None:
        if hit.entity_type not in self.config.context_exclusion_entity_types:
            return None

        line_start = text.rfind("\n", 0, hit.start) + 1
        window_start = max(line_start, hit.start - self.config.lookback_chars)
        prefix = text[window_start : hit.start]

        reason = self.check_prefix_exclusion(prefix)
        if reason is not None:
            return reason

        # Check immediately preceding non-empty line if entity is at the start of its line
        if not prefix.strip() and line_start > 0:
            cursor = line_start - 1
            while cursor > 0 and text[cursor - 1] == "\n":
                cursor -= 1
            if cursor > 0:
                prev_line_start = text.rfind("\n", 0, cursor) + 1
                prev_line = text[prev_line_start:cursor]
                prev_tail = prev_line[-(self.config.lookback_chars + 4) :]
                prev_rstrip = prev_tail.rstrip()
                if (
                    prev_rstrip.endswith((":", "：", ";", "；"))
                    or prev_tail.strip() in self.config.context_exclusion_keywords
                ):
                    prev_reason = self.check_label_only_exclusion(prev_tail)
                    if prev_reason is not None:
                        return prev_reason

        # Check same-line trailing professional titles (e.g. "总检医师；", "王建国医师")
        line_end = text.find("\n", hit.end)
        if line_end == -1:
            line_end = len(text)
        suffix = text[hit.end : min(line_end, hit.end + 8)].lstrip(" \t")
        for kw in self.config.context_exclusion_trailing_keywords:
            if suffix.startswith(kw):
                return f"context_excluded_suffix:{kw}"

        return None
