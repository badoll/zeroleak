# ZeroLeak

面向中文个人文档（体检报告、商业保险单等原生 PDF、扫描件 PDF 与拍照图片）的**离线物理级真脱敏** CLI 工具与标准 Agent Skill。

与“仅在 PDF 上覆盖黑色矩形”的假脱敏不同，ZeroLeak 在原生文本层执行底层矢量对象擦除，在扫描件与图片上执行像素级涂黑并替换原页面图像流，并在脱敏完成后自动执行零泄漏校验（`leaked_terms == 0`），确保敏感文本无法被二次复制或通过 `get_text()` 提取。

---

## 核心特性

- **物理级真脱敏**：
  - **原生 PDF**：基于 PyMuPDF `rawdict` 字符级坐标精确定位，通过 `add_redact_annot()` + `apply_redactions()` 物理移除底层文本对象并执行 `garbage=4, deflate=True` 清理。
  - **扫描件 PDF / 图片**：按 200 DPI 渲染后使用 PaddleOCR 识别行文本与多边形框，按东亚全角（`1.0`）/ 半角（`0.55`）宽度加权切分敏感子框，执行像素级纯黑覆盖并替换原扫描页面流。
  - **自动零泄漏校验**：`apply` / `redact` 完成后自动重读输出文件，核验目标区域可提取文本为空且像素区域已纯黑覆盖。
- **两阶段安全流（默认）**：
  1. `scan`：先生成黄色高亮预览文件（`*.preview.pdf` / `*.preview.png`）与掩码清单（`*.manifest.json`），人工确认排除误伤后再执行擦除。
  2. `apply`：按清单中的 `enabled` 开关执行物理擦除。同时提供 `redact` 一键直出模式供批量脚本使用。
- **中文场景规则与防误伤机制**：
  - 支持 GB 11643-1999 18 位身份证校验码验证（自动过滤同长度体检条码/流水号）、银行卡 Luhn 校验、表单上下文捕获（仅涂黑字段值，保留 `姓名：` / `保单号：` 等标签）。
  - 默认排除 `ORG`（保留医院、保险公司名称），并对 `PERSON` 向前追溯 12 个字符自动跳过 `主检医师`、`审核医生`、`检验者`、`经办人` 等医护/经办人员姓名（在清单中保留记录并置为 `enabled: false`）。
- **纯本地离线运行**：基于 `uv` + Python 3.11 单栈管理，安装阶段预热模型权重，运行阶段无需连接外网或外部 API。
- **Agent 友好**：全子命令支持 `--json` 机器可读输出且仅返回 `masked_text` 掩码（如 `林*秋`、`1101**********6419`），内置通用 `.agents/skills/zeroleak/` 标准 Agent Skill。

---

## 环境要求

- **操作系统**：macOS（Apple Silicon / Intel）或 Linux
- **工具链**：`uv`（若未安装，`install.sh` 将自动安装）+ Python 3.11（由 `uv` 自动拉取锁定）

---

## 快速安装

```bash
git clone git@github.com:badoll/zeroleak.git
cd zeroleak

# 完整安装（默认使用高精度中文模型 zh_core_web_trf，并注册全局 CLI 与 Skill）
./scripts/install.sh

# 或轻量安装（使用 zh_core_web_md，体积更小、下载更快）
./scripts/install.sh --lite
```

可选参数与快捷目标：

- `--no-global-skill`：跳过在 `~/.agents/skills/zeroleak` 创建全局 Skill 软链（亦可通过环境变量 `SKILLS_DIR` 自定义全局 Skill 目录，如 `SKILLS_DIR=~/.config/agents/skills ./scripts/install.sh`）。
- `make setup` / `make setup-lite`：分别等价于 `./scripts/install.sh` 与 `./scripts/install.sh --lite`。
- 安装脚本会将 `zeroleak` 软链至 `~/.local/bin/zeroleak`；请确保 `~/.local/bin` 在你的 `PATH` 中，或直接使用 `uv run --no-sync zeroleak ...` 运行。

---

## 使用指南

### 1. 环境自检

```bash
zeroleak doctor
# 机器可读输出
zeroleak doctor --json
```

### 2. 两阶段脱敏（推荐）

**第一阶段：扫描并生成预览与清单**

```bash
zeroleak scan report.pdf
# 指定输出目录、直接用系统默认应用打开预览，并输出 JSON 摘要
zeroleak scan report.pdf -o ./out --open-preview --json
```

