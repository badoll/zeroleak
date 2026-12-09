"""Chinese PII detection engine built on Presidio + spaCy + pluggable Scenario rules."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from pathlib import Path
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

from zeroleak.config import (
    RegexRuleConfig,
    SpacyGuardrails,
    ZeroLeakConfig,
    load_config,
    resolve_spacy_model,
)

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

_DEFAULT_POSITIVE_SUBJECT_LABELS = (
    "姓名",
    "客户姓名",
    "申请人姓名",
    "本人姓名",
    "持卡人姓名",
    "持卡人",
    "本人",
    "申请人",
)
_DEFAULT_KNOWN_FORM_LABELS = (
    "姓名",
    "客户姓名",
    "申请人姓名",
    "本人姓名",
    "持卡人姓名",
    "持卡人",
    "手机号",
    "联系电话",
    "电话",
    "身份证号",
    "身份证",
    "家庭住址",
    "联系地址",
    "通讯地址",
    "现住址",
    "户籍地址",
    "居住地址",
    "住址",
    "地址",
    "电子邮箱",
    "邮箱",
)
_DEFAULT_STAFF_ROLE_PATTERNS = (
    r"((?:[\u4e00-\u9fff]{1,3}(?:员|者)))(?:签名|签字|姓名)?[ \t:：;；]*$",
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
_PERSON_INVALID_CHARS_RE = re.compile(r"[0-9:：/()（）↑↓]")
_LOC_ADDR_INDICATORS_RE = re.compile(
    r"(?:省|市|区|县|镇|乡|村|路|街|道|巷|弄|胡同|号|栋|幢|单元|室|楼|院|社区|花园|小区|家园|广场|大厦|公寓|新村|工业园|科技园|城|园|苑|府|邸|里|庄|湾|居|阁|轩|座|期|家属|宿舍)"
)
_LOC_BUILDING_MARKERS_RE = re.compile(
    r"(?:号|栋|幢|单元|室|楼|院|社区|花园|小区|家园|村|弄|巷|胡同|公寓|家属|宿舍)"
)

_STATIC_DEFAULT_CONFIG: ZeroLeakConfig | None = None


def _get_static_default_config() -> ZeroLeakConfig:
    global _STATIC_DEFAULT_CONFIG
    if _STATIC_DEFAULT_CONFIG is None:
        _STATIC_DEFAULT_CONFIG = load_config(scenarios="all")
    return _STATIC_DEFAULT_CONFIG


def _build_positive_label_patterns(
    labels: Iterable[str],
) -> tuple[re.Pattern[str], re.Pattern[str], list[str]]:
    """Build positive subject end/explicit regexes from configured labels."""
    ordered = sorted({lbl for lbl in labels if lbl}, key=len, reverse=True)
    if not ordered:
        ordered = list(_DEFAULT_POSITIVE_SUBJECT_LABELS)

    # Preserve lookbehind on bare "姓名" so staff suffixes like "医生姓名:" never act as positive subject
    prefix_parts: list[str] = []
    explicit_parts: list[str] = []
    for lbl in ordered:
        if lbl == "姓名":
            prefix_parts.append(r"(?<![\u4e00-\u9fff])姓名")
            explicit_parts.append(r"(?<![\u4e00-\u9fff])姓名")
        else:
            esc = re.escape(lbl)
            prefix_parts.append(f"{esc}(?:签名|签字|姓名)?")
            explicit_parts.append(esc)

    prefix_end_re = re.compile(r"(?:" + "|".join(prefix_parts) + r")[ \t:：;；]*$")
    explicit_re = re.compile(r"(?:" + "|".join(explicit_parts) + r")[ \t]*[:：]")
    return prefix_end_re, explicit_re, ordered


def _compile_staff_role_patterns(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pat in patterns:
        if pat:
            compiled.append(re.compile(pat))
    if not compiled:
        compiled = [re.compile(p) for p in _DEFAULT_STAFF_ROLE_PATTERNS]
    return compiled


def _match_morphological_staff_role(
    text: str,
    *,
    positive_prefix_end_re: re.Pattern[str],
    positive_labels: Iterable[str],
    staff_role_patterns: Iterable[re.Pattern[str]],
) -> str | None:
    """Detect productive Chinese staff-role suffixes (e.g., 导检员, 药师) while protecting subjects."""
    if not text or positive_prefix_end_re.search(text):
        return None
    cleaned = text.rstrip(" \t:：;；")
    if not cleaned:
        return None
    stem = re.sub(r"(?:签名|签字|姓名)$", "", cleaned)
    pos_list = list(positive_labels)
    for label in pos_list:
        if label == "姓名":
            continue
        if cleaned.endswith(label) or (stem and stem.endswith(label)):
            return None

    for pat in staff_role_patterns:
        m = pat.search(text)
        if not m:
            continue
        role = m.group(1) if m.lastindex and m.lastindex >= 1 else m.group(0)
        for label in pos_list:
            if role == label or role.endswith(label):
                return None
        return role
    return None


def _is_valid_latin_person_name(
    matched: str,
    rejected_phrases: set[str] | None = None,
) -> bool:
    """Accept 2-4 word English/Pinyin full names (mixed or all-caps) and reject device/medical tokens."""
    if _LATIN_INVALID_CHARS_RE.search(matched):
        return False
    compact = re.sub(r"[ \t]+", " ", matched.strip())
    if rejected_phrases and compact.lower() in rejected_phrases:
        return False
    return bool(_LATIN_SPACE_NAME_RE.match(compact) or _LATIN_COMMA_NAME_RE.match(compact))


def is_label_fragment(
    text: str,
    extra_keywords: Iterable[str] = (),
    *,
    known_labels: Iterable[str] | None = None,
    staff_role_patterns: Iterable[str] | None = None,
    positive_subject_labels: Iterable[str] | None = None,
) -> bool:
    """Return True if `text` looks like a standalone field label waiting for a right-side value."""
    stripped = text.strip()
    if not stripped or len(stripped) > 20:
        return False
    if stripped.endswith((":", "：", ";", "；")):
        return True

    labels_to_check = known_labels if known_labels is not None else _DEFAULT_KNOWN_FORM_LABELS
    for label in labels_to_check:
        if label and stripped.endswith(label):
            return True
    for kw in extra_keywords:
        if kw and stripped.endswith(kw):
            return True

    pos_re, _, pos_labels = _build_positive_label_patterns(
        positive_subject_labels
        if positive_subject_labels is not None
        else _DEFAULT_POSITIVE_SUBJECT_LABELS
    )
    compiled_staff = _compile_staff_role_patterns(
        staff_role_patterns if staff_role_patterns is not None else _DEFAULT_STAFF_ROLE_PATTERNS
    )
    if (
        _match_morphological_staff_role(
            stripped,
            positive_prefix_end_re=pos_re,
            positive_labels=pos_labels,
            staff_role_patterns=compiled_staff,
        )
        is not None
    ):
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


def _mask_keep(cleaned: str, prefix_len: int, suffix_len: int) -> str:
    min_keep = prefix_len + suffix_len
    if len(cleaned) > min_keep:
        return f"{cleaned[:prefix_len]}{'*' * (len(cleaned) - min_keep)}{cleaned[-suffix_len:]}"
    if len(cleaned) > 2:
        return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"
    return "*" * len(cleaned)


def mask_text(text: str, entity_type: str, mask_style: str | None = None) -> str:
    """Return a masked representation safe for manifests and Agent logs."""
    cleaned = text.strip()
    if not cleaned:
        return "***"

    style = (mask_style or "default").strip().lower()
    if style == "default":
        if entity_type == "CN_ID_CARD":
            style = "id_card"
        elif entity_type == "CN_PHONE":
            style = "phone"
        elif entity_type in {"CN_BANK_CARD", "CN_POLICY_NO", "CN_MEDICAL_CARD"}:
            style = "keep_3_3"
        elif entity_type == "EMAIL":
            style = "email"
        elif entity_type == "PERSON":
            style = "person"
        elif entity_type == "LOC":
            style = "loc"
        else:
            style = "keep_1_1"

    if style == "id_card":
        compact = re.sub(r"\s+", "", cleaned)
        if len(compact) >= 8:
            return f"{compact[:4]}{'*' * (len(compact) - 8)}{compact[-4:]}"
        return "*" * len(compact)

    if style == "phone":
        digits = re.sub(r"\D", "", cleaned)
        if len(digits) >= 7:
            return f"{digits[:3]}{'*' * (len(digits) - 7)}{digits[-4:]}"
        return "*" * len(cleaned)

    if style == "keep_4_4":
        return _mask_keep(cleaned, 4, 4)

    if style == "keep_3_3":
        return _mask_keep(cleaned, 3, 3)

    if style == "keep_2_2":
        return _mask_keep(cleaned, 2, 2)

    if style == "email":
        if "@" in cleaned:
            local, domain = cleaned.split("@", 1)
            prefix = local[:1] if local else "*"
            return f"{prefix}***@{domain}"
        return "***"

    if style == "person":
        if len(cleaned) <= 1:
            return "*"
        if len(cleaned) == 2:
            return f"{cleaned[0]}*"
        return f"{cleaned[0]}{'*' * (len(cleaned) - 2)}{cleaned[-1]}"

    if style == "loc":
        if len(cleaned) <= 3:
            return f"{cleaned[0]}**"
        return f"{cleaned[:3]}***"

    if style == "all_stars":
        return "*" * len(cleaned)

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
            idx = snippet.find(suffix)
            if idx > 0 and idx < earliest:
                earliest = idx
        trimmed = snippet[:earliest].rstrip(" \t:：,，;；")
        return start + len(trimmed)


class ZhAnalyzer:
    """High-precision Chinese PII analyzer combining Presidio, spaCy NER, and Scenario plugins."""

    def __init__(
        self,
        config: ZeroLeakConfig | None = None,
        config_path: str | Path | None = None,
        spacy_model: str | None = None,
        scenarios: str | Iterable[str] | None = None,
        scenarios_dirs: Iterable[str | Path] | None = None,
    ) -> None:
        self.config = config or load_config(
            config_path=config_path,
            spacy_model=spacy_model,
            scenarios=scenarios,
            scenarios_dirs=scenarios_dirs,
        )
        self.spacy_model_name = resolve_spacy_model(spacy_model or self.config.spacy_model)
        self._positive_prefix_end_re, self._positive_explicit_label_re, self._positive_labels = (
            _build_positive_label_patterns(self.config.positive_subject_labels)
        )
        self._staff_role_res = _compile_staff_role_patterns(self.config.staff_role_patterns)
        self._person_reject_res = [
            re.compile(p) for p in self.config.spacy_guardrails.person_reject_patterns
        ]
        self._person_reject_ctx_res = [
            re.compile(p) for p in self.config.spacy_guardrails.person_reject_context_patterns
        ]
        self._strong_recognizers: set[str] = set(_PRIORITY_STRONG_RULES)
        self.engine = self._build_engine(self.spacy_model_name)

    def _build_engine(self, model_name: str) -> AnalyzerEngine:
        include_org = "ORG" not in self.config.excluded_entities
        labels_to_ignore = [
            "CARDINAL",
            "DATE",
            "EVENT",
            "LAW",
            "LANGUAGE",
            "MONEY",
            "NORP",
            "ORDINAL",
            "PERCENT",
            "PRODUCT",
            "QUANTITY",
            "TIME",
            "WORK_OF_ART",
        ]
        if not include_org:
            labels_to_ignore.append("ORG")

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
                "labels_to_ignore": labels_to_ignore,
                "low_score_entity_names": [],
                "low_confidence_score_multiplier": 0.4,
                "default_score": 0.6,
            },
        }
        nlp_engine = NlpEngineProvider(nlp_configuration=nlp_config).create_engine()

        registry = RecognizerRegistry(supported_languages=["zh"])
        spacy_entities = ["PERSON", "LOC", "ORG"] if include_org else ["PERSON", "LOC"]
        spacy_recognizer = SpacyRecognizer(
            supported_language="zh",
            supported_entities=spacy_entities,
        )
        registry.add_recognizer(spacy_recognizer)
        registry.add_recognizer(ChineseIdCardRecognizer())
        registry.add_recognizer(ChineseBankCardRecognizer())
        registry.add_recognizer(
            GroupPatternRecognizer([*self.config.regex_rules, *self.config.form_context_rules])
        )

        for plugin in self.config.scenario_plugins:
            for recognizer in plugin.get_recognizers():
                self._strong_recognizers.add(recognizer.name)
                registry.add_recognizer(recognizer)

        return AnalyzerEngine(
            nlp_engine=nlp_engine,
            registry=registry,
            supported_languages=["zh"],
            default_score_threshold=self.config.default_score,
        )

    def supported_entities(self) -> list[str]:
        return sorted(self.engine.get_supported_entities(language="zh"))

    def mask_text(self, text: str, entity_type: str) -> str:
        """Mask text using active scenario plugin hooks or configured EntitySpec style."""
        for plugin in self.config.scenario_plugins:
            custom = plugin.mask_value(text, entity_type)
            if custom is not None:
                return custom
        spec = self.config.entity_specs.get(entity_type)
        style = spec.mask_style if spec else None
        return mask_text(text, entity_type, mask_style=style)

    def is_label_fragment(self, text: str) -> bool:
        """Instance-aware form label fragment check using active scenario labels."""
        return is_label_fragment(
            text,
            extra_keywords=self.config.context_exclusion_keywords,
            known_labels=self.config.known_form_labels,
            staff_role_patterns=self.config.staff_role_patterns,
            positive_subject_labels=self.config.positive_subject_labels,
        )

    def analyze_text(self, text: str, entities: list[str] | None = None) -> list[RawHit]:
        if not text or not text.strip():
            return []

        target_entities = entities or [
            etype
            for etype in self.supported_entities()
            if etype not in self.config.excluded_entities
        ]

        results = self.engine.analyze(
            text=text,
            language="zh",
            entities=target_entities,
            score_threshold=self.config.default_score,
        )

        # Separate SpacyRecognizer 1-char CJK PERSON hits so adjacent split names can merge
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
                if self.is_label_fragment(matched_clean):
                    continue
                if any(kw in matched_clean for kw in self.config.context_exclusion_keywords):
                    continue

            if source == "SpacyRecognizer":
                if not self._is_valid_spacy_hit(
                    text,
                    start,
                    end,
                    entity_type,
                    guardrails=self.config.spacy_guardrails,
                    positive_explicit_re=self._positive_explicit_label_re,
                    person_reject_res=self._person_reject_res,
                    person_reject_ctx_res=self._person_reject_ctx_res,
                ):
                    continue
            elif entity_type == "PERSON" and len(matched_clean) < 2:
                continue

            hit = RawHit(
                start=start,
                end=end,
                text=matched_clean,
                entity_type=entity_type,
                score=round(score, 4),
                enabled=True,
                skip_reason=None,
                source=source,
            )
            if not all(plugin.filter_hit(text, hit) for plugin in self.config.scenario_plugins):
                continue
            candidates.append(hit)

        resolved = self._resolve_overlaps(candidates)
        for hit in resolved:
            skip_reason = self._check_context_exclusion(text, hit)
            if not skip_reason:
                for plugin in self.config.scenario_plugins:
                    skip_reason = plugin.check_exclusion(text, hit)
                    if skip_reason:
                        break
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
        return [item for item in merged if (item[1] - item[0]) >= 2]

    @staticmethod
    def _is_valid_spacy_hit(
        text: str,
        start: int,
        end: int,
        entity_type: str,
        *,
        guardrails: SpacyGuardrails | None = None,
        positive_explicit_re: re.Pattern[str] | None = None,
        person_reject_res: list[re.Pattern[str]] | None = None,
        person_reject_ctx_res: list[re.Pattern[str]] | None = None,
    ) -> bool:
        """Apply precision guardrails on SpacyRecognizer PERSON and LOC hits."""
        if guardrails is None:
            default_cfg = _get_static_default_config()
            guardrails = default_cfg.spacy_guardrails
            if positive_explicit_re is None:
                _, positive_explicit_re, _ = _build_positive_label_patterns(
                    default_cfg.positive_subject_labels
                )
        if person_reject_res is None:
            person_reject_res = [re.compile(p) for p in guardrails.person_reject_patterns]
        if person_reject_ctx_res is None:
            person_reject_ctx_res = [
                re.compile(p) for p in guardrails.person_reject_context_patterns
            ]
        if positive_explicit_re is None:
            _, positive_explicit_re, _ = _build_positive_label_patterns(
                _DEFAULT_POSITIVE_SUBJECT_LABELS
            )

        matched = text[start:end]
        if entity_type == "PERSON":
            if len(matched) < 2:
                return False
            if _PERSON_INVALID_CHARS_RE.search(matched):
                return False
            if not _CJK_CHAR_RE.search(matched):
                return _is_valid_latin_person_name(
                    matched, rejected_phrases=guardrails.person_reject_latin_phrases
                )
            if any(pat.search(matched) for pat in person_reject_res):
                return False

            if person_reject_ctx_res:
                line_start = text.rfind("\n", 0, start) + 1
                line_prefix = text[line_start:start]
                ctx_ends = [
                    m.end()
                    for pat in person_reject_ctx_res
                    for m in pat.finditer(line_prefix)
                ]
                last_ctx_end = max(ctx_ends, default=-1)
                if last_ctx_end >= 0:
                    pos_matches = list(positive_explicit_re.finditer(line_prefix))
                    last_pos_end = max((m.end() for m in pos_matches), default=-1)
                    if last_pos_end < last_ctx_end:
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
                any(suffix in lookahead for suffix in guardrails.loc_org_suffixes)
                and not _LOC_BUILDING_MARKERS_RE.search(matched)
            ):
                return False
            if not _LOC_ADDR_INDICATORS_RE.search(matched):
                return False
            return True

        return True

    def _source_priority(self, source: str) -> int:
        if source in self._strong_recognizers:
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

        if self._positive_prefix_end_re.search(prefix):
            return None

        best_excl_pos = -1
        best_excl_kw: str | None = None
        for kw in self.config.context_exclusion_keywords:
            pos = prefix.rfind(kw)
            if pos > best_excl_pos:
                best_excl_pos = pos
                best_excl_kw = kw

        if best_excl_kw is None:
            role = _match_morphological_staff_role(
                prefix,
                positive_prefix_end_re=self._positive_prefix_end_re,
                positive_labels=self._positive_labels,
                staff_role_patterns=self._staff_role_res,
            )
            return f"context_excluded:{role}" if role is not None else None

        best_pos_label = -1
        for label in self._positive_labels:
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
        if self._positive_prefix_end_re.search(label_text):
            return None
        cleaned = label_text.rstrip(" \t:：;；")
        if not cleaned:
            return None
        stem = re.sub(r"(?:签名|签字|姓名)$", "", cleaned)
        for label in self._positive_labels:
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

        role = _match_morphological_staff_role(
            label_text,
            positive_prefix_end_re=self._positive_prefix_end_re,
            positive_labels=self._positive_labels,
            staff_role_patterns=self._staff_role_res,
        )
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
