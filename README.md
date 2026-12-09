# ZeroLeak

[![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)](pyproject.toml)
[![Offline](https://img.shields.io/badge/mode-100%25%20offline-green.svg)](#核心特性)
[![Scenarios](https://img.shields.io/badge/scenarios-pluggable%20plugins-purple.svg)](docs/scenarios.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

面向中文 PDF 与图片的**本地离线物理级真脱敏** CLI 工具与标准 Agent Skill — 支持自动场景识别、单文件插件扩展（体检/保单/合同/财务发票/简历）与脱敏后零泄漏复检。

> [核心特性](#核心特性) · [快速安装](#环境要求与快速安装) · [使用指南](#使用指南) · [CLI 参数参考](#cli-命令与参数完整参考) · [场景插件扩展](#支持的实体类型与场景插件) · [隐私边界](#agent-隐私边界与防原文件泄漏) · [目录结构](#目录结构与开发测试)

---

## 核心特性

- **物理级不可还原真脱敏**：原生 PDF 底层抹除字符绘制指令并清理未引用对象；扫描件与图片按像素级纯黑涂抹并替换原扫描页面流，而非仅仅盖一层黑色矩形。
- **脱敏后自动零泄漏校验**：`apply` / `redact` 完成后自动重读输出文件，验证敏感剪裁区文本为空、涂黑像素生效且经二次 OCR 无哈希泄漏（`leaked_terms == 0`）。
- **两阶段安全流（默认）**：先 `scan` 生成黄色高亮预览与掩码清单（仅含 `masked_text` 掩码，不落盘明文），确认无误后再 `apply` 擦除；同时提供 `redact` 一步直出模式。
- **可插拔场景引擎 + 默认 `auto` 自动识别**：[通用基线](configs/rules_zh.yaml) 覆盖身份证（GB 11643-1999）、银行卡（Luhn）、手机号、邮箱与通用姓名/住址；内置 [5 个领域插件](configs/scenarios/)（`medical`、`insurance`、`contract`、`finance`、`resume`），新增场景只需放一个 `.yaml` 或 `.py` 文件。
- **纯本地离线与 Agent 友好**：基于 `uv` + Python 3.11 单栈离线运行；全命令支持 `--json` 掩码输出，内置标准 `.agents/skills/zeroleak/` 与 `PreToolUse` 隐私拦截 Hook。

---

## 环境要求与快速安装

- **操作系统**：macOS（Apple Silicon / Intel）或 Linux
- **工具链**：`uv`（若未安装，`install.sh` 将自动安装）+ Python 3.11（由 `uv` 自动拉取锁定）

```bash
git clone git@github.com:badoll/zeroleak.git
cd zeroleak

# 完整安装（默认下载高精度中文模型 zh_core_web_trf，并注册全局 CLI 与 Skill）
./scripts/install.sh

# 或轻量安装（使用 zh_core_web_md，体积更小、下载更快）
./scripts/install.sh --lite
```

| 安装方式 / 参数 | 说明 |
| :--- | :--- |
| `./scripts/install.sh`（或 `make setup`） | 完整安装：创建 `.venv`、预热 `zh_core_web_trf` 与 PaddleOCR、注册 `~/.local/bin/zeroleak` 及全局 Skill |
| `./scripts/install.sh --lite`（或 `make setup-lite`） | 轻量安装：使用 `zh_core_web_md` 替代 `zh_core_web_trf` |
| `--no-global-skill` | 跳过在 `${SKILLS_DIR:-$HOME/.agents/skills}/zeroleak` 创建全局 Skill 软链 |

> 请确保 `~/.local/bin` 在 `PATH` 中；若不修改 `PATH`，也可以在仓库目录下使用 `uv run --no-sync zeroleak ...` 运行。

---

## 使用指南

### 1. 检查运行环境 (`doctor`)

```bash
zeroleak doctor
zeroleak doctor --json
```

核验基础规则文件、已发现的场景插件、spaCy 中文模型、PaddleOCR 离线权重及 PyMuPDF 内存真擦除自检是否全部就绪。

---

### 2. 两阶段安全脱敏（推荐，防止误伤）

#### 第 1 步：扫描生成预览与掩码清单

```bash
# 默认模式（auto 自动识别文档所属场景），并在系统默认应用中打开高亮预览
zeroleak scan report.pdf --open-preview

# 指定输出目录并输出 JSON（适合脚本或 Agent 调用）
zeroleak scan report.pdf -o ./out --open-preview --json

# 若自动判定不符合预期，可显式指定单个或多个场景重跑（也可只用 base）
zeroleak scan lease.pdf -s contract --open-preview
zeroleak scan invoice.pdf -s finance,contract --open-preview
```

执行后会在输出目录（默认与原文件同目录）生成两个文件，并在终端面板（以及 JSON 中的 `scenarios` / `scenario_mode` / `auto_detected_scenarios`）明确告知本次自动判定的场景及命中关键词；如果觉得判定不合适，可按提示加 `-s <场景名>` 重跑：
- `<文件名>.preview.pdf` / `.preview.png`：黄色半透明高亮标出待擦除区域与编号（`#1`），灰色标出自动跳过的项目（`#8(skip)`，如主检医师）。
- `<文件名>.manifest.json`：仅保存 `masked_text` 掩码、坐标、`text_sha256`、`scenarios` 与 `enabled` 开关，不落盘完整明文。

终端输出示例（仅展示脱敏掩码与自动场景判定）：

```text
╭────────────────────── ZeroLeak Scan Summary (v0.1.0) ───────────────────────╮
│ #1  PERSON           林*秋               Page 1  native  YES                │
│ #2  CN_ID_CARD       1101**********6419  Page 1  native  YES                │
│ #4  CN_MEDICAL_CARD  YB2******876        Page 1  native  YES                │
│ #6  PERSON           王*国               Page 1  native  NO   context_excl… │
│ #9  CN_POLICY_NO     P20*********234     Page 2  ocr     YES                │
╰─────────────────────────────────────────────────────────────────────────────╯
╭───────────────────── Next Step: Review Preview & Apply ─────────────────────╮
│ Scenarios:     base, medical, insurance (auto)                              │
│ Auto-Detect:   medical (命中: 体检报告, 主检医师, 审核医生, 医保卡号, 医院); │
│                insurance (命中: 保单号, 电子保单, 被保险人)                  │
│ Tip:           如自动判定不合适，可用 -s <场景名> 重跑（zeroleak scenarios   │
│                list 查看全部场景）                                           │
│ Preview:       ./out/report.preview.pdf                                     │
│ Manifest:      ./out/report.manifest.json                                   │
│ Enabled:       8 / 11 (Skipped: 3)                                          │
╰─────────────────────────────────────────────────────────────────────────────╯
```

#### 第 2 步：人工核对预览并微调（可选）

用系统预览器查看 `<文件名>.preview.pdf`。如果某一项无需擦除（或被跳过但需要擦除），打开 `<文件名>.manifest.json`，将对应条目下的 `"enabled"` 改为 `false` 或 `true` 即可。

#### 第 3 步：按清单执行物理擦除 (`apply`)

```bash
# 默认在原文件同目录生成 report.redacted.pdf
zeroleak apply report.pdf -m report.manifest.json

# 指定输出路径并输出校验结果 JSON
zeroleak apply report.pdf -m report.manifest.json -o report.redacted.pdf --json
```

---

### 3. 一键直出模式 (`redact`，适合批量脚本)

无需人工确认预览时，可用 `redact` 一步完成扫描、物理擦除与零泄漏校验：

```bash
# 直接输出脱敏文件（默认 auto 自动识别场景，并清理临时预览与清单）
zeroleak redact report.pdf -o report.redacted.pdf

# 显式指定场景 + 保留预览与清单供留档审计
zeroleak redact invoice.pdf -s finance --keep-manifest

# 仅脱敏指定实体类型（忽略其他类型）
zeroleak redact report.pdf --entities CN_ID_CARD,CN_PHONE
```

---

### 4. 场景选择与 `--scenario` 工作方式

通过 `-s / --scenario`（或环境变量 `ZEROLEAK_SCENARIOS`）控制本次扫描加载的场景组合：

| 取值 | 生效规则组合 | 适用场景 |
| :--- | :--- | :--- |
| 省略（默认）或 `auto` | `base` + 根据文档内容自动命中的场景；未命中任何场景时回退为仅 `base`（若未设置 `ZEROLEAK_SCENARIOS`） | 默认通用入口：自动识别体检、保单、合同、发票、简历等，也可写 `auto,finance` 固定叠加某场景 |
| `<name>` 或 `<n1,n2>` | `base` + 指定的场景插件（如 `-s contract`、`-s finance,contract`） | 已知文档类型，或覆盖 `auto` 的自动判定结果 |
| `base` 或 `none` | 仅加载通用基线（[configs/rules_zh.yaml](configs/rules_zh.yaml)） | 通用文本/表单，无需行业词库与排除词 |
| `all` | `base` + 所有已发现的场景插件 | 需要最大化覆盖所有行业编号与规则 |

#### `auto` 默认模式是如何自动识别与反馈结果的？

1. **单趟文本采样（不重复跑 OCR）**：
   - 原生 PDF 直接抽取页面文本；扫描件 PDF、图片或含内嵌图的混合页在扫描阶段执行一次 OCR，并将识别行缓存在内存中直接复用，不会对同一页面运行两次 OCR。
2. **关键词计数打分**：
   - 对每个已注册插件，统计其 `auto_detect_keywords` 在文档样本文本中命中了多少个**不重复的关键词**，当命中数 $\ge$ `auto_detect_min_hits`（默认 `2`）时即判定匹配（Python 插件也可覆写 `matches_text()` / `detect_score()` 实现自定义判断）。
3. **动态组合、结果反馈与手动重跑**：
   - 若命中一个或多个场景（例如同时包含体检与保单关键词），会将它们与 `base` 合并后统一构建分析器；若均未达阈值，则安全回退到纯 `base` 通用基线。
   - 扫描结束后，终端汇总面板、`--json` 输出以及 `*.manifest.json` 都会记录并展示 **`scenarios`**、**`scenario_mode`** 与 **`auto_detected_scenarios`（各场景命中的关键词列表）**，方便用户确认；若认为自动判定不够准确，可直接使用 `zeroleak scan <文件> -s <场景名>` 重跑。

---

### 5. 查看与调试场景插件 (`scenarios`)

```bash
# 列出所有已发现的场景插件（含内置、用户目录与第三方包）
zeroleak scenarios list
zeroleak scenarios list --json

# 查看单个场景的实体、规则数量与自动识别关键词
zeroleak scenarios show finance
zeroleak scenarios show contract --json

# 加载额外目录中的自定义插件进行查看或扫描
zeroleak scenarios list --scenarios-dir ./my_scenarios
zeroleak scan doc.pdf --scenarios-dir ./my_scenarios -s my_scene
```

---

### 6. 作为通用 Agent Skill 使用

完成安装（或执行 `make install-skill`）后，可在任意工作区中通过自然语言（如“帮我脱敏这份合同 PDF”）或显式调用 `/zeroleak` 触发：

- 默认遵循两阶段流程：先执行 `scan --open-preview --json`（默认启用 `auto` 自动识别场景），向用户汇报自动判定出的场景及命中关键词、掩码摘要与预览路径；如果用户认为判定不合适，可用 `-s <场景名>` 重跑，确认后再执行 `apply --json`。
- 遵守 **Zero-Read 原则**：Agent 严禁直接读取原文件或 `*.preview.*` 预览文件，仅允许读取 `--json` 输出、`*.manifest.json` 以及确认校验通过后的 `*.redacted.*`。
- 详细 Skill 协议见 [.agents/skills/zeroleak/SKILL.md](.agents/skills/zeroleak/SKILL.md)。

---

## CLI 命令与参数完整参考

### 子命令一览

| 命令 | 作用 | 主要产物 / 输出 |
| :--- | :--- | :--- |
| `zeroleak scan <INPUT_PATH>` | 第一阶段：扫描文档并生成高亮预览与掩码清单 | `*.preview.pdf` / `.png` + `*.manifest.json` |
| `zeroleak apply <INPUT_PATH>` | 第二阶段：依据清单执行物理擦除与零泄漏校验 | `*.redacted.pdf` / `.png` |
| `zeroleak redact <INPUT_PATH>` | 一步直出：自动完成扫描、物理擦除与零泄漏校验 | `*.redacted.pdf` / `.png`（可选保留清单） |
| `zeroleak scenarios [list \| show <NAME>]` | 列出所有可用场景插件，或查看某插件详情 | 终端表格 / JSON |
| `zeroleak doctor` | 检查模型、OCR、基础配置、场景加载与真脱敏自检 | 诊断面板 / JSON |

### `zeroleak scan <INPUT_PATH>`

| 参数 | 必填 / 默认值 | 说明 |
| :--- | :--- | :--- |
| `INPUT_PATH` | 必填 | 待扫描的输入文件（支持 `.pdf` 及 `.png/.jpg/.jpeg/.webp/.bmp/.tif/.tiff`） |
| `-o`, `--output-dir <PATH>` | 默认为输入文件所在目录 | 预览文件（`*.preview.*`）与清单（`*.manifest.json`）的输出目录 |
| `-s`, `--scenario <TEXT>` | 默认 `auto`（自动识别） | 场景选择：`auto`（默认，按文档内容自动匹配）、逗号分隔场景名（如 `contract,finance`）、`all` 或 `base` |
| `--scenarios-dir <PATH>` | 无 | 追加自定义 `.yaml`/`.py` 插件目录，可重复传入多次 |
| `--entities <TEXT>` | 默认检测所选场景全部实体 | 仅检测指定实体类型（逗号分隔，如 `CN_ID_CARD,CN_PHONE`） |
| `--config <PATH>` | 默认 `configs/rules_zh.yaml` | 自定义基础 YAML 规则文件路径 |
| `--model <TEXT>` | 自动优先 `zh_core_web_trf` → `md` → `sm` | 指定 spaCy 中文模型名 |
| `--open-preview` / `--no-open-preview` | 默认 `--no-open-preview` | 扫描完成后自动调用系统默认应用打开预览文件 |
| `--json` | 默认 `False` | 输出严格机器可读 JSON（仅含 `masked_text` 掩码，不输出明文） |

### `zeroleak apply <INPUT_PATH>`

| 参数 | 必填 / 默认值 | 说明 |
| :--- | :--- | :--- |
| `INPUT_PATH` | 必填 | 原始输入 PDF 或图片路径（与 `scan` 时一致） |
| `-m`, `--manifest <PATH>` | **必填** | `scan` 阶段生成的 `*.manifest.json` 清单路径 |
| `-o`, `--output <PATH>` | 默认 `<原文件名>.redacted.<ext>` | 输出脱敏文件路径（拒绝覆盖原文件） |
| `--config <PATH>` | 默认 `configs/rules_zh.yaml` | 自定义基础 YAML 规则文件路径（用于读取阈值等运行参数） |
| `--json` | 默认 `False` | 输出严格机器可读 JSON（含 `verification.passed` 与 `leaked_terms`） |

### `zeroleak redact <INPUT_PATH>`

| 参数 | 必填 / 默认值 | 说明 |
| :--- | :--- | :--- |
| `INPUT_PATH` | 必填 | 待直接脱敏的输入 PDF 或图片路径 |
| `-o`, `--output <PATH>` | 默认 `<原文件名>.redacted.<ext>` | 输出脱敏文件路径（拒绝覆盖原文件） |
| `-s`, `--scenario <TEXT>` | 默认 `auto`（自动识别） | 场景选择：`auto`（默认）、逗号分隔场景名、`all` 或 `base` |
| `--scenarios-dir <PATH>` | 无 | 追加自定义 `.yaml`/`.py` 插件目录，可重复传入多次 |
| `--entities <TEXT>` | 默认全部启用实体 | 仅脱敏指定实体类型（逗号分隔） |
| `--config <PATH>` | 默认 `configs/rules_zh.yaml` | 自定义基础 YAML 规则文件路径 |
| `--model <TEXT>` | 自动解析已安装中文模型 | 指定 spaCy 中文模型名 |
| `--keep-manifest` | 默认 `False` | 保留在输出目录旁生成的预览文件与清单 JSON |
| `--json` | 默认 `False` | 输出严格机器可读 JSON |

### `zeroleak scenarios` / `zeroleak doctor`

| 命令 | 参数 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `zeroleak scenarios`（默认等价 `list`）<br>`zeroleak scenarios list` | `--config <PATH>`<br>`--scenarios-dir <PATH>`<br>`--json` | 默认 `rules_zh.yaml`<br>无<br>`False` | 列出全部已发现的场景插件及其来源、默认状态和实体列表 |
| `zeroleak scenarios show <NAME>` | `NAME`（必填）<br>`--config` / `--scenarios-dir` / `--json` | — | 查看指定场景的规则数、排除词数与自动识别关键词 |
| `zeroleak doctor` | `--config <PATH>`<br>`--scenarios-dir <PATH>`<br>`--model <TEXT>`<br>`--json` | 默认配置<br>无<br>自动解析<br>`False` | 诊断运行环境，确认模型、OCR、插件加载与真擦除自检 |

### 退出码说明

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 执行成功（若为 `apply` / `redact`，表示 `verification.passed == true` 且 `leaked_terms == 0`） |
| `1` | 参数错误、文件缺失、插件加载失败或运行异常 |
| `2` | `apply` / `redact` 物理擦除后的**零泄漏校验未通过**（检测到潜在残留敏感文本或未涂黑区域） |

---

## 环境变量一览

优先级顺序为：**CLI 参数 > 环境变量 > 默认值**。

| 环境变量 | 格式 / 示例 | 作用 |
| :--- | :--- | :--- |
| `ZEROLEAK_SCENARIOS` | `auto` 或 `contract,finance` | 当 CLI 未传入 `-s/--scenario` 时，覆盖默认的场景选择策略 |
| `ZEROLEAK_SCENARIOS_DIR` | `/path/a:/path/b` | 额外扫描的场景插件目录（多路径使用系统路径分隔符 `:` 分隔） |
| `ZEROLEAK_CONFIG` | `/path/to/rules_zh.yaml` | 覆盖默认基础 YAML 规则文件路径 |
| `ZEROLEAK_SPACY_MODEL` | `zh_core_web_md` | 覆盖默认 spaCy 中文模型（`zh_core_web_trf` / `zh_core_web_md` / `zh_core_web_sm`） |
| `ZEROLEAK_PRIVATE_DIRS` | `$HOME/PrivateDocs` | PreToolUse Hook 保护目录：禁止 Agent 直接读取其中未脱敏文件（仅放行 `*.redacted.*`） |
| `ZEROLEAK_STRICT_GUARD` | `1` | 设为 `1` 时启用严格白名单模式，禁止 Agent 读取任意路径下未带 `.redacted.` 的 PDF/图片 |
| `ZEROLEAK_ALLOW_DIRS` | `/path/to/fixtures` | 严格模式下豁免读取检查的目录（冒号分隔） |
| `SKILLS_DIR` | `~/.config/agents/skills` | `scripts/install.sh` / `make install-skill` 注册全局 Skill 的目标目录 |

---

## Agent 隐私边界与防原文件泄漏

只要未脱敏原文件位于 Agent 有权限读取的目录中，仅靠提示词（`SKILL.md`）无法从物理上阻止大模型读取文件内容；此外，`*.preview.pdf` / `*.preview.png` 也仍保留完整明文。ZeroLeak 提供三层渐进式防护：

1. **Skill Zero-Read 软防护 + `--open-preview`**：[.agents/skills/zeroleak/SKILL.md](.agents/skills/zeroleak/SKILL.md) 明确禁止 Agent 对原文件与 `*.preview.*` 调用读取或文本提取工具，通过 `--open-preview` 直接在系统预览器中弹窗展示高亮结果。
2. **Agent `PreToolUse` Hook 硬拦截（推荐开启）**：仓库内置 [.agents/hooks.json](.agents/hooks.json) 与 [scripts/guard_pretooluse.py](scripts/guard_pretooluse.py)（纯 Python 标准库实现），在工具字节进入模型上下文前确定性拦截 `*.preview.*`、`*.raw.*` 及 `ZEROLEAK_PRIVATE_DIRS` 中未脱敏的 PDF/图片。如需全局生效，可将配置合并到 `~/.agents/hooks.json`（改用脚本绝对路径），并按需将 `matcher` 扩展为 `read_file|view_file|run_command`。
3. **本地物理隔离（最高安全级别）**：不经过 Agent，直接在本地终端或 macOS 访达右键完成脱敏，再把 `*.redacted.pdf` 交给 AI 分析：

```bash
# 本地终端交互式两阶段脱敏（支持通过 -s 指定场景或 auto）
./scripts/macos_quick_redact.sh -s auto ~/PrivateDocs/体检报告.pdf

# 或一键直出
./scripts/macos_quick_redact.sh --direct -s contract ~/PrivateDocs/租赁合同.pdf
```

`scripts/macos_quick_redact.sh` 兼容 macOS **访达右键“快速操作”（Automator Quick Action）**：在“自动操作”中新建“快速操作”（工作流程收到当前“PDF/图像文件”，位于“访达”），添加“运行 Shell 脚本”并将“传递输入”设为“作为自变量”，调用该脚本即可右键直接完成本地脱敏。

---

## 支持的实体类型与场景插件

### 通用基线（`base`）与内置行业场景（默认 `auto` 自动识别）

| 实体类型 | 所属场景 | 识别方式与校验 | 掩码示例 |
| :--- | :--- | :--- | :--- |
| `CN_ID_CARD` | `base` | 18 位中国大陆身份证正则 + GB 11643-1999 校验码与出生日期验证 | `1101**********6419` |
| `CN_BANK_CARD` | `base` | 16–19 位银行卡号正则 + Luhn 模 10 校验 | `622***********2346` |
| `CN_PHONE` | `base` | 中国大陆 11 位手机号正则（`1[3-9]`，自动剥离 `+86` 前缀） | `138****5678` |
| `EMAIL` | `base` | 电子邮箱正则 | `a***@example.com` |
| `PERSON` | `base` + 各场景 | 表单标签规则 + spaCy 中文 NER + 上下文防误伤排除 | `林*秋` / `张*` |
| `LOC` | `base` + 各场景 | 住址表单规则（自动截断相邻字段标签）+ spaCy `LOC`/`GPE`/`FAC` | `北京市***` |
| `CN_MEDICAL_CARD` | `medical` | 医保卡号/社保卡号/病历号/体检号/诊疗号锚定正则 | `YB2*******876` |
| `CN_POLICY_NO` | `insurance` | 保单号/保险单号/合同号上下文锚定正则 | `P20*********234` |
| `CN_CONTRACT_NO` / `CN_CASE_NO` | `contract` | 合同编号/协议编号与法院/仲裁案号正则 | `HT-*********091` |
| `CN_USCC` / `CN_INVOICE_NO` / `CN_BANK_ACCOUNT` / `CN_TAX_ID` | `finance` | 统一社会信用代码（GB 32100-2015 模 31 校验）、发票号、银行账号、税号 | `9111************12` |
| `WECHAT_ID` / `QQ_NUMBER` / `SOCIAL_URL` | `resume` | 微信号、QQ 号、GitHub/Gitee/LinkedIn 个人主页链接 | `li*********25` |

### 内置场景插件清单与排除规则

| 场景名称 | 插件形态 | 自动识别触发示例词（`auto_detect_keywords`） | 主要排除角色 / 术语 |
| :--- | :--- | :--- | :--- |
| `medical` | [configs/scenarios/medical.yaml](configs/scenarios/medical.yaml) | `体检报告`、`病历号`、`主检医师`、`审核医生`、`患者` | 医师、医生、主检、检验者、护士、临床术语 |
| `insurance` | [configs/scenarios/insurance.yaml](configs/scenarios/insurance.yaml) | `保单号`、`电子保单`、`被保险人`、`投保人`、`理赔` | 核保、业务员、理赔员、保险公司 |
| `contract` | [configs/scenarios/contract.yaml](configs/scenarios/contract.yaml) | `合同编号`、`甲方`、`乙方`、`法定代表人`、`案号` | 律师、公证员、法官、仲裁员、法院/律所 |
| `finance` | [configs/scenarios/finance.py](configs/scenarios/finance.py) | `银行流水`、`发票号码`、`纳税人识别号`、`统一社会信用代码`、`开户行` | 开票人、复核人、会计、出纳、柜员、客户经理 |
| `resume` | [configs/scenarios/resume.yaml](configs/scenarios/resume.yaml) | `个人简历`、`求职意向`、`教育背景`、`工作经历`、`微信号` | 面试官、内推人、HR、导师、教授 |

### 极简扩展：添加一个新场景插件

只需在 `configs/scenarios/` 或 `~/.config/zeroleak/scenarios/` 下新建一个 `.yaml` 文件（例如 `campus.yaml`），无需修改任何 Python 代码：

```yaml
name: campus
display_name: 校园教务档案
auto_detect_min_hits: 2
auto_detect_keywords: [学号, 学院, 辅导员]
entities:
  CN_STUDENT_ID:
    description: 学号
    mask_style: keep_3_3
    propagate: true
context_exclusions:
  entity_types: [PERSON, LOC]
  keywords: [辅导员, 班主任]
regex_rules:
  - entity_type: CN_STUDENT_ID
    pattern: "(?:学号)[ \\t]*[:：][ \\t]*([A-Za-z0-9]{8,14})"
```

如需编写自定义校验码（如模 31 算法）、钩子过滤或通过第三方 pip 包分发，请参阅：
- 场景插件完整开发指南：[docs/scenarios.md](docs/scenarios.md)
- 通用基线配置：[configs/rules_zh.yaml](configs/rules_zh.yaml)
- 实体与排除规则参考：[.agents/skills/zeroleak/references/entities.md](.agents/skills/zeroleak/references/entities.md)

---

## 目录结构与开发测试

```text
zeroleak/
├── README.md
├── pyproject.toml                  # 依赖锁定与 CLI 入口定义
├── Makefile                        # setup / setup-lite / test / doctor / install-skill / fixtures
├── docs/
│   ├── design.md                   # 技术架构与设计方案
│   └── scenarios.md                # 场景插件开发与扩展指南
├── configs/
│   ├── rules_zh.yaml               # 通用中文基线正则、基础排除词与阈值
│   └── scenarios/                  # 可插拔场景插件目录（YAML / Python 单文件）
│       ├── medical.yaml            # 体检与医疗病历
│       ├── insurance.yaml          # 商业保险与保单
│       ├── contract.yaml           # 合同与法律文书
│       ├── finance.py              # 财务/发票/银行流水（含 GB 32100-2015 校验）
│       └── resume.yaml             # 个人简历与求职档案
├── scripts/
│   ├── install.sh                  # 一键安装、模型预热与全局注册脚本
│   ├── guard_pretooluse.py         # Agent PreToolUse 隐私拦截 Hook 脚本
│   └── macos_quick_redact.sh       # 本地零 LLM 接触脱敏脚本（支持终端与 macOS 访达右键）
├── src/zeroleak/
│   ├── cli.py                      # Typer CLI (scan / apply / redact / doctor / scenarios)
│   ├── scenarios.py                # 场景插件 SDK、加载器（YAML/Python/EntryPoint）与注册表
│   ├── config.py                   # 基线配置加载、场景组合与模型解析
│   ├── models.py                   # Pydantic 数据模型
│   ├── analyzer.py                 # Presidio 中文封装、校验码与场景驱动防误伤过滤器
│   ├── ocr_engine.py               # PaddleOCR 2.x/3.x 适配与东亚字符宽加权切分
│   ├── pdf_engine.py               # 原生矢量擦除与扫描件像素涂黑双通道引擎
│   └── pipeline.py                 # 两阶段状态机（含 --scenario auto 单趟识别）与零泄漏校验
├── tests/
│   ├── fixtures/
│   │   └── generate_fixtures.py    # 合成测试样本生成器（通过 make fixtures 动态生成，不含真实隐私）
│   ├── test_analyzer.py
│   ├── test_guard_hook.py          # PreToolUse 隐私拦截 Hook 测试
│   ├── test_ocr_engine.py
│   ├── test_pipeline.py
│   └── test_scenarios.py           # 场景插件发现、隔离、自动识别与契约测试
└── .agents/
    ├── hooks.json                  # 工作区级 PreToolUse 隐私拦截配置
    └── skills/zeroleak/            # 通用 Agent Skill 定义与执行脚本
```

常用开发与测试命令：

```bash
# 重新生成合成测试夹具（仅含虚构数据）
make fixtures

# 运行单元测试与端到端真脱敏测试
make test
```

技术架构细节请参阅 [docs/design.md](docs/design.md)。

---

## 安全与隐私原则

- **绝不覆盖原文件**：`apply` 与 `redact` 默认生成 `*.redacted.pdf` / `*.redacted.png`，若指定输出路径与输入相同会直接拒绝执行。
- **清单与终端零明文**：`*.manifest.json` 与 `--json` 输出均仅保存 `masked_text` 掩码和哈希摘要，不保存完整敏感明文。
- **全离线执行**：运行阶段设置 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`，不向任何云端服务发送文档内容。

---

## 开源协议（License）

本项目源码基于 [MIT License](LICENSE) 开源。

### 第三方依赖许可说明
- **PyMuPDF (`pymupdf`)**：遵循其自身的 **AGPL-3.0**（或 Artifex 商业授权）许可协议；在分发或作为网络服务提供基于 PyMuPDF 的衍生作品时，请注意遵守 AGPL-3.0 的相应条款。
- **PaddleOCR / PaddlePaddle**：遵循 **Apache-2.0** 许可协议。
- **Presidio / spaCy**：遵循 **MIT** 许可协议。
