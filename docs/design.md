# ZeroLeak 技术设计方案 (`docs/design.md`)

## 一、 项目定位与技术架构

* **项目名称**：`zeroleak`
* **核心目标**：对本地体检报告、商业保险单等个人文档（原生 PDF、扫描件 PDF、拍照图片）执行**物理级真脱敏**，同时提供面向人类的 CLI 与面向 AI Agent 的标准 Skill。
* **设计原则**：
  1. **纯 Python 单栈**：使用 `uv` 统一管理 Python 版本与虚拟环境，不引入 Go 或 Docker 强依赖（Docker 仅作可选扩展），确保 macOS（Apple Silicon）与 Linux 新设备可快速跑通。
  2. **两阶段安全流**：默认先扫描生成**高亮预览文件 + JSON 实体清单**，人工确认排除误伤（如主治医师姓名、医院名）后再执行物理擦除；同时保留一键直出模式供批量脚本使用。
  3. **本地离线运行**：安装阶段预下载所需模型权重，运行阶段无需调用外部网络或云端 API。

### 技术栈选型

| 模块 | 选型 | 职责与选型理由 |
| :--- | :--- | :--- |
| **环境与包管理** | `uv` + `pyproject.toml` | 自动拉取锁定的 Python 3.11 并创建隔离环境，减少跨设备依赖冲突 |
| **实体识别引擎** | `presidio-analyzer` + `spacy` (`zh_core_web_trf` / `md`) | 成熟 PII 框架 + 中文 NER，外置 YAML 规则集沉淀中文业务正则 |
| **PDF 读写与擦除** | `PyMuPDF` (`pymupdf`) | 精准定位原生 PDF 字符级坐标并物理抹除底层对象，保留原排版 |
| **扫描件/图片 OCR** | `PaddleOCR` + `Pillow` | 中文复杂表格/拍照识别精度较高，输出多边形坐标供像素级涂黑 |
| **CLI 与交互** | `typer` + `rich` | 清晰子命令 + `--json` 机器可读输出，便于 Agent 解析执行结果 |

---

## 二、 仓库目录结构

```text
zeroleak/
├── README.md                       # 项目说明与使用指南
├── pyproject.toml                  # 依赖锁定、CLI 入口 (zeroleak) 定义
├── Makefile                        # 常用快捷命令 (setup / setup-lite / test / doctor / install-skill / fixtures)
├── docs/
│   ├── design.md                   # 本技术设计文档
│   └── scenarios.md                # 场景插件开发与扩展指南
├── scripts/
│   ├── install.sh                  # 一键安装脚本（环境、模型预热、CLI 与 Skill 注册）
│   ├── guard_pretooluse.py         # PreToolUse 工具调用拦截脚本（阻断原文件与预览文件读取）
│   └── macos_quick_redact.sh       # 本地零 LLM 接触脱敏脚本（支持终端与 macOS 访达右键）
├── configs/
│   ├── rules_zh.yaml               # 通用中文基线正则与阈值
│   └── scenarios/                  # 可插拔领域场景插件（medical / insurance / contract / finance / resume）
├── src/
│   └── zeroleak/
│       ├── __init__.py
│       ├── cli.py                  # CLI 入口：scan / apply / redact / doctor / scenarios
│       ├── scenarios.py            # 场景插件 SDK、YAML/Python/EntryPoint 加载器与注册表
│       ├── config.py               # 基线配置加载、场景组合与默认阈值管理
│       ├── analyzer.py             # Presidio 中文封装 + 校验码识别器 + 误伤过滤器
│       ├── ocr_engine.py           # PaddleOCR 2.x/3.x 兼容封装 + 东亚字符宽加权坐标切分
│       ├── pdf_engine.py           # 双通道路由（原生矢量擦除 vs 200DPI 图像涂黑）
│       ├── pipeline.py             # 两阶段状态机（Manifest 生成、预览渲染、真脱敏与零泄漏校验）
│       └── models.py               # Pydantic 数据模型（EntityHit / RedactManifest / VerificationResult）
├── tests/
│   ├── fixtures/
│   │   ├── generate_fixtures.py    # 合成测试样本生成器（不含真实隐私）
│   │   ├── sample_report.pdf       # 原生+扫描混合合成测试 PDF
│   │   └── sample_scan.png         # 合成扫描图片测试样本
│   ├── test_analyzer.py            # 身份证/银行卡校验、规则及防误伤单元测试
│   ├── test_guard_hook.py          # PreToolUse 隐私拦截 Hook 合约测试
│   ├── test_ocr_engine.py          # OCR 2.x/3.x 格式适配与字符宽加权切框测试
│   └── test_pipeline.py            # 端到端测试（含“底层文本不可提取”真脱敏与 CLI --json 断言）
└── .agents/
    ├── hooks.json                  # 工作区级 PreToolUse 隐私拦截 Hook 配置
    └── skills/
        └── zeroleak/               # 通用项目级 Agent Skill（安装时可软链至全局）
            ├── SKILL.md            # Agent Skill 定义与安全操作 SOP
            ├── scripts/
            │   └── run.sh          # 通过物理路径定位虚拟环境的执行包装脚本
            └── references/
                └── entities.md     # 支持的实体类型与误伤排除说明
```

