# ZeroLeak Supported Entities & Exclusion Rules

## Supported Entity Types

| Entity Type | Detection Method | Validation | Manifest `masked_text` Example |
| :--- | :--- | :--- | :--- |
| `CN_ID_CARD` | 18-digit regex (`ChineseIdCardRecognizer`) | Province code + birth date + GB 11643-1999 mod-11 checksum | `1101**********6419` |
| `CN_BANK_CARD` | 16–19 digit card regex (`ChineseBankCardRecognizer`) | Luhn mod-10 checksum (excludes valid ID cards) | `622***********2346` |
| `CN_PHONE` | 11-digit Mainland mobile regex (`configs/rules_zh.yaml`) | Prefix `1[3-9]`, optional `+86` stripped from match | `138****5678` |
| `CN_POLICY_NO` | Label-anchored regex (`保单号`, `合同号`, etc.) | Value only (label preserved) | `P20*********234` |
| `CN_MEDICAL_CARD` | Label-anchored regex (`医保卡号`, `病历号`, `体检号`, etc.) | Value only (label preserved) | `YB2*******876` |
| `EMAIL` | RFC-like email regex | Standard email format | `a***@example.com` |
| `PERSON` | Form-context rules (`姓名`, `受检者`, `被保险人`, etc.) + spaCy Chinese NER | Context exclusion lookback | `林*秋` / `张*` |
| `LOC` | Form-context rules (`家庭住址`, `联系地址`, etc.) + spaCy Chinese NER (`LOC`/`GPE`/`FAC`) | Trims sibling field labels (`联系电话`, `邮编`, etc.) | `北京市***` |

## Default False-Positive Exclusions

1. **Organizations (`ORG`)**: Excluded by default (`excluded_entities: ["ORG"]`) so hospital names (e.g. `北京协和医院`) and insurance company names (e.g. `中国平安人寿保险`) remain readable.
2. **Medical & Reviewer Staff Lookback**: For `PERSON` hits, ZeroLeak inspects up to 12 characters prior on the same line. If keywords like `医师`, `医生`, `主检`, `审核`, `复核`, `检验者`, `报告人`, `经办人`, `核保` appear closer than a patient/insured label, the hit is kept in `<name>.manifest.json` with `enabled: false` and `skip_reason: "context_excluded:<keyword>"`.
3. **Clinical Ignore Terms**: Terms such as `阴性`, `阳性`, `未见异常`, `参考范围`, `主检结论` are filtered via `ignore_terms` in `configs/rules_zh.yaml`.

## Customizing Behavior

- **Per-document adjustments**: Edit `"enabled": true/false` for specific hit IDs in `<name>.manifest.json` between `scan` and `apply`.
- **Persistent rule changes**: Edit `configs/rules_zh.yaml` (or pass `--config <path>` to `zeroleak scan` / `redact`).
- **One-step batch mode**: Pass `redact` (or `--entities CN_ID_CARD,CN_PHONE`) when manual preview confirmation is not needed.