执行后生成：
- `report.preview.pdf`（或 `.preview.png`）：黄色半透明高亮标出待擦除区域与编号（`#1`），灰色标出自动跳过的项目（`#8(skip)`）。
- `report.manifest.json`：仅记录 `masked_text`、坐标、`text_sha256` 与 `enabled` 标志，不落盘敏感明文。如需微调某一项，只需将对应条目的 `"enabled"` 改为 `true` 或 `false`。

**第二阶段：按清单执行物理真脱敏**

```bash
zeroleak apply report.pdf -m report.manifest.json -o report.redacted.pdf
# 或输出 JSON 校验结果
zeroleak apply report.pdf -m report.manifest.json -o report.redacted.pdf --json
```

### 3. 一键直出模式（批量脚本适用）

```bash
# 直接输出脱敏文件，不保留临时清单与预览
zeroleak redact report.pdf -o report.redacted.pdf

# 仅脱敏指定实体类型并保留清单
zeroleak redact report.pdf --entities CN_ID_CARD,CN_PHONE --keep-manifest
```

### 4. 作为通用 Agent Skill 使用

完成安装（或执行 `make install-skill`）后，可在任意工作区中通过自然语言（如“帮我脱敏这份体检报告 PDF”）或显式调用 `/zeroleak` 触发：

- 默认遵循两阶段流程：先执行 `scan --open-preview --json` 展示掩码摘要并弹出本地预览，等待确认后再执行 `apply --json`。
- 遵守 **Zero-Read 原则**：Agent 严禁直接读取原文件或 `*.preview.*` 预览文件，仅允许读取 `--json` 输出、`*.manifest.json` 以及确认校验通过后的 `*.redacted.*`。
- Agent 侧仅展示工具返回的 `masked_text`，不暴露完整证件号或手机号，且永不覆盖原文件。
- 详细 Skill 协议见 [.agents/skills/zeroleak/SKILL.md](.agents/skills/zeroleak/SKILL.md)。

---

## Agent 隐私边界与防原文件泄漏

只要未脱敏原文件位于 Agent 有权限读取的目录中，仅靠提示词（`SKILL.md`）无法从物理上阻止大模型读取文件内容；此外，`*.preview.pdf` / `*.preview.png` 也仍保留完整明文。ZeroLeak 提供三层渐进式防护：

### 1. Skill Zero-Read 软防护 + `--open-preview`
- [.agents/skills/zeroleak/SKILL.md](.agents/skills/zeroleak/SKILL.md) 明确禁止 Agent 对原文件与 `*.preview.*` 调用 `read_file` 或 `pdftotext` / `strings` 等探测命令。
- 通过 `zeroleak scan --open-preview` 直接在系统预览器中打开高亮文件，避免 Agent 尝试自行查看预览。

### 2. Agent `PreToolUse` Hook 硬拦截（推荐开启）
仓库内置了工具调用前拦截器 [.agents/hooks.json](.agents/hooks.json) 与 [scripts/guard_pretooluse.py](scripts/guard_pretooluse.py)（纯 Python 标准库实现），在工具字节进入模型上下文前执行确定性拦截：
- **默认拦截**：一律拒绝 `read_file` / `view_file` 读取 `*.preview.*` 与 `*.raw.*` 文件。
- **敏感目录保护**：配置 `ZEROLEAK_PRIVATE_DIRS`（冒号分隔，支持 `~`，如 `export ZEROLEAK_PRIVATE_DIRS="$HOME/PrivateDocs"`）后，拒绝读取其中任何未脱敏的 PDF/图片，仅放行 `*.redacted.*`。
- **严格白名单模式**：设置 `export ZEROLEAK_STRICT_GUARD=1` 后，拒绝读取任意路径下未带 `.redacted.` 后缀的 PDF/图片（可通过 `ZEROLEAK_ALLOW_DIRS` 豁免测试或公开目录）。
- 如需在所有工作区全局生效，可将 `.agents/hooks.json` 的配置合并到 `~/.agents/hooks.json`（或你所用 Agent 宿主读取的全局 Hooks 配置中，将命令路径改为 `guard_pretooluse.py` 的绝对路径），并按需将 `matcher` 扩展为 `read_file|view_file|run_command` 以同时拦截 Shell 文本提取命令。

### 3. 物理隔离（最高安全级别）
对于高度敏感的证件原件或病历原件，最彻底的方式是不经过 Agent，先在本地完成脱敏再将 `*.redacted.pdf` 交给 AI 分析：

