# ZeroLeak 场景插件开发指南 (`docs/scenarios.md`)

ZeroLeak 采用 **“通用基线 (`base`) + 可插拔场景插件 (`scenarios`)”** 架构。
通用基线 ([`configs/rules_zh.yaml`](../configs/rules_zh.yaml)) 负责中国大陆通用 PII（18 位身份证、银行卡、手机号、邮箱、通用姓名/住址）以及基础的审签/经办人防误伤机制；各行业或文档类型（体检报告、商业保单、法律合同、财务发票、个人简历等）均以独立插件形式存放，新增场景**只需放入一个 `.yaml` 或 `.py` 文件，无需修改核心源码**。

---

## 一、快速上手：如何使用场景

### 1. 查看已加载的场景插件

```bash
zeroleak scenarios list
zeroleak scenarios show finance
zeroleak scenarios list --json
```

### 2. 指定场景进行扫描或脱敏

```bash
# 默认模式：auto 根据文档文本自动识别匹配的场景（OCR 仅运行一次），未命中时回退为 base
zeroleak scan report.pdf --open-preview

# 若对自动判定不满意，可手动指定单个或多个场景重跑（始终自动叠加 base 基线）
zeroleak scan lease.pdf -s contract --open-preview
zeroleak scan invoice.pdf -s finance,contract

# 仅使用通用基线（不加载任何行业插件）
zeroleak scan plain.pdf -s base

# 启用所有已发现的场景插件
zeroleak scan mixed.pdf -s all
```

### 3. 加载自定义目录中的插件

```bash
# 通过 CLI 参数临时加载（可多次传入）
zeroleak scan doc.pdf --scenarios-dir ./my_scenarios -s campus

# 或通过环境变量持久化（多路径用 ':' 分隔）
export ZEROLEAK_SCENARIOS_DIR="/path/to/team_scenarios"
export ZEROLEAK_SCENARIOS="auto"   # 可选：修改默认场景选择策略
```

或者直接将插件文件放到默认用户目录 `~/.config/zeroleak/scenarios/`，ZeroLeak 会自动发现。

---

## 二、内置场景一览

| 场景名 (`name`) | 文件 | 核心识别实体 | 主要排除角色/术语 |
| :--- | :--- | :--- | :--- |
| `medical` | `configs/scenarios/medical.yaml` | `CN_MEDICAL_CARD`（医保卡/病历号/体检号/诊疗号）、受检者/患者姓名 | 主检/总检/审核医师、护士、技师、临床术语与家族史 |
| `insurance` | `configs/scenarios/insurance.yaml` | `CN_POLICY_NO`（保单号/合同号）、投保人/被保险人/受益人 | 核保人、业务员、理赔员、保险公司 |
| `contract` | `configs/scenarios/contract.yaml` | `CN_CONTRACT_NO`、`CN_CASE_NO`（案号）、法定代表人/承租人/当事人、送达地址 | 律师、公证员、法官、仲裁员、法院/律所 |
| `finance` | `configs/scenarios/finance.py` | `CN_USCC`（GB 32100-2015 模 31 校验）、`CN_INVOICE_NO`、`CN_BANK_ACCOUNT`、`CN_TAX_ID`、户名/收付款人 | 开票人、复核人、会计、出纳、柜员、客户经理 |
| `resume` | `configs/scenarios/resume.yaml` | `WECHAT_ID`、`QQ_NUMBER`、`SOCIAL_URL`（GitHub/Gitee/LinkedIn）、候选人姓名、现居地 | 面试官、内推人、HR、导师、教授 |

> 所有内置场景均按平等插件对待（`default_enabled: false`），默认由 `auto` 模式按文档内容动态激活；若用户或团队希望某个自定义插件在未传 `-s` 时也始终固定叠加，可在该插件中设置 `default_enabled: true`。

---

## 三、方式 A：编写单文件 YAML 插件（推荐，90% 场景适用）

在 `configs/scenarios/` 或 `~/.config/zeroleak/scenarios/` 下新建 `<name>.yaml` 即可。

### 完整字段说明

