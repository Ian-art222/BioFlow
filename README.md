# BioFlow 4.2.0

BioFlow 在本地管理科研项目、分析运行、依赖与成果，使用检查点为 AI Agent 提供可追溯的任务上下文。CLI、MCP 和本地 Web 共用项目状态。运行成功、校验、人工审阅、有效性和归档分开记录。

**支持范围**　Linux x86_64、Python 3.11 或 3.12、可信的单用户本地文件系统。需要 SQLite、文件锁、硬链接及同设备原子重命名。HPC、NFS 和跨主机并发不在正式支持范围。未验证真实模型效率或 Token 节约率。

**离线部署**　安装时备齐匹配平台的依赖。Web 仅监听 IPv4 回环，资源随包安装。浏览器可能自行联网，历史测试曾观察到 Firefox 外联。要求严格离线时，把服务、客户端、浏览器、驱动和子进程一并置于仅允许回环的系统级隔离环境，限制代理和 DNS。第三方网络隔离认证尚未完成。

**文件保护**　归档与恢复只接受登记时已有强摘要的独占文件。自有、未保护的 txt、tsv、csv、json、md、svg 文件不超过 64 KiB 时登记摘要。未受保护的已登记小脚本（R、Python、Shell）也在此范围内核对摘要，脚本仍不可归档。明确登记为 figure 的自有、未保护 PNG、PDF、SVG、TIFF 和 JPEG 上限为 16 MiB。历史弱记录须人工核验。未签发一次性令牌的 MCP 变更请求会被拒绝，请使用本地 CLI。