```bash
# 本地终端交互式两阶段脱敏（扫描 -> 弹出系统预览 -> 确认后擦除并在 Finder 中定位）
./scripts/macos_quick_redact.sh ~/PrivateDocs/体检报告.pdf

# 或一键直出
./scripts/macos_quick_redact.sh --direct ~/PrivateDocs/体检报告.pdf
```

`scripts/macos_quick_redact.sh` 同时兼容 macOS **访达右键“快速操作”（Automator Quick Action）**：在“自动操作”中新建“快速操作”（工作流程收到当前“PDF/图像文件”，位于“访达”），添加“运行 Shell 脚本”并将“传递输入”设为“作为自变量”，调用该脚本即可右键直接完成本地脱敏。

---

## 支持的实体类型与排除规则

| 实体类型 | 识别方式与校验 | 掩码示例 |
| :--- | :--- | :--- |
| `CN_ID_CARD` | 18 位中国大陆身份证正则 + GB 11643-1999 校验码与出生日期验证 | `1101**********6419` |
| `CN_BANK_CARD` | 16–19 位银行卡号正则 + Luhn 模 10 校验 | `622***********2346` |
| `CN_PHONE` | 中国大陆 11 位手机号正则（`1[3-9]`，自动剥离 `+86` 前缀） | `138****5678` |
| `CN_POLICY_NO` | 保单号/合同号上下文锚定正则（仅匹配值，保留标签） | `P20*********234` |
| `CN_MEDICAL_CARD` | 医保卡号/社保卡号/病历号/体检号上下文锚定正则 | `YB2*******876` |
| `EMAIL` | 电子邮箱正则 | `a***@example.com` |
| `PERSON` | 表单标签规则（姓名/受检者/被保险人等）+ spaCy 中文 NER | `林*秋` / `张*` |
| `LOC` | 住址表单规则（自动截断相邻字段标签）+ spaCy `LOC`/`GPE`/`FAC` | `北京市***` |

更多误伤排除机制与自定义规则说明请查阅：
- 规则配置：[configs/rules_zh.yaml](configs/rules_zh.yaml)
- 实体与排除规则参考：[.agents/skills/zeroleak/references/entities.md](.agents/skills/zeroleak/references/entities.md)

---

## 自定义配置

可通过 CLI 参数或环境变量覆盖默认规则与 spaCy 模型：

- `--config <path>` 或环境变量 `ZEROLEAK_CONFIG`：指定自定义 YAML 规则文件。
- `--model <name>` 或环境变量 `ZEROLEAK_SPACY_MODEL`：指定 spaCy 中文模型（如 `zh_core_web_trf` 或 `zh_core_web_md`）。

---

## 目录结构与开发测试

```text
zeroleak/
├── README.md
├── pyproject.toml                  # 依赖锁定与 CLI 入口定义
├── Makefile                        # setup / setup-lite / test / doctor / install-skill / fixtures
├── docs/
│   └── design.md                   # 技术架构与设计方案
├── configs/
│   └── rules_zh.yaml               # 外置中文正则、忽略词与排除上下文规则
├── scripts/
│   ├── install.sh                  # 一键安装、模型预热与全局注册脚本
│   ├── guard_pretooluse.py         # Agent PreToolUse 隐私拦截 Hook 脚本
│   └── macos_quick_redact.sh       # 本地零 LLM 接触脱敏脚本（支持终端与 macOS 访达右键）
├── src/zeroleak/
│   ├── cli.py                      # Typer CLI (scan / apply / redact / doctor)
│   ├── config.py                   # 配置加载与模型解析
│   ├── models.py                   # Pydantic 数据模型
│   ├── analyzer.py                 # Presidio 中文封装、校验码与防误伤过滤器
│   ├── ocr_engine.py               # PaddleOCR 2.x/3.x 适配与东亚字符宽加权切分
│   ├── pdf_engine.py               # 原生矢量擦除与扫描件像素涂黑双通道引擎
│   └── pipeline.py                 # 两阶段状态机与脱敏后零泄漏校验
├── tests/
│   ├── fixtures/
│   │   └── generate_fixtures.py    # 合成测试样本生成器（通过 make fixtures 动态生成，不含真实隐私）
│   ├── test_analyzer.py
│   ├── test_guard_hook.py          # PreToolUse 隐私拦截 Hook 测试
│   ├── test_ocr_engine.py
│   └── test_pipeline.py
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