---

## 三、 核心模块设计

### 1. 基线规则与可插拔场景引擎 (`configs/rules_zh.yaml`, `configs/scenarios/`, `src/zeroleak/scenarios.py`, `src/zeroleak/analyzer.py`)
* **通用基线 + 场景插件分层**：`rules_zh.yaml` 仅保留中文通用 PII（身份证、银行卡、手机号、邮箱、通用姓名/住址）与基础经办/审签排除；领域规则通过 `ScenarioPlugin`（支持单文件 `.yaml`、单文件 `.py` 及 `zeroleak.scenarios` Python entry points）按需组合，默认使用 `auto` 模式单趟采样自动识别文档场景并记录命中关键词，同时支持 `--scenario <names|all|base>` 与 `--scenarios-dir <dir>` 覆盖（详见 [scenarios.md](./scenarios.md)）。
* **内置三层识别**：
  1. **强校验规则**：18 位中国大陆身份证（含 GB 11643-1999 校验码与出生日期验证）、中国大陆手机号、银行卡号（Luhn 校验）、邮箱，以及由场景插件注入的校验器（如 `finance.py` 的 GB 32100-2015 统一社会信用代码模 31 校验）。
  2. **表单上下文规则**：由基线与激活场景共同提供标签规则与 `stop_suffixes`，精准捕获字段值并保留标签名，弥补通用 NER 对生僻名漏检。
  3. **中文 NER 模型**：spaCy `zh_core_web_trf`（默认高精度）或 `zh_core_web_md`（轻量模式），结合场景配置的 `spacy_guardrails` 过滤医学/领域误报。
* **上下文排除机制（防误伤）**：
  * 默认排除 `ORG`（可通过场景 `included_entities` 按需开启）与各场景注入的 `ignore_terms`。
  * 对命中实体在同一行内向前追溯 12 个字符，结合场景的 `context_exclusions` 与 `staff_role_patterns` 自动跳过行业工作人员姓名并置为 `enabled: false`。

### 2. 双通道真脱敏引擎 (`src/zeroleak/pdf_engine.py` & `src/zeroleak/ocr_engine.py`)
* **通道判定**：逐页检测 `len(page.get_text("text").strip()) >= 20`。
  * **原生文本页**：通过 PyMuPDF `rawdict` 逐字符提取文本与边界框实现精确出现位置定位（无字符框时回退 `page.search_for()`）-> `add_redact_annot()` -> `apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)`（防止误删表格浅色底纹图）-> 保存时开启 `garbage=4, deflate=True, clean=True` 清理残留对象。
  * **扫描件/图片页**：PDF 按 200 DPI 渲染为 RGB 图像 -> PaddleOCR（自动兼容 2.x `ocr()` 与 3.x `predict()` 接口，并设置 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True` 禁止联网检查）提取行文本与多边形框 -> Presidio 分析行文本 -> 按全角（1.0）/半角（0.55）显示宽度加权计算子框坐标 -> `ImageDraw.rectangle` 像素级纯黑覆盖，并在 PDF 中以无损 PNG 图像页替换原扫描页面流，避免底层未脱敏图像残留。

### 3. 两阶段 CLI 接口 (`src/zeroleak/cli.py`)
所有命令均支持 `--json` 参数，输出标准 JSON 供 Agent 解析，避免解析人类可读的彩色终端文本。

| 子命令 | 用途 | 关键产物 |
| :--- | :--- | :--- |
| `zeroleak scan <input> [-o <dir>] [--open-preview] [--json]` | **第一阶段**：仅扫描不擦除 | `<name>.preview.pdf` / `.png`（黄色半透明高亮+编号）与 `<name>.manifest.json`（每条命中含 `id/type/masked_text/page/enabled/text_sha256`） |
| `zeroleak apply <input> -m <manifest.json> [-o <output>] [--json]` | **第二阶段**：按清单执行真脱敏 | `<name>.redacted.pdf`（或 `.png`）及零泄漏验证统计（`verification.leaked_terms == 0`） |
| `zeroleak redact <input> [-o <output>] [--entities ...] [--json]` | **直出模式**：自动扫描并直接脱敏 | `<name>.redacted.pdf`（适合已调优后的批量处理） |
| `zeroleak doctor [--json]` | **环境自检**：检查模型、OCR 与真脱敏能力 | 依赖版本、模型离线状态与内存红字擦除自测报告 |

> **隐私安全设计**：清单文件与 `--json` 输出中的 `masked_text` 字段默认做掩码处理（如 `张*`、`1101**********1234`），辅以 `text_sha256` 用于去重校验，不将完整敏感明文持久化到磁盘或注入 Agent 上下文。

---

## 四、 一键安装方案 (`scripts/install.sh`)

目标：在克隆 `zeroleak` 仓库后，仅需执行 `./scripts/install.sh`（支持 `--lite` 使用轻量模型、`--no-global-skill` 跳过全局 Skill 软链），即可完成环境搭建、离线模型预热与全局命令/Skill 注册：

1. 检查并安装 `uv`。
2. 执行 `uv sync --python 3.11` 同步锁定环境。
3. 确保虚拟环境中具备 `pip` 后下载 spaCy 中文模型（`zh_core_web_trf` 或 `zh_core_web_md`），并以 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True` 调用 `OcrEngine().warmup()` 预热 PaddleOCR 离线权重。
4. 将 `.venv/bin/zeroleak` 软链至 `~/.local/bin/zeroleak`。
5. 若未指定 `--no-global-skill`，将 `.agents/skills/zeroleak` 软链至 `${SKILLS_DIR:-$HOME/.agents/skills}/zeroleak`。
6. 运行 `uv run zeroleak doctor` 完成端到端环境自检。

