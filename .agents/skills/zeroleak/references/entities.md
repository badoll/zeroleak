# ZeroLeak Supported Entities, Scenarios & Exclusion Rules

ZeroLeak uses a **Base (`configs/rules_zh.yaml`) + Pluggable Scenario (`configs/scenarios/`)** architecture.

## Base Entity Types (`base`)

| Entity Type | Detection Method | Validation | Manifest `masked_text` Example |
| :--- | :--- | :--- | :--- |
| `CN_ID_CARD` | 18-digit regex (`ChineseIdCardRecognizer`) | Province code + birth date + GB 11643-1999 mod-11 checksum | `1101**********6419` |
| `CN_BANK_CARD` | 16–19 digit card regex (`ChineseBankCardRecognizer`) | Luhn mod-10 checksum (excludes valid ID cards) | `622***********2346` |
| `CN_PHONE` | 11-digit Mainland mobile regex (`configs/rules_zh.yaml`) | Prefix `1[3-9]`, optional `+86` stripped from match | `138****5678` |
| `EMAIL` | RFC-like email regex | Standard email format | `a***@example.com` |
| `PERSON` | Form-context rules (`姓名`, `客户姓名`, etc.) + spaCy Chinese NER | Context exclusion lookback | `林*秋` / `张*` |
| `LOC` | Form-context rules (`家庭住址`, `联系地址`, etc.) + spaCy Chinese NER (`LOC`/`GPE`/`FAC`) | Trims sibling field labels (`联系电话`, `邮编`, etc.) | `北京市***` |

## Built-in Scenario Plugins (Auto-Detected by Default)

| Scenario | Domain Entities | Key Exclusions |
| :--- | :--- | :--- |
| `medical` | `CN_MEDICAL_CARD` (`医保卡号`, `病历号`, `体检号`, `诊疗号`), patient/examinee `PERSON` | `医师`, `医生`, `主检`, `审核`, `检验者`, clinical terms & history |
| `insurance` | `CN_POLICY_NO` (`保单号`, `保险单号`, `合同号`), `投保人`/`被保险人`/`受益人` | `核保`, `业务员`, `理赔员`, insurers |
| `contract` | `CN_CONTRACT_NO`, `CN_CASE_NO`, `法定代表人`/`承租人`/`当事人`, `送达地址` | `律师`, `公证员`, `法官`, `仲裁员`, courts/law firms |
| `finance` | `CN_USCC` (GB 32100-2015 mod-31), `CN_INVOICE_NO`, `CN_BANK_ACCOUNT`, `CN_TAX_ID`, account holder | `开票人`, `复核人`, `会计`, `出纳`, `柜员`, `客户经理` |
| `resume` | `WECHAT_ID`, `QQ_NUMBER`, `SOCIAL_URL`, `候选人`, `现居地` | `面试官`, `内推人`, `HR`, `导师`, `教授` |

## Customizing or Extending Scenarios

- **Inspect plugins**: `zeroleak scenarios list --json` and `zeroleak scenarios show <name> --json`.
- **Select scenarios**: Pass `-s <name1,name2>`, `-s auto` (keyword auto-detection), `-s all`, or `-s base`.
- **Add a new scenario**: Drop a `.yaml` or `.py` file into `configs/scenarios/`, `~/.config/zeroleak/scenarios/`, or a directory passed via `--scenarios-dir` (see `docs/scenarios.md`).
- **Per-document adjustments**: Edit `"enabled": true/false` for specific hit IDs in `<name>.manifest.json` between `scan` and `apply`.