```yaml
# 元数据
name: campus                       # 必填（缺省取文件名），小写字母/数字/下划线；不可为 base/none/all/auto
display_name: 校园教务档案          # 展示名称
description: 学生档案、成绩单脱敏   # 一句话描述
version: "1.0"
default_enabled: false             # true 表示未传 -s 时默认启用

# 自动识别配置（供 --scenario auto 使用）
auto_detect_min_hits: 2            # 至少命中几个关键词才触发本场景
auto_detect_keywords:
  - 学号
  - 学院
  - 辅导员

# 实体元信息（掩码风格与跨页传播开关）
entities:
  CN_STUDENT_ID:
    description: 学生学号
    mask_style: keep_3_3           # 可选: id_card | phone | email | person | loc | keep_4_4 | keep_3_3 | keep_2_2 | keep_1_1 | all_stars
    propagate: true                # true 表示首轮高置信命中后，跨页回召裸出现的同一编号

# 若某个场景确实需要脱敏公司/机构名（如 ORG），可取消基线排除：
# included_entities:
#   - ORG
# 若需要额外屏蔽某些实体类型：
# excluded_entities:
#   - LOC

# 正面主语标签（出现于人名前时，保护其不被前置排除词误杀，且用于辅助表单切分）
positive_subject_labels:
  - 学生姓名
  - 研究生姓名

# 已知表单标签（用于原生 PDF 与 OCR 同行“左标签 -> 右数值”跨列拼接）
known_form_labels:
  - 学号
  - 学生姓名

# 上下文误伤排除
context_exclusions:
  entity_types:
    - PERSON
    - LOC
  keywords:                        # 向前追溯 12 字命中这些关键词则标记 enabled: false
    - 辅导员
    - 班主任
    - 教务员
  trailing_keywords:               # 人名紧随这些后缀时跳过（如 "王建国老师"）
    - 老师
    - 教授
  staff_role_patterns:             # 可选：自定义形态学角色正则（group 1 为角色名）
    - "((?:[\\u4e00-\\u9fff]{0,3}(?:辅导员|讲师)))(?:签名|签字|姓名)?[ \\t:：;；]*$"

# NER 常见误报忽略词
ignore_terms:
  - 必修课
  - 选修课
  - 绩点

# spaCy NER 精度守卫
spacy_guardrails:
  person_reject_patterns:          # 匹配到该正则的中文 PERSON 候选直接丢弃
    - "(?:学院|专业)$"
  person_reject_latin_phrases:     # 忽略特定英文短语
    - "grade point"
  person_reject_context_patterns:  # 行前缀出现这些上下文（且无更近正面标签）时丢弃 NER PERSON
    - "(?:课程名称|导师评语)"
  loc_org_suffixes:                # 紧随这些后缀且无门牌号的 LOC 候选视为机构地址片段并丢弃
    - 大学
    - 学院

# 正则规则（默认提取 capture_group，保留标签本身）
regex_rules:
  - entity_type: CN_STUDENT_ID
    description: 学号规则
    pattern: "(?:学号)[ \\t]*[:：][ \\t]*([A-Za-z0-9]{8,14})"
    capture_group: 1
    score: 0.92

# 表单上下文规则（支持 stop_suffixes 截断粘连字段）
form_context_rules:
  - entity_type: PERSON
    description: 学生姓名
    pattern: "(?:学生姓名)[ \\t]*[:：][ \\t]*([\\u4e00-\\u9fff·]{2,6})"
    capture_group: 1
    score: 0.90
    stop_suffixes:
      - 学号
      - 性别
      - 专业
```

---

## 四、方式 B：编写单文件 Python 插件（需要自定义校验码或钩子时）

当场景需要数学校验（如模 31 校验码）、动态过滤、或自定义掩码逻辑时，只需放一个 `.py` 文件（参考内置的 [`configs/scenarios/finance.py`](../configs/scenarios/finance.py)）。

文件只需继承 `zeroleak.ScenarioPlugin` 并定义你的子类（或导出 `PLUGIN` / `get_plugin()`），即可自动被发现：

```python
from presidio_analyzer import Pattern, PatternRecognizer
from zeroleak import EntitySpec, ScenarioPlugin


class MyCodeRecognizer(PatternRecognizer):
    def __init__(self) -> None:
        super().__init__(
            supported_entity="MY_CODE",
            patterns=[Pattern(name="my_code", regex=r"MC-\d{8}", score=0.95)],
            supported_language="zh",
            name="MyCodeRecognizer",
        )

    def validate_result(self, pattern_text: str) -> bool:
        return not pattern_text.endswith("0000")


class MyCustomScenario(ScenarioPlugin):
    def __init__(self) -> None:
        super().__init__(
            name="my_custom",
            display_name="自定义校验场景",
            entities={
                "MY_CODE": EntitySpec("MY_CODE", "自定义编码", mask_style="keep_3_3", propagate=True)
            },
        )

    def get_recognizers(self):
        return [MyCodeRecognizer()]

    def filter_hit(self, text, hit):
        # 返回 False 可在冲突消解前直接丢弃误报
        return True

    def check_exclusion(self, text, hit):
        # 返回非空字符串可将命中标记为 enabled=False（skip_reason 为返回值）
        return None

    def mask_value(self, text, entity_type):
        # 返回自定义掩码字符串，或返回 None 走 EntitySpec.mask_style
        return None
```

---

## 五、方式 C：通过第三方 Python 包（`entry_points`）分发

第三方库可在 `pyproject.toml` 中声明 `zeroleak.scenarios` 入口点，安装到同一 Python 环境后即可被 `zeroleak` 自动加载：

```toml
[project.entry-points."zeroleak.scenarios"]
my_domain = "my_pkg.zeroleak_plugin:MyDomainScenario"
```

---

## 六、插件发现优先级与热覆盖规则

当多个来源存在同名（`name` 相同）场景时，**后者覆盖前者**，优先级从低到高为：

1. 内置目录：`configs/scenarios/`
2. 第三方包入口点：`importlib.metadata.entry_points(group="zeroleak.scenarios")`
3. 用户目录：`~/.config/zeroleak/scenarios/`
4. 环境变量目录：`ZEROLEAK_SCENARIOS_DIR`（按路径顺序）
5. CLI/API 显式传入：`--scenarios-dir`（按参数顺序）

> 文件名以 `_` 或 `.` 开头（如 `_template.yaml`、`__init__.py`）会被自动跳过。