---

## 五、 通用 Agent Skill 与隐私拦截设计

项目级 Skill 置于 `.agents/skills/zeroleak/`，安装时默认软链至全局通用目录 `~/.agents/skills/zeroleak/`（可通过 `SKILLS_DIR` 覆盖）。注册后可在任意工作区通过自然语言触发或输入 `/zeroleak` 显式调用：

* [.agents/skills/zeroleak/SKILL.md](../.agents/skills/zeroleak/SKILL.md)：定义两阶段安全流程（先 `scan --open-preview` 后人工确认再 `apply`）、Zero-Read 禁令（禁止读取原文件与 `*.preview.*`）、`--json` 与 `masked_text` 最小化暴露规范，以及禁止覆盖原文件的约束。
* [.agents/skills/zeroleak/scripts/run.sh](../.agents/skills/zeroleak/scripts/run.sh)：通过 `pwd -P` 解析物理目录定位仓库内 `.venv/bin/zeroleak`（必要时回退至全局 `zeroleak`），确保全局软链调用时仍能稳定命中隔离虚拟环境。
* [.agents/skills/zeroleak/references/entities.md](../.agents/skills/zeroleak/references/entities.md)：记录支持的实体类型、校验方式与误伤排除说明。
* [.agents/hooks.json](../.agents/hooks.json) 与 [scripts/guard_pretooluse.py](../scripts/guard_pretooluse.py)：提供 `PreToolUse` 硬拦截能力，阻断对 `*.preview.*`、`*.raw.*` 及 `ZEROLEAK_PRIVATE_DIRS` 中未脱敏文档的直接读取；配合 [scripts/macos_quick_redact.sh](../scripts/macos_quick_redact.sh) 支持本地零 LLM 接触脱敏。

---

## 六、 质量验证与验收基线

1. **环境与安装验收**：`./scripts/install.sh`（或 `--lite`）无报错，`zeroleak doctor --json` 返回 `status: "ok"` 且 `redaction_selftest_passed: true`。
2. **规则与 OCR 单元测试**（`tests/test_analyzer.py`、`tests/test_ocr_engine.py`）：覆盖 18 位身份证校验码正反例、Luhn 银行卡校验、表单标签与值分离、医生/审核人前向排除、`ORG` 保留、PaddleOCR 2.x/3.x 输出格式兼容及字符宽加权切框。
3. **端到端真脱敏与 CLI 契约测试**（`tests/test_pipeline.py`）：使用 `tests/fixtures/generate_fixtures.py` 动态生成的原生+扫描混合 PDF（`sample_report.pdf`）与独立扫描图（`sample_scan.png`），验证两阶段 `scan -> apply` 与一键 `redact` 输出的 `verification.passed == true`、`verification.leaked_terms == 0`，并通过 PyMuPDF 独立校验敏感文本不可提取、医院/医师与无效条码均完整保留。