[版本说明](RELEASE_NOTES.md) · [安装、升级和回滚](docs/UPGRADE.md) · [已知限制](docs/LIMITATIONS.md) · [发布清单](docs/RELEASE_CHECKLIST.md) · [项目空间](#创建项目空间) · [MCP](#mcp-接入) · [成果版本与回收站](#成果版本与回收站) · [命令速查](#命令速查)

## 安装

从[GitHub Release](https://github.com/Ian-art222/BioFlow/releases/tag/v4.2.0) 下载 wheel、源码包和 SHA256SUMS-4.2.0，在同一目录校验。将 WHEELS 指向已备齐对应平台依赖的离线目录。无需模型或 API Key。

```bash
sha256sum -c SHA256SUMS-4.2.0
python3.12 -m venv "$HOME/.venvs/bioflow-4.2.0"
source "$HOME/.venvs/bioflow-4.2.0/bin/activate"
python -m pip install --no-index --find-links "${WHEELS:?}" ./bioflow-4.2.0-py3-none-any.whl
python -m pip check
bioflow --version
```

应显示 `bioflow 4.2.0`。MCP 和深度校验分别使用 `mcp`、`validation` 扩展，详见[安装手册](docs/UPGRADE.md)。先用全新的临时项目试用，Web 终端会打印本机地址，按 Ctrl+C 退出。

```bash
demo="$(mktemp -d)"
bioflow --project "$demo" init --workspace --dry-run
bioflow --project "$demo" init --workspace
bioflow --project "$demo" --json status
bioflow --project "$demo" --json web --port 0
```

<a id="创建通用生信项目"></a>

## 创建项目空间

| 需求 | 在目标目录使用的命令 | 效果 |
|---|---|---|
| 只预览完整布局 | `bioflow init --workspace --dry-run` | 列出拟创建的路径和冲突，不写入文件 |
| 创建完整项目空间 | `bioflow init --workspace` | 创建配置、状态库、项目规则、程序副本、技能和数据目录 |
| 轻量接入已有项目 | `bioflow init` | 只创建 `bioflow.yaml` 和 `.bioflow/`，保留现有目录布局 |

下面以新项目 `$HOME/Projects/项目A` 为例，命令可在任意目录执行。请把示例路径换成自己的项目路径，保留双引号以支持中文和空格。

```bash
project="$HOME/Projects/项目A"
bioflow --project "$project" init --workspace --dry-run
```

核对预览中的目标路径，确认没有冲突后，在同一终端创建工作区并检查状态。

```bash
bioflow --project "$project" init --workspace
python "$project/BioFlow" status
```

新项目显示“尚无已登记模块”是正常的。正式进度和参数文档需按项目实际情况维护，首次查看时可能标为“缺失”。

```text
项目A/
├── AGENTS.md                项目约束、工作流程和技能索引
├── BioFlow/                 本地程序副本和版本信息
├── Bio-skill/               七个可按项目修改的技能
├── Database/
│   ├── RawData/             原始数据
│   ├── Metadata/            样本信息和分组
│   ├── Genome/              参考基因组和索引
│   ├── Annotation/          注释
│   └── Reference/           其他参考资源
├── bioflow.yaml             本项目策略
├── .bioflow/                独立状态库、审计和检查点
└── .gitignore               新建时忽略 Database 和 .bioflow
```

完整工作区会自动创建 `Database/` 下的五个空目录。可按目录说明放置数据，初始化不会扫描、复制或移动原始文件。新建的 `.gitignore` 会忽略 `Database/` 和 `.bioflow/`。已有的 `.gitignore` 会保留，请自行核对忽略规则。

每个新项目应单独初始化以生成独立项目 ID。搬迁同一项目时，请连同隐藏目录一起移动。已有项目可先[扫描现有目录](#扫描已有项目并辅助登记)，再[轻量初始化](#在已有项目中轻量初始化)或用 `init --workspace` 补齐布局。已有规则和同名技能会保留，详见[旧项目迁移](docs/INTEGRATIONS.md#旧项目迁移)。

## 使用项目空间

以下步骤沿用刚创建的项目，使用空目录演示从登记模块到跨会话接续的过程。无需下载科研数据。

### 登记第一个模块

在项目根目录中创建一级目录，登记后再生成标准子目录。已有同名目录时可以跳过 `mkdir`。

```bash
cd "$HOME/Projects/项目A"
mkdir -p "1.数据质控"
bioflow module register "1.数据质控"
bioflow module prepare "1.数据质控"
bioflow module list
```

列表中应出现 `1.数据质控`。该模块下的 `1.Script/`、`2.Figure/`、`3.Table/`、`4.Result/` 分别用于脚本、图、表和结果。此时运行数为 0，登记模块不会执行分析。

### 保存任务进度

在同一目录执行以下命令。检查点记录已完成事项和下一步，供后续会话读取，不会改写正式进度文档。

```bash
bioflow checkpoint save --spec - <<'JSON'
{
  "session_key": "qc-review",
  "task": "核对数据质控模块",
  "completed_steps": ["已登记 1.数据质控，已创建四个标准子目录"],
  "next_steps": ["核对样本信息表是否齐全"]
}
JSON
```

### 在新终端继续

重新激活环境并进入项目目录。无需重复初始化。同一任务沿用原来的 `session_key`，并行任务请使用不同的键。

```bash
source "$HOME/.venvs/bioflow-4.2.0/bin/activate"
cd "$HOME/Projects/项目A"
bioflow status
bioflow checkpoint memory --session-key qc-review
bioflow handoff --session-key qc-review
```

`status` 用于确认项目和模块，`checkpoint memory` 返回压缩后的任务记忆，`handoff` 汇总待办与项目变化。示例中应能看到下一步“核对样本信息表是否齐全”。要查看完整记录，可运行 `bioflow checkpoint show --session-key qc-review`。

**切换项目**时，可以在任意目录运行 `bioflow --project "$HOME/Projects/项目A" status`。要固定使用项目创建时的程序版本，运行 `python "$HOME/Projects/项目A/BioFlow" status`。项目内的副本需要 Python 环境和依赖，升级外部 CLI 不会自动替换它。参见[离线升级与回滚](docs/INTEGRATIONS.md#离线升级工作区程序)。

**接入 Codex** 时，在客户端配置中使用已安装 MCP 依赖的 Python 和项目内的 `BioFlow/` 路径。参见[项目本地 MCP 和技能入口](docs/INTEGRATIONS.md#使用项目内的-bioflow)与[自动恢复检查点](docs/INTEGRATIONS.md#codex-自动-hooks)。

## 它解决什么问题

长周期组学项目跨越多个会话和 AI 客户端，聊天记录会被压缩、丢失或混入已被否定的结论。
BioFlow 把"科研状态"从聊天记录里拿出来，落到项目内的 SQLite：

| 事情 | 做法 |
|---|---|
| 一个 QC 对象产生 Harmony / CCA / RPCA 多条探索路径 | 命名分支（branch），各自保留闭包 |
| 上游方法被证伪 | 级联失效：只标记该运行及其传递性后代，独立分支不受影响 |
| 想放弃某条分支、又不误删共享数据 | 逻辑剪枝（不删文件）+ 冲突检测；归档需单独预览与确认 |
| 新会话不知道当前进展 | `context` 只返回 `valid` 且未被拒绝的结论，并给出来源与告警 |
| AI 想"记得"某事就改结论 | 高风险变更需经预览、计划和确认，正式文档按用户明确要求更新 |

不做的事：不实现 Seurat/DESeq2/WGBS 等算法，不跑分析、不替你选方法，不联网、不上传数据，
也不替代 Snakemake/Nextflow/Slurm。

## 扫描已有项目并辅助登记

在已有项目根目录运行 `bioflow scan`，无需先初始化。它会列出一级目录、脚本、图表和结果文件数量，
显示 Python、R、Shell 脚本的输入输出路径及行号，并按相同文件连接上下游。扫描不会执行脚本。

```bash
bioflow scan
bioflow init --name "历史项目"   # 仅首次初始化需要
bioflow scan -m A -m B --with-runs
bioflow scan -m A -m B --with-runs --prepare
bioflow plan show <plan-id>
bioflow plan apply <plan-id> --digest <digest>
bioflow web --port 0
```

把 A、B 换成实际一级目录名。只登记模块时去掉 `--with-runs`。需要筛选脚本时可重复指定
`--script A/1.Script/export.py`。核对计划中的 `actions` 后再应用，所有历史运行均为未验证状态。
[扫描范围、冲突和 MCP 查询](docs/INTEGRATIONS.md#扫描和辅助登记)介绍了哪些依赖需要人工补充。

### 使用离线审核页

已初始化的项目可以导出单文件审核页。默认勾选全部可登记项，左侧可按模块或脚本取消选择。
在右侧核对文件、依赖方向和待核对项。点击「导出审核清单」下载 `review.json`。
把下面的文件名替换成实际下载路径。

```bash
bioflow scan --format html > /tmp/scan.html
bioflow scan --review review.json
bioflow scan --review review.json --prepare
bioflow plan apply <plan-id> --digest <digest>
```

再次接手时，用 `bioflow scan --changes` 对照登记记录查看未登记、修改、缺失、疑似移动和重新出现的文件。
可以加 `-m A` 限定模块。工作区副本可将命令中的 `bioflow` 换成 `python BioFlow`。
[审核与增量检查说明](docs/INTEGRATIONS.md#离线审核与增量检查)列出了复核规则和识别限制。

## 在已有项目中轻量初始化

```bash
# 1) 在已有项目根目录初始化（只创建 bioflow.yaml 与 .bioflow/，不动你的目录）
bioflow init --dry-run          # 先看将要创建什么
bioflow init --name Safflower-scRNAseq --profile scRNA-seq

# 2) 登记已有一级模块（BioFlow 不会替你新建一级目录）
bioflow module register "1.数据质控"
bioflow module prepare "1.数据质控"        # 只创建 1.Script/2.Figure/3.Table/4.Result

# 3) 建逻辑节点并登记一次运行
bioflow node create --module "1.数据质控" --name QC --method-type Seurat
bioflow run register --node <node-id> --spec run.json
bioflow run finish <run-id> --spec finish.json

# 4) 看状态 / 依赖图 / 有效上下文
bioflow status
bioflow graph --format tree
bioflow context --module "1.数据质控" --query "细胞数"
```

`run.json`：

```json
{
  "idempotency_key": "harmony-v1-register",
  "method": "Harmony",
  "inputs": [{"run_id": "<upstream-run-id>", "role": "count_object"}],
  "script": {"path": "2.细胞聚类/1.Script/01.Script-Harmony.R"},
  "parameters": {"theta": 2},
  "environment": {"R": "4.4.1", "harmony": "1.2.0"},
  "command": ["Rscript", "2.细胞聚类/1.Script/01.Script-Harmony.R"],
  "input_complete": true
}
```

`finish.json`：

```json
{
  "idempotency_key": "harmony-v1-finish",
  "execution_status": "succeeded",
  "exit_code": 0,
  "outputs": [{"relpath": "2.细胞聚类/4.Result/harmony_v1.rds", "kind": "output"}],
  "evidence": {"metrics": {"cells": 8123}}
}
```

Agent 应为每次登记生成并保存一个幂等键。以同一键和相同参数重试时，返回同一个运行及其当前状态。
有意重跑时使用新键。提供退出码时，`succeeded` 对应 0，`failed` 对应非零。

## 核心概念

- **Run（运行版本）**：输入、实际参数、脚本指纹绑定后不可原地改写；改参数就产生新版本。
- **四种状态分离**：`execution_status`（跑没跑成）、`validation_status`、`review_status`（探索/接受/拒绝）、
  `validity`（依赖与登记是否仍然自洽）。**跑成功 ≠ 科学正确**。
- **Branch（探索分支）**：tips ∪ 全部祖先 = 闭包。接受一个分支不会自动剪掉其他分支。
- **Plan（操作计划）**：`--dry-run` 预览 → `--prepare` 冻结计划（含 digest、base_revision、过期时间）→
  `plan apply`。任何状态变化都会让旧计划失效。

## 命令速查

| 命令 | 说明 |
|---|---|
| `bioflow init [--dry-run]` | 初始化/预览；不覆盖既有配置 |
| `bioflow init --workspace [--dry-run]` | 创建或预览完整项目空间，含五个数据子目录 |
| `bioflow census -m 历史模块` | 流式统计目录、文件、脚本数量和字节数，只读文件元数据 |
| `bioflow workspace rollback <升级计划ID> --dry-run` | 复核程序与备份。用 `--prepare` 生成独立回滚计划 |
| `bioflow workspace upgrade --dry-run` | 比较当前安装与工作区程序。用 `--prepare` 生成升级计划，核对后用 `plan apply` 应用并保留备份 |
| `bioflow status` | 项目、模块、运行、分支、文档状态与告警 |
| `bioflow config show` | 合并后的规范与来源（默认 → profile → 项目） |
| `bioflow module register/prepare/list` | 登记一级模块、创建标准子目录 |
| `bioflow node create/list` | 逻辑节点 |
| `bioflow run register/finish/inspect/list` | 运行登记与检查 |
| `bioflow run invalidate <run-id> --reason ... --dry-run\|--prepare` | 级联失效（`node invalidate` 为别名） |
| `bioflow graph --format tree\|json\|dot` | 依赖图 |
| `bioflow graph --format mermaid` | 可直接粘贴到 Markdown 的依赖图 |
| `bioflow web --port 0` | 实时全项目依赖图、上游与下游高亮、节点详情 |
| `bioflow branch create/show/compare/accept/prune` | 探索分支 |
| `bioflow plan list/show/apply/approve` | 计划与一次性令牌 |
| `bioflow artifact register/list/archive/restore` | 成果登记与安全归档 |
| `bioflow version add/list/switch/recycle/restore` | 成组管理图件和独占输出，切换当前版、回收或还原 |
| `bioflow gc [--purge <id> --dry-run\|--prepare]` | 查看归档；永久回收需显式计划（默认关闭） |
| `bioflow context` | 支持按模块、分支、关键词和 `--review-status` 筛选；`--include-history` 返回历史运行供诊断 |
| `bioflow index rebuild/stats` | 重建检索索引或查看索引和缓存状态 |
| `bioflow index warm` | 建立跨进程缓存，`--incremental` 只更新缺失或过期项，`--clear` 清除 |
| `bioflow tokens --file usage.jsonl` | 从显式提供的用量回执统计实际 Token 数 |
| `bioflow tokens --session-key review-42` | 合并用量 Hook 与检查点回执，按请求 ID 去重 |
| `bioflow hook --session-key review-42 --stream` | 从标准输入持续采集客户端提供的 JSONL 模型回执 |
| `bioflow hook` | 接收单条 `bioflow.job.v1` 作业观测，不改变分析结论 |
| `bioflow env collect/list` | 固定探针采集环境证据（不执行分析脚本） |
| `bioflow checkpoint save/show` | 会话检查点 |
| `bioflow handoff` | 用当前版本、作业和文件变化核对交接事项 |
| `bioflow health` | 按严重程度检查依赖、运行、文件、文档和中断计划 |
| `bioflow progress inspect/preview/apply` | 正式进度文档（结构检查 + 差异预览 + 原子替换） |
| `bioflow params list/record/inspect/preview` | 实际参数与环境、正式参数文档检查与预览 |
| `bioflow validate` | 规范校验（`manual` 项必须人工确认） |
| `bioflow doctor` | 数据库、路径、计划与文件操作一致性诊断 |
| `bioflow recover [--apply]` | 默认只读检查。空操作可用 --apply，有修补项先 recover --prepare 再 plan apply 与摘要确认 |
| `bioflow backup --to <file>` | 备份状态数据库 |
| `bioflow mcp` | 启动 stdio MCP 服务 |

全局参数：`--project <绝对路径>`、`--json`、`--version`。`--project` 和 `--json` 写在子命令之前或之后都可以
（例如 `bioflow status --json`）；不给 `--project` 时从当前目录向上查找已初始化的项目。

`--json` 统一 envelope：

```json
{"ok": true, "project_id": "...", "revision": 14, "data": {}, "warnings": [], "error": null}
```

退出码：`0` 成功、`2` 参数错误、`3` 对象不存在、`4` 状态冲突、`5` 安全拒绝、`6` IO/数据库、`7` 校验失败。

## 成果版本与回收站

同一幅图使用同一个分析节点，每版登记一次新的运行，写入独立目录，例如 `Figure 2/v1/`、`Figure 2/v2/`。旧文件被覆盖后无法通过回收站找回。共用的矩阵应作为上游输入登记。完成运行时将图件的 `kind` 设为 `figure`，将本版独占绘图表设为 `table`。运行成功时，`version_hint` 会提示可登记图件的运行及已有当前版本。

在项目根目录执行下列命令，将占位符换成实际运行 ID。项目自带程序可将 `bioflow` 换成 `python BioFlow`。

```bash
bioflow version add RUN_V1 --reason "初稿"
bioflow version add RUN_V2 --reason "放大标签，调整配色"
bioflow version list
bioflow version switch RUN_V2
bioflow version switch RUN_V2 --prepare
bioflow plan apply PLAN_ID --digest DIGEST
```

第一次登记的版本成为当前版。后续登记仅添加候选，并预览旧版回收范围。默认按运行成组，若有多幅图、弱指纹或不相关文件，用重复的 `--file` 明确指定每个要管理的项目相对路径。一条运行只能登记一组。核对计划后再使用其 ID 和摘要确认。操作完成须查看 `status`，遇到 `partial`、`failed` 或中断先执行 `bioflow recover`。各文件独立记录移动日志，未完成整组切换时当前版标记保持原值。

| 需求 | 预览命令 |
|---|---|
| 仅找回第一版文件，保留当前选择 | `bioflow version restore RUN_V1` |
| 重新使用第一版，同时回收旧选择 | `bioflow version switch RUN_V1` |
| 回收未采用的候选或已还原的历史版 | `bioflow version recycle RUN_ID` |
| 保留目标和最近一次使用的版本 | `bioflow version switch RUN_ID --keep 2` |
| 切换时全部保留 | `bioflow version switch RUN_ID --keep 0` |

每项操作都可用相同参数加 `--prepare` 生成计划，再按上例确认。默认 `--keep 1`，仅回收曾设为当前的版本中可安全移动的文件，未采用的候选保留。共享引用、保留分支、原始数据、脚本和受保护文件不会随版本移动。独占且有强摘要的文件移入 `.bioflow/trash/`，还原时拒绝覆盖。切换不改变运行的科学审阅或有效性。回收站不自动清空，永久删除沿用独立的 CLI 回收策略。

在 `bioflow web` 的「回收站」可筛选归档文件、查看时间与大小、勾选两幅 PNG 并排对比、预览还原和切换。页面提供本地确认命令。工作台只按已加入版本的成果 ID 提供核验通过的 PNG，同机能访问工作台的人也能看到这些图片。请仅在可信环境中使用。

## 本机只读工作台

在已初始化的项目中运行 `bioflow web`，打开终端显示的 `http://127.0.0.1:8765/`。端口被占用时用 `bioflow web --port 0` 自动选端口。按 Ctrl+C 停止服务。页面脚本、样式均随 wheel 安装，无需 CDN、Node.js 或云账号。命令只绑定 IPv4 回环地址，不能在浏览器切换项目或写入项目。

从另一台电脑查看时，先在远端项目中启动工作台。在本机另开终端执行以下命令，把占位的用户名与主机名换成自己的。若本地端口已占用，可只改第一个端口，再访问对应的本地地址。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 user@host
```

使用本机浏览器访问 `http://127.0.0.1:8765/`，结束时分别停止隧道和服务。请勿开放公网端口。工作台没有用户认证，同机其他用户也可能看到项目名称、路径与参数。只在可信设备上使用，避免把凭据写进登记参数。

- 在「运行依赖图」选择模块、分支及状态。点选节点查看详情，点击空白处清除选择。
- 页面分别显示项目修订、事件序号和文件观察批次。断线期间显示最后结果，重连时继续同步。共享盘或目录监听不可用时，请点击「刷新项目」重新检查文件。设置 `BIOFLOW_WATCH=0` 可禁用本地监听。
- 工作台接口第 1 版使用 schema 4。库版本不符时只读服务拒绝启动，不自动迁移。页面提示接口不兼容时请重新加载。静态资源缺失时请检查工作区程序版本，或用 `bioflow graph --format tree` 在终端查看。

开发者可在已经备好依赖的测试环境中用下列命令复测离线安装。先将 `BIOFLOW_TEST_WHEEL` 和 `BIOFLOW_TEST_GECKODRIVER` 设为本机 wheel 与 geckodriver 的绝对路径，必要时用 `BIOFLOW_TEST_FIREFOX` 指定 Firefox。测试创建临时合成项目、临时安装目录与独立浏览器配置，核对两个标签页，退出后比较项目文件与 SQLite 主库。

```bash
PYTHONPATH=src python scripts/release_check.py "$BIOFLOW_TEST_WHEEL"
PIP_NO_INDEX=1 python -m pytest tests/e2e/test_web_delivery.py -s
```

## 项目仪表盘与文件影响

在已初始化的项目根目录运行以下命令。建议将离线快照存到项目外，避免下次扫描把快照本身列为未登记文件。

```bash
bioflow dashboard
bioflow dashboard --format html > ../dashboard.html
bioflow impact
bioflow impact --path "A/4.Result/items.csv"
```

仪表盘默认按模块展示全项目。切换到「文件变化」并点选文件，可以依次查看直接关联的运行、传递性下游和相关分支。
在「运行版本」中选择「依赖修正」，可以比较修正来源、新增和移除的上游。文档状态和待确认计划提醒集中在「文档与提醒」。
在「健康检查」中按严重程度筛选问题，点选条目核对关联运行、文件或文档。页面显示导出时的状态，需要重新导出才能看到后续变化。

影响评估沿用增量扫描范围，受保护目录与未登记关系可能造成遗漏。文件变化仅提示核查，不触发自动失效。

## 健康检查与跨会话交接

```bash
bioflow health --severity error
bioflow --json health --limit 20
bioflow handoff
bioflow handoff --session-key review-42
```

`health` 提供问题位置和处理建议。需要检查数据库完整性或恢复中断操作时，继续用 `bioflow doctor`。
交接前用 `bioflow checkpoint save --spec checkpoint.json` 保存任务和引用。新会话用 `handoff` 核对最近的检查点，
多人或多任务项目建议指定会话键。摘要突出尚未解决的问题、同一节点的新版本、受影响文件和下一步。
检查点内容仍需人工确认。没有检查点时，默认列出未完成运行和项目风险。

## 修正已登记依赖

**从仪表盘选择上游**。点选一条运行，打开「编辑上游依赖」，搜索并勾选要保留的所有上游。
核对增删差异，填写原因，下载 `dependency.json`。在对应项目中按实际下载路径预览，确认后再生成和应用计划。

```bash
bioflow dependency review ../dependency.json
bioflow dependency review ../dependency.json --prepare
bioflow plan apply <plan-id> --digest <digest>
```

页面不会直接保存到项目。项目发生登记变更后需要重新导出页面再选择。生成计划后请直接使用返回的计划 ID 和摘要。

先通过 `bioflow run list` 找到运行 ID。下例将一个上游替换为另一个已登记运行，两个选项均可重复。

```bash
bioflow dependency history <run-id>
bioflow dependency revise <run-id> --remove <old-id> --add <new-id> --reason "核对上游登记"
bioflow dependency revise <run-id> --remove <old-id> --add <new-id> --reason "核对上游登记" --prepare
bioflow plan apply <plan-id> --digest <digest>
```

确认后，同一逻辑节点新增一个未验证版本。原运行、输出、分支和原有下游保持不变。
若要重新采用第 1 版的上游，可预览 `bioflow dependency revise <run-id> --from-version 1 --reason "恢复历史依赖"`。
[版本和影响规则](docs/INTEGRATIONS.md#6-依赖修正与影响评估)说明了文件引用、影响计数与 MCP 接口。

## 交互式分析依赖图

在项目目录运行 `bioflow web --port 0`，用浏览器打开终端给出的回环地址。默认展示全部已登记的运行版本与依赖。每个节点代表一次运行，箭头从上游指向下游。单独的 HTML 依赖图已移除。终端仍支持 tree、JSON、DOT 和 Mermaid。仪表盘及扫描审核页的 HTML 导出不受影响。

- 选择节点，在侧栏核对运行、校验、有效性、审阅、续用资格、参数、文件与作业记录。历史执行成功不保证当前能续用。
- 按节点名称、方法或运行 ID 搜索。模块和状态筛选保留匹配项之间的边。分支范围包括末端及所有祖先。点击「清除筛选」回到全项目。
- 「双向」「上游」「下游」控制所选节点的传递依赖高亮。拖动画布平移。点击画布后滚轮缩放，或使用加减按钮。方向键平移，0 适应窗口，Esc 取消选择。大规模项目用 Canvas 绘制，搜索缩小范围后可以逐个聚焦节点。
- 新运行、依赖变化和观察到的文件变化会更新页面。刷新不重置手动平移或缩放。如需看到视野外新增的节点，可点击「适应窗口」。断线时保留上次图形并标记待同步。页面重载在当前标签页内恢复视角。
- 全图接口不包含参数、文件列表、命令和原始证据。详情按需读取。严格离线部署仍须在操作系统层面隔离浏览器、驱动、解析器与全部子进程。

## 正式文档检查和追加

`bioflow progress inspect` 和 `bioflow params inspect` 只读检查结构。
需要保留旧记录时，在对应的 `preview` 命令上加 `--append`。
完整示例及二级、三级模块标题配置见[正式文档管理](docs/INTEGRATIONS.md#正式文档管理)。
`status`、`doctor` 和上下文查询会提示外部修改、已登记文档丢失和失效后未更新正文的模块。
详见[文档状态说明](docs/INTEGRATIONS.md#核对正式文档与项目状态)。

## 项目上下文与 Codex 技能

接手项目和管理分析分支用默认 `mcp`。调用 `open_project` 查看模块布局、可用结果、分支和三份根目录文档。
用 `create_branch` 关联末端运行，用 `compare_branches` 核对候选路径。保存和恢复检查点时传入对应的
`module_id` 和 `branch_id`，避免同名会话切换到其他分支。

[skills](skills/) 提供七个按需加载的 Codex 技能，详细分工和调用示例见[项目接入指南](docs/INTEGRATIONS.md#项目接手和技能)。
可将需要的 `skills/bioflow-*` 目录复制到 `$CODEX_HOME/skills/`，未设置时使用 `~/.codex/skills/`。
安装 Python 包不会自动改写 Codex 配置。新建完整项目用 `bioflow init --workspace`，生成一份 [AGENTS.md](src/bioflow/templates/AGENTS.md)。轻量初始化时可选 `--agents-snippet`，单独导出 `AGENTS.bioflow.md` 供手动合并。

## MCP 接入

所有模式默认返回紧凑 JSON 文本并保留结构化结果。只消费文本的客户端可在 `mcp` 后加 `--lean`，
让每次调用只传一份 JSON。详见[精简响应和任务记忆](docs/INTEGRATIONS.md#精简响应和任务记忆)。

只查上下文时，可在客户端启动参数的 `"mcp"` 后追加 `"--context-only"`。该模式只提供
`open_project`、`get_context`、`get_handoff`、`resume_session`、`inspect_node`。
需要登记、保存检查点或审批时使用默认完整模式。两种模式均会复用同一进程内近期相同查询的排序，
每次重新核对运行状态、文档和所选视图要求的产物可用性。

只需要登记外部作业并跨会话续接时，可在下方 `args` 的 `"mcp"` 后追加 `"--agent"`。
该模式只提供 `get_context`、`start_handoff`、`resume_session`、`finish_handoff`。
[交接参数与重试规则](docs/INTEGRATIONS.md#外部作业交接模式)中列出了调用顺序。以下为默认完整模式。

```json
{
  "mcpServers": {
    "bioflow": {
      "command": "/path/to/.venv/bin/bioflow",
      "args": ["--project", "/data/Project/Safflower_scRNAseq", "mcp"]
    }
  }
}
```

- 项目根在启动时固定，工具参数不接受路径，无法切换到其他项目。
- 只读工具：`open_project`、`get_handoff`、`get_project_health`、`get_project_status`、`get_project_policy`、`get_context`、`get_analysis_graph`、
  `resume_session`、`get_checkpoint`、`find_nodes`、`compare_branches`、`get_plan_approval`、`inspect_node`、
  `list_external_jobs`、`list_artifacts`、`validate_outputs`、`preview_invalidation`、
  `preview_prune`、`inspect_documents`、`preview_progress`、`preview_parameters`。
- 4.2.0 兼容性限制。下列登记工具和 prepare_approval、start_handoff、finish_handoff 暂无 CLI 签发的同范围令牌，调用会拒绝写入，请在本地 CLI 办理。包括 `create_branch`、`register_analysis`、`finish_analysis`、`register_artifact`、`save_checkpoint`
  和 `record_job_observation`（设 `BIOFLOW_MCP_READONLY=1` 可全部关闭写入）。
- 受控变更：`invalidate_node`、`accept_branch`、`prune_branch` 只接受
  `approved_plan_token`，令牌必须由本地 CLI `bioflow plan approve <plan-id>` 签发，一次性、绑定计划与 revision。
- 没有永久删除、归档、正式进度写入、任意命令执行入口。

换会话后，想快速接续任务可用 `resume_session(session_key="review-42", detail="memory")`，
CLI 对应 `bioflow --json checkpoint memory --session-key review-42`。需要项目级风险和变化时用 `get_handoff(session_key=...)`。需要运行参数、实际输入产物和作业观测时再用 `resume_session(session_key=...)`。
需要完整检查点或按检查点 ID、模块和分支定位时，可用 `get_checkpoint`。
`register_analysis`、`finish_analysis` 和 `save_checkpoint` 通过 MCP 提供嵌套参数 schema。
`get_context` 默认精简，`save_checkpoint` 和 `finish_analysis` 原有写入回执仅适用于旧版，4.2.0 未授权请求返回错误。
这三个工具支持 `detail="full"` 读取完整字段。
完整 MCP 中，按需选择上下文粒度可以减少重复传入大段参数和产物路径。

| 需要的信息 | 推荐调用 |
| --- | --- |
| 项目规则、分支和候选运行 | `open_project(detail="index")` |
| 根据查询和检查点选择视图 | `get_context(detail="auto", session_key="review-42")` |
| 接续当前任务，优先读关联运行、上下游和文件 | `get_context(detail="task", session_key="review-42")` |
| 只定位运行及版本 | `get_context(detail="index", top_k=3)` |
| 核对产物、路径及当前可用性 | `get_context(detail="summary", top_k=3)` |
| 同时查看参数 | `get_context(detail="compact")`，MCP 默认 |
| 需要策略、来源和时间 | `get_context(detail="full")`，CLI 默认 |

`auto` 根据关键词选择视图并返回 `selected_detail`。没有检查点或其他线索时只列候选。
需要确认文件可用性时显式指定 `summary`。CLI 可用 `bioflow --json context --detail auto --session-key review-42`。

`task` 按指定会话最近一次检查点自动筛选，默认最多 3 条当前运行、3,000 个 JSON 字符，服从更小的项目默认值。
没有可用线索时按近期运行返回。可用 `bioflow --json context --detail task --session-key review-42`。
[任务预算与重复检查](docs/INTEGRATIONS.md#任务预算与重复检查)说明了排序、文件省略和缓存更新条件。

`index` 不检查产物是否可用。已知具体任务时可以直接查询所需粒度。CLI 示例为 `bioflow context --detail index --top-k 3 --max-chars 1500`。

返回 `next_cursor` 时，沿用原查询并传 `cursor` 继续读取。CLI 对应 `context --top-k 3 --cursor <游标>`。
详见[上下文分页](docs/INTEGRATIONS.md#上下文分页)。

**跨会话复用任务记忆**。获取 `resume_session(detail="memory", session_key="review-42", since="start")`
后，保存同一任务的检查点时附上 `memory_token`。下个进程仍持有原快照时，将其令牌作为 `since` 获取变化。快照丢失时传 `since="lost"` 重新取页。
CLI 支持 `checkpoint memory --since-file`。详见[精简响应和任务记忆](docs/INTEGRATIONS.md#精简响应和任务记忆)。

**长期任务**。最近 8 个连续检查点之外，保留最多 24 条历史完成摘要和重复计数。
`checkpoint memory --session-key today --compare-session yesterday` 只省略同任务、同模块、同分支已知的完成项。
`memory` 与 `context --detail auto --session-key today` 根据同会话实际回执收紧默认字符预算。
显式预算及增量快照使用固定预算。参见[客户端回执接入](docs/INTEGRATIONS.md#客户端用量-hook)。

**实际 Token 统计**。用 `bioflow --json tokens --file usage.jsonl` 读取客户端导出的模型回执。
也可把单次回执放入检查点的 `evidence.token_usage`，再用 `resume_session(detail="usage", session_key="review-42")` 汇总。
[用量统计](docs/INTEGRATIONS.md#模型用量统计)说明了适用格式和去重规则。

**跨进程查询和大目录**。集中登记完成后，执行一次 `bioflow index warm`，后续 CLI 和 MCP 可复用索引。发生变化后可执行 `bioflow index warm --incremental`。
保存检查点或记录作业观测时可复用已有图和登记基线。`bioflow index stats` 的
`warm_cache.stale_entries` 列出需重算的项。普通查询不写入缓存。仅在本地 Linux 文件系统上，
可以用 `BIOFLOW_WATCH=1 bioflow mcp` 让长驻进程增量核对变化。共享存储建议保留默认扫描。
详见[缓存和目录监听](docs/INTEGRATIONS.md#缓存和目录监听)。

**长会话增量刷新**。在完整或只读上下文模式中，首次使用 `get_context(detail="summary", since="start")`，
之后保持查询条件，传入上次返回的 `data.token` 作为 `since`。收到 `unchanged` 时沿用上次结果，
`delta` 时合并变化，`snapshot` 时以 `data.context` 替换旧页。如果之前的内容已被会话压缩丢弃，重新使用 `start`。

**跨会话复用**。如需在重启 MCP 后继续比较，用显式 `session_key` 查询，在完整模式调用
`save_checkpoint` 时传入 `context_token`。保有对应首页时，下一次可用原条件加原令牌作为 `since`
读取差异。只保存 ID 和摘要，不能还原丢失的页面。详见[跨会话复用](docs/INTEGRATIONS.md#跨会话复用)。

CLI 跨进程比较可以把基准快照存到项目外，文件可能含项目路径和参数，请妥善保管。

```bash
bioflow --json context --detail summary --since start > ../context-base.json
bioflow --json context --detail summary --since-file ../context-base.json
```

只跟踪当前查询首页的可见内容。条目移出首页也可能来自排序变化。文件状态按所选视图重新检查。
[增量合并规则和限制](docs/INTEGRATIONS.md#增量上下文)说明了如何处理预算裁剪、告警、失效和翻页。

`get_context` 在关键词无匹配时返回空结果和 `no_matches`，并报告执行、校验和审阅状态。
成果查询将文件存在（`exists`）、本次完整性核验（`integrity_verified`）和续用资格（`reusable`）分开。检查点中的 `available` 只反映文件和生成运行的基础状态。续用前须确认 `reusable=true`，并检查上游风险、待审决定和完整查询范围。弱指纹、摘要跳过、未知状态、缺失退出码及校验失败均须复核。仅登记元数据的 RDS、BAM、FASTQ 仍可定位，不能充当已验证内容。MCP 默认过滤不可续用成果，诊断历史时可传 `valid_only=false`。只读 recover 将无法核实的文件列为 `integrity_unverified`，不自动更新摘要。

探索性运行的科研结论仍待确认。已删除或发生元数据变化的文件列在 `unavailable_artifacts` 中。

Agent 可用 `find_nodes` 获取运行登记所需的节点 ID，用 `compare_branches` 对比输入、参数、指标和共享运行。
需要变更项目状态时，`prepare_approval` 返回待审计划的摘要、影响、有效期和审阅命令。
Agent 把说明交给用户。用户核对并签发一次性令牌后，Agent 调用指定的 MCP 工具应用计划。

外部作业用 `record_job_observation` 保存调度器命名空间、作业 ID、状态、观测时间和项目内日志路径。
换会话后用 `resume_session` 查看关联作业，或用 `list_external_jobs` 单独查询。
实际运行结果由 `finish_analysis` 登记。 [外部作业接入示例](docs/INTEGRATIONS.md#外部作业交接)

### 同名任务与重开

需要区分同名任务时，首次保存指定 `task_action=create`。返回的 `task.task_id` 在本项目内标识任务，`task.step_id` 标识当前步骤。未指定步骤时由项目分配。例子使用临时任务记录，不会确认科学结论。

```bash
bioflow --json checkpoint save --spec - <<'JSON'
{"task":"核对图表","session_key":"daily","task_action":"create","step_id":"review","next_steps":["核对来源"]}
JSON
bioflow --json checkpoint show --task-name 核对图表
bioflow --json checkpoint memory --session-key daily --task-id "$TASK_ID"
```

将返回的任务 ID 保存到 `TASK_ID` 后再执行最后一条。后续保存传入 `task_id` 和完整的本次检查点内容，可换会话键，模块和分支保持不变。省略 `step_id` 延用上一步，切换步骤时显式提供新 ID。以下动作均通过检查点 JSON 的 `task_action` 选择。

| 动作 | 效果 |
| --- | --- |
| `save` | 保存当前任务，默认动作 |
| `rename` | 更新名称，保留任务 ID 和步骤历史 |
| `complete` | 标记任务完成，后续继续前先重开 |
| `reopen` | 重开并隔离旧的完成记录，需清空本次已完成列表 |
| `replace` | 指定要替代的旧任务 ID，新建独立任务，保留替代关系 |

检查点通过本地 CLI 保存，当前 MCP 的 `save_checkpoint` 写入会被拒绝，`resume_session` 可传 `task_id`，`get_checkpoint` 可传 `task_id` 或 `task_name`。旧文本检查点原样保留。按名称查询只列候选，历史可按检查点 ID 查看。没有使用结构化身份的旧客户端仍可按会话连续保存文本任务。

### 保存运行选择的理由

`bioflow decision propose --spec choice.json` 仅记录建议。文件中填写 `task_id`、`run_id`、`reason` 与备选运行 ID 数组 `alternatives`。更改已有选择时再填写 `supersedes_id` 指向当前决策。即使要恢复早期版本，也需新增建议并说明理由。

用 `bioflow decision show --task-id "$TASK_ID"` 分别核对当前选择、历史与待审建议。记录保留任务、步骤、模块、分支、运行版本、文件引用、审阅者与时间。步骤切换或任务重开后，不继承其他步骤或旧代次的决定。

人工审阅者在可信本机交互终端执行 `bioflow decision review "$DECISION_ID" --accept` 或使用 `--reject`，阅读展示内容并输入完整决策 ID。非交互输入及 MCP 调用无法审阅。审阅者字段来自本地会话，用于追踪，不能证明真实身份。接受建议不改变运行的科学审阅状态。证据变化时，交接显示待复核原因，历史记录仍可查。

## 安全边界

- 路径校验：拒绝绝对路径、`..`、符号链接组件、`.bioflow` 元数据与 `Database/` 等受保护目录。
- 原始数据只登记（`ownership=external`、`protected=true`），永不移动或删除。
- 默认登记元数据。文件操作前重新检查身份和已有摘要。元数据一致不能证明内容相同。恢复和永久回收可能涉及内容哈希。
- 写操作在 `BEGIN IMMEDIATE` 事务内完成并写审计事件；同一项目单写入进程（文件锁）。
- 归档采用可恢复状态机 + 逐文件操作日志；`doctor` 给出重试/补登记/人工处理建议，绝不盲目覆盖。
- 正式进度写入：SHA-256 前缀校验 + 临时文件 + 同目录原子替换；不支持的结构直接拒绝，不猜测格式。
- 永久回收默认关闭（`cleanup.permanent_delete_enabled: false`），只能由 CLI 通过
  `gc --purge` → `plan apply` 完成；artifact 行、指纹与墓碑事件保留，MCP 无此入口。

## 历史基线（1.0.7，以下验收记录仅适用于旧版）

[v1.0.7 正式版](https://github.com/Ian-art222/BioFlow/releases/tag/v1.0.7) 保留 schema v4。新版包含 CLI、MCP、便携工作区、离线审核页、任务记忆和增量缓存。
`index warm --incremental` 支持按变更运行和新增依赖边更新图。详见[变更记录](CHANGELOG.md)。

- P0（FR-01 ~ FR-17）：全部完成。
- FR-18 永久回收：已实现，默认关闭，只能由 CLI 计划确认；保留墓碑，MCP 无入口。
- FR-19 校验：`validate --deep` 支持 Python/R/Shell 语法、TIFF DPI、PDF 字号、XLSX 字体/冻结窗格/筛选；
  字体渲染与图注语义仍为人工项；缺少可选库时降级为 `manual`。
- FR-20 检索：SQLite FTS5（优先 trigram，回退 unicode61 + LIKE），`index rebuild/stats` 可重建；状态始终实时过滤。
- FR-21 环境：`env collect` 使用固定探针（platform/python/R sessionInfo），保存为未确认证据，不执行分析脚本。
- FR-22 恢复：`recover` 只补登记可证明一致的归档中断与缺失文件；指纹漂移只报告，不自动刷新或失效。
- FR-23 平台扩展：提供交互式 HTML 和 Mermaid 图与 Codex/Claude Code/Snakemake 集成说明，不自动改写客户端配置。
- FR-13 增强：`progress inspect` 只读检查真实模板结构；一级章节标题可用配置适配，不猜测格式。

可用 `directories.source_root` 适配副本中遗留的绝对引用。编号文本仅支持结构检查。
已在真实项目副本核对 3,522 个条目，验收前后无元数据变化，严格检查仍报告 26 份历史脚本位置错误。
已在实际 Codex 宿主中核对检查点恢复，并在单机 XFS 上验证 Open MPI 多进程。
Codex 原生命令 Hook 支持自动登记用量与恢复检查点。多条运行的可见状态完全相同时，Hook 只附带一次共享状态。见[配置与离线验证](docs/INTEGRATIONS.md#codex-自动-hooks)。
跨主机 HPC/NFS 仍待现场验证，已有[本地故障模拟](docs/REAL_PROJECT_VALIDATION.md#本地共享存储故障模拟)。
构建时的验收记录见[发布清单](docs/RELEASE_CHECKLIST.md)。
真实项目只读验收：`python scripts/readonly_acceptance.py --extended --project <只读副本>`，
说明见 [docs/REAL_PROJECT_VALIDATION.md](docs/REAL_PROJECT_VALIDATION.md)。

## 开发

```bash
pip install -e '.[dev,mcp]'
pytest -q
ruff check src tests
```

接续仓库开发请先读 [贡献指南](CONTRIBUTING.md) 和 [短交接页](docs/dev/NEXT.md)。

项目需求、技术设计、测试证据与设计取舍见 [PRD](docs/PRD.md)、[TDD](docs/TDD.md)、[开发记录](docs/DEVELOPMENT.md)和[设计决策](docs/DESIGN_DECISIONS.md)。
示例（合成数据）：`examples/synthetic_scRNAseq/`。

## 许可

[MIT License](LICENSE)。

## 陈述与证据

用 `bioflow --json claim register --spec claim.json` 登记待审陈述。以下 ID 需替换为项目中同一运行及其输出的 ID。

```json
{
  "text": "样例组 A 的读数上升",
  "scope": ["A"],
  "links": [{
    "run_id": "RUN_ID",
    "artifact_id": "ARTIFACT_ID",
    "relation": "supports",
    "locator": {"section": "结果表", "panel": "A"},
    "scope": ["A"]
  }]
}
```

每条链接选用 `supports`、`opposes`、`limits` 或 `unverified`，可用 `excerpt` 附不超过 400 字符的审阅片段。修订时把上一版本的 `id` 填入 `supersedes_id` 并提交完整证据列表。各版本独立保存，新增版本始终待审。登记不修改稿件、既有审阅结论或计算依赖。

### 核对数值

在链接的 `locator` 中增加 `number` 对象，再用 `bioflow --json claim check VERSION_ID` 检查登记的陈述版本。下面的规则用十进制四舍五入将 1.225 核为 1.23。也可选 `half_even`。

```json
{
  "key_column": "id", "key": "k", "group_column": "group", "group": "test",
  "column": "value", "unit_column": "unit", "unit": "mg",
  "expected": "1.23", "places": 2, "rounding": "half_up"
}
```

只支持已登记、项目自有且未受保护的 UTF-8 CSV 和 TSV 小表，最多 2 MiB、20,000 条记录、128 列。图版索引在同一定位器填写 `panel`，精确匹配表中的同名列。按组和主键唯一定位，不使用行号。只返回选中值与核对字段。方向按正负号判断，不推测比较组顺序。数值匹配不表示科学结论成立。

### 比较分支的效应

在每个分支末端运行的 `evidence.comparison` 记录如下声明。使用 `bioflow --json branch compare left right`，多个分支均与首个分支对照。

```json
{
  "samples": ["s1", "s2"], "contrast": ["trial", "control"],
  "background": "set-1", "annotation": "v1", "statistic": "log2 ratio, FDR<0.05",
  "results": {"item1": {"effect": "-0.2", "significant": false}}
}
```

`samples` 按集合比较，`contrast` 按给定顺序比较。其余口径需完全一致。每个分支需有一个可续用末端。比较结果在 `comparisons` 中，`delta` 为右侧减左侧，`direction_changed` 反映正、负或零之间的变化。缺失记录、未提供显著性与明确不显著分别显示为 `missing`、`unknown` 和 `not_significant`。系统不推断统计阈值或推荐分析方法。

`bioflow --json impact --path PATH` 的 `claims` 列出受当前变化影响的最新陈述版本、链接、运行、成果和图版。图形变化只触发人工复核，不能据此判断数值变化。声明范围中未被支持链接显式覆盖的项目列在 `scope_gaps`。

`independent_support` 表示在已登记关系内仍可续用、未发现共享运行或共享文件的支持链接。若声明了数值，还须通过定位核对。其中来源运行满足正式证据条件的子集列在 `formal_support`。这些提示不证明统计独立性，也不接受或否定任何陈述。

### 只读审阅

在本机工作台的“证据审阅”中点选陈述，查看上一版本、引用片段、反证、数值定位和范围缺口。点击运行名跳转到追溯图。可用项目相对路径反查脚本、输入或表格关联的陈述。

- CLI 用 `bioflow --json claim show` 列出最新版本。用 `--version-id ID` 查看详情，或用 `--path PATH` 反查。
- 完整 MCP 目录中用 `get_file_impact(section="claims", version_id=ID)`，反查时将版本参数换为 `path`。
- 默认每页 20 项，可按 `next_offset` 续读。只显式展开单个版本的证据，不传原表或脚本正文。审阅页只提供核对依据，所有稿件和人工审阅记录保持不变。

## 变更提案

用 `bioflow --json proposal preview BEFORE_ID AFTER_ID` 比较同一分析节点的两个明确运行版本。以第一个版本及其下游为预计影响范围，列出参数变化、上游文件登记与现场指纹、分支、输出、陈述和图版定位。检查 `unknown_inputs` 和 `risks`，未登记关系无法自动补全。预览不改项目。摘要绑定项目、修订号及当前文件观察，文件更新后需重新预览。

`bioflow --json proposal redo TARGET_ID [TARGET_ID ...]` 按登记的必需依赖给出重做顺序。多个目标共享的上游只列一次。访问到已校验、可续用且输出身份匹配的运行时将它列入 `reuse` 并停止回溯。请核对 `unknown_inputs` 和 `uncertainties`。工具不估计未知成本、不自动改选其他版本，也不会执行清单中的步骤。

### 限定单个提案的浏览器审阅

默认 `bioflow web` 只读。若要记录审阅，先在可信本机终端核对预览并执行以下步骤。

1. `bioflow proposal prepare BEFORE_ID AFTER_ID --digest PREVIEW_DIGEST` 再次核对预览并冻结计划。
2. `bioflow plan show PLAN_ID` 核对内容后，用 `bioflow plan approve PLAN_ID` 签发一次性令牌。
3. `bioflow web --review-plan PLAN_ID` 在本地终端隐藏输入令牌。不要把令牌粘贴到浏览器或聊天中。
4. 核对工作台的提案内容，点“记录已审阅”。来源、修订或授权变化时提交会被拒绝。提交结果不明请先核对计划状态和事件。

此模式仅允许登记指定提案的审阅事件。它不会采用运行版本、确认科研结论、重算、删除文件或更新正式文档。请在可信单用户环境使用，完成后退出工作台。

### 导出与离线复核

在项目中选定陈述版本，以下 Bash 示例用 `noclobber` 保护已有文件。可在项目外的另一台已安装 BioFlow 的机器上执行第二条命令。带全局 `--json` 的导出也能直接校验。

```bash
(set -C && bioflow claim export VERSION_ID > trace.json)
bioflow --json claim verify trace.json
```

单文件 JSON 包上限 16 MiB。清单只含所引运行及登记上游，分别列出步骤版本、依赖、参数和环境摘要、证据关系与定位摘要。用 `external` 查看未打包的文件和导出当时的异常，用 `unknown_inputs` 查看登记缺口。路径、原文、脚本、凭据和原始数据不随包传递。摘要可用于比对，仍可能被猜测或关联，分享前请复核。

`ro-crate-metadata.json` 是内嵌的 RO-Crate 字段映射，其中 `manifest.json` 指规范化的 `manifest` 对象。离线核对两项的 SHA-256、图引用与证据绑定。校验成功仅表示包内可追溯，不能证明来源真实性、外部文件仍可用或结果可重算。

### 中断恢复和撤销

提交结果未知时，先重开项目，用 `bioflow --json proposal replay PLAN_ID` 检查原提案。对照 `reviews` 中已提交的事件和 `status`。没有收到响应时请勿直接重复提交。回放只读，分别给出当时快照、当前检查和改变的字段。文件只保留观察信息，未保存的历史内容不可恢复。

如决定关闭该提案，先核对回放中的 `withdraw_digest`，再运行 `bioflow --json proposal withdraw PLAN_ID --digest WITHDRAW_DIGEST` 生成撤销计划。检查新计划后，用 `bioflow plan apply NEW_PLAN_ID --digest NEW_DIGEST` 应用。只有本机 CLI 可操作，原始运行、文件、审阅事件及科学决定均保留。

### 4.2.0 跨会话只读核对

在获准本机以 CLI 保存结构化任务。首次用 `bioflow --json --project "$PROJECT" checkpoint save --spec -` 输入含 task、session_key、task_action=create 的 JSON。续存用返回的 task.task_id，省略 task_action，带上当前任务、范围、运行、成果、已完成步骤、下一步和阻塞信息。MCP 的 save_checkpoint 保留兼容接口，当前拒绝写入。只读环境不得转用 CLI 写入。

新客户端以 get_handoff 获取最近检查点。按检查点 ID 查 get_checkpoint，再按 session_key 和 task_id 调用 resume_session 核对 full、memory 与 step_id。记录缺失、任务不符、内容截断或新修订出现时停止，重新读取或请人选择。最近保存的任务不一定是指定任务。decision 只表示经审阅的选择，pending_count 表示待审数量。唯一待审建议另有 pending_decision，多个建议请查 decision show。decision_review、开放错误或证据不可用时只作核查，禁止自动批准、导出或执行检查点文字。
