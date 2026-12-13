# BioFlow 技术设计文档（TDD）

- 版本：v0.1.0（开发基线）
- 日期：2026-12-11
- 状态：拟定技术规范，尚未实现或测试
- 配套：BioFlow_PRD.md
- 设计原则：CLI 为产品，MCP 为适配层，管理核心不依赖 LLM，科研分析由外部工具执行。

## 1. 架构与边界

```mermaid
flowchart TD
    U[科研人员] --> CLI[Linux CLI]
    A[Codex / Claude Code] --> MCP[MCP stdio adapter]
    CLI --> S[Application services]
    MCP --> S
    S --> P[Project and Policy]
    S --> G[Graph and Branch]
    S --> F[Artifact and File Operations]
    S --> C[Context and Checkpoint]
    S --> D[Progress and Parameters]
    P --> R[Repository layer]
    G --> R
    F --> R
    C --> R
    D --> R
    R --> DB[(SQLite)]
    F --> FS[Project files]
    D --> FS
```

依赖方向：CLI/MCP → application services → domain/repository/filesystem。禁止 CLI 和 MCP 分别实现业务规则。MCP 不调用 shell 字符串执行管理操作，直接调用结构化服务函数。核心不导入 Typer、Rich 或 MCP SDK。外部 R/Python/Shell/Slurm 负责分析；本工具只管理其生命周期事实与成果。

V0.1 采用单 Python 进程的 CLI 或单本地 stdio MCP 服务，多进程共享数据库需使用锁与事务。无后台守护、默认联网、模型推理、HTTP 服务或独立数据库服务器。

## 2. 技术栈与版本策略

| 层 | 建议技术 | 说明 |
|---|---|---|
| Runtime | Python 3.11+ | Linux；UTF-8，路径使用 pathlib |
| Packaging | pyproject.toml + hatchling 或 setuptools | 选择其一；提供 console_scripts |
| Configuration | PyYAML safe_load + Pydantic | 类型校验，拒绝未知关键字段或明确告警 |
| Persistence | sqlite3 | 标准库；SQL 迁移、事务、外键 |
| Graph | NetworkX | DAG 校验、祖先/后代计算；SQLite 是持久数据源 |
| CLI | Typer + Rich | 人类输出和 JSON 结构化输出 |
| MCP | 官方 Python MCP SDK（FastMCP 接口） | 本地 stdio；实现时固定并测试 SDK 版本 |
| Search | SQLite FTS5，中文使用可用 trigram 或确定性回退 | v0.1 模块匹配和限量检索即可 |
| Validators | ast、R parse、Pillow、openpyxl、PyMuPDF | P1 扩展，可选依赖 |
| Test | pytest + pytest-cov | 单元、集成、CLI、MCP、故障注入 |
| Lint | Ruff | 代码风格与静态检查 |
| License | 建议 MIT | 发布前确认 |

实际版本及安装命令由开发时锁定并在 Linux 测试，本文中的 CLI/MCP 名称为拟开发契约，并非已存在的 API。软件不依赖商业 API Key。MCP SDK 和 Codex 配置格式须以当时安装版本的官方文档及运行测试为准。

## 3. 源码结构

```text
bioflow/
├── AGENTS.md
├── README.md
├── LICENSE
├── CHANGELOG.md
├── pyproject.toml
├── docs/
│   ├── PRD.md
│   ├── TDD.md
│   ├── DEVELOPMENT.md
│   └── DESIGN_DECISIONS.md
├── src/bioflow/
│   ├── __init__.py
│   ├── core/
│   │   ├── models.py
│   │   ├── errors.py
│   │   ├── policy.py
│   │   ├── graph.py
│   │   ├── paths.py
│   │   ├── fingerprints.py
│   │   └── state_rules.py
│   ├── services/
│   │   ├── project.py
│   │   ├── modules.py
│   │   ├── nodes.py
│   │   ├── branches.py
│   │   ├── artifacts.py
│   │   ├── context.py
│   │   ├── checkpoints.py
│   │   ├── progress.py
│   │   ├── parameters.py
│   │   ├── cleanup.py
│   │   ├── doctor.py
│   │   └── validators.py
│   ├── storage/
│   │   ├── database.py
│   │   ├── repositories.py
│   │   └── migrations/
│   │       └── 0001_initial.sql
│   ├── cli/
│   │   ├── main.py
│   │   └── rendering.py
│   ├── mcp/
│   │   ├── server.py
│   │   └── tools.py
│   └── templates/
│       ├── bioflow.yaml
│       ├── AGENTS.md
│       └── profiles/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── e2e/
│   └── fixtures/
└── examples/
    └── synthetic_scRNAseq/
```

项目使用 src layout，模板及迁移 SQL 作为包资源分发。CLI 入口拟为 bioflow = bioflow.cli.main:app；MCP 入口 bioflow mcp（同一安装包）。禁止在用户科研路径开发测试，测试使用独立临时目录及合成数据。

## 4. 项目文件与配置

### 4.1 项目定位

- CLI 全局参数 --project /absolute/project/root 优先；未给出时从 cwd 向上查找已初始化 bioflow.yaml + .bioflow/state.sqlite，找到最近的根目录；不存在则报错，不隐式创建。
- 初始化命令允许在明确目标根目录创建配置和状态数据库；先提供 --dry-run 预览；既有非空配置不可覆盖。
- MCP 启动必须显式指定 --project，并固定 root；不允许工具参数切换到其他项目或任意路径。
- 模块由用户指定已有一级目录，使用稳定 module_id 与相对路径绑定。module prepare 仅创建对应的 Script/Figure/Table/Result 子目录，不创建一级模块。
- 文件路径规范使用项目根相对路径，数据库存 POSIX 相对路径，显示时可返回绝对路径；项目迁移可重新定位根目录并检查指纹。

### 4.2 项目配置示例

```yaml
schema_version: 1
project:
  name: Safflower-scRNA-seq
  language: zh-CN
  profile: scRNA-seq
directories:
  database: Database
  script: 1.Script
  figure: 2.Figure
  table: 3.Table
  result: 4.Result
  protected:
    - Database
  auto_create_top_level_modules: false
documents:
  progress: Project_Progress.txt
  parameters: Project_Parameters.txt
  progress_template: Database/Project_Progress_example.txt
  parameters_template: Database/Project_Parameters_example.txt
  auto_update_progress: false
  auto_record_confirmed_parameter_events: true
script:
  comment_language: zh-CN
  numbered_sections: true
  prefer_existing_tools: true
  refactoring_syntax_check_only: true
figure:
  formats: [pdf, tif]
  dpi: 300
  font: Arial
  min_font_pt: 6
  title: false
  bilingual_legend: true
table:
  format: xlsx
  font: Times New Roman
  font_pt: 12
  first_row_english_title: true
  freeze_panes: false
  auto_filter: false
resources:
  max_threads: 64
  max_memory_gb: 500
context:
  max_chars: 10000
  top_k: 5
  include_history_by_default: false
cleanup:
  archive_enabled: true
  permanent_delete_enabled: false
  allow_external_paths: false
  protect_unknown_references: true
```

配置合并顺序：通用默认 → 项目 profile → 项目配置 → 模块适用规则。用户指定的受保护路径不能被模块规则隐式解除；如存在冲突，按更严格的安全约束执行并报告。项目特异生信规则放在有明确作用域的 profile/模块说明，例如 DNBC4 的 filter_matrix 细胞白名单仅适用于相应项目。优先读取根目录 AGENTS.md，缺失时读取旧版 agent.md。init 不覆盖已有规则。

配置数值、类型、相对路径、保护规则在加载时校验；修改配置应产生 policy_changed 事件与旧新值摘要。敏感凭据不得写进配置。未启用工具的规则不应被显示为已经强制执行。

### 4.3 正式文档与管理状态

| 信息 | 权威来源 | 写入规则 |
|---|---|---|
| 当前分析有效状态、依赖、版本 | SQLite | 管理操作事务更新 |
| 经用户确认的正式进度叙述 | Project_Progress.txt | 仅明确命令、差异预览后更新 |
| 实际参数及运行证据 | run/parameter 记录 + Project_Parameters.txt | 登记实际参数；正式文档按模板和明确策略更新 |
| 实际数据、代码、结果 | 项目文件系统 | 外部分析产生，工具仅登记/安全归档 |
| 临时任务状态 | checkpoint 表/导出 JSON | 显式 checkpoint；可选宿主集成 |
| 索引与摘要 | 派生搜索索引 | 可重建，不当作科研权威 |

若失效操作造成正式进度中的旧叙述不再适用，不自动改 TXT；status/context 提示文档可能过时，输出实时有效状态。只将已核实并确认的正式文档片段与节点/版本关联后纳入有效上下文；未关联的历史文档当作待核实背景，不作为当前结论。

## 5. 领域模型：节点、运行版本、成果与分支

### 5.1 核心语义

- Module：用户定义的一级科研分析目录。
- Node：逻辑分析步骤，如细胞 QC、Harmony、聚类。
- Run：某 Node 的一次具体运行版本，具有不可变的输入、实际参数、脚本指纹；所有依赖边以 Run ID 为端点，不使用会变化的文件名或“最新节点”。
- Artifact：具体有版本的输出、脚本或证据文件；原始数据可登记为受保护外部输入，禁止管理性修改。
- Branch：命名的探索方向，保存一个或多个运行末端引用；闭包为这些末端及其全部祖先。多个分支可共享上游运行。分支接受与剪枝独立。
- Claim/Decision：与运行或分支关联的发现、确认决定与来源；没有证据不得作为正式科学结论。
- Checkpoint：某个任务/会话的已知状态，而非完整聊天记录。
- OperationPlan：对失效、剪枝、归档等操作的可审查冻结计划；绑定项目 revision、指纹与执行作用域。

### 5.2 状态维度

必须分离多种状态，避免把“运行成功”等价于“科学正确”。

| 对象 | 状态字段 | 允许值 |
|---|---|---|
| Run | execution_status | registered, running, succeeded, failed, interrupted, unknown |
| Run | validation_status | unverified, passed, failed |
| Run | review_status | exploratory, accepted, rejected |
| Run | validity | valid, invalidated, unknown |
| Artifact | storage_status | present, missing, archived, purged, unknown |
| Branch | status | exploratory, accepted, rejected |
| Claim | review_status | exploratory, accepted, rejected |
| Plan | status | prepared, applying, applied, partial, failed, expired |

使用 valid 表示依赖和登记状态当前一致，并不等于科学结论正确。默认创建运行 validity=unknown；完成后通过输入/输出检查得以 valid；完整人工确认可使 accepted。accepted 运行一旦上游无效，其 review_status 可保留历史“曾接受”，但 validity 改为 invalidated，绝不作为当前有效。文件归档与逻辑状态不互相替代。失效的旧运行不直接重新标 valid；修复方法创建新运行；可逆剪枝的恢复必须重新检查依赖及文件指纹，且不得恢复因科学错误被失效的节点。

状态转换通过 service 层校验，失败不可静默回退。分支接受要求末端为 succeeded、valid，或明确报告有哪些运行尚未确认；第一版不允许直接接受未知/失败/失效末端。接受分支不自动接受其全部科学 Claim。

## 6. 数据库设计（SQLite）

### 6.1 关系结构

以下表为逻辑 Schema；开发时通过 SQL migration 实现。主键使用 UUID（文本），时间统一 RFC3339 UTC，展示可本地化。JSON 字段以标准 JSON 序列化并由模型校验。

| 表 | 核心列与约束 |
|---|---|
| project_meta | project_id PK, schema_version, revision, name, created_at |
| modules | id PK, name, relpath UNIQUE, profile, created_at |
| nodes | id PK, module_id FK, logical_name, method_type, UNIQUE(module_id, logical_name) |
| runs | id PK, node_id FK, version INTEGER, execution_status, validation_status, review_status, validity, invalidation_reason, script_ref, method, params_json, env_json, command_json, input_complete BOOL, started_at, ended_at, evidence_json, created_at, UNIQUE(node_id, version) |
| run_dependencies | parent_run_id FK, child_run_id FK, role, PRIMARY KEY(parent_run_id, child_run_id, role), CHECK(parent != child) |
| artifacts | id PK, producing_run_id nullable FK, relpath, kind, ownership, protected BOOL, fingerprint_json, storage_status, size_bytes, created_at |
| run_artifact_refs | run_id FK, artifact_id FK, role (input/output/script/evidence), PRIMARY KEY(run_id, artifact_id, role) |
| branches | id PK, module_id nullable FK, name UNIQUE, status, created_at, accepted_at |
| branch_tips | branch_id FK, run_id FK, PRIMARY KEY(branch_id, run_id) |
| decisions | id PK, run_id/branch_id, type, text, evidence_json, review_status, created_at, reviewed_at, reviewer |
| parameter_events | id PK, run_id nullable FK, module_id FK, key, old_value_json, new_value_json, observed_at, evidence_json, confirmed |
| checkpoints | id PK, session_key, module_id nullable FK, branch_id nullable FK, task_json, created_at, supersedes_id nullable FK |
| operation_plans | id PK, kind, base_revision, request_json, plan_json, digest, status, created_at, expires_at |
| file_operations | id PK, plan_id FK, artifact_id FK, old_relpath, archive_relpath, expected_fingerprint_json, phase, error, updated_at |
| document_exports | id PK, kind, relpath, source_revision, sha256, timestamp |
| events | id PK, revision, actor, interface, action, target_type, target_id, reason, payload_json, created_at |
| context_docs | id PK, source_type, source_id, source_relpath, source_fingerprint, content, updated_at |

外键启用；限制随意级联删除科学记录。历史行保留墓碑而非删除。为 run_dependencies(parent_run_id)、run_dependencies(child_run_id)、run_artifact_refs(artifact_id)、artifacts(relpath)、branches(status)、runs(validity,review_status)、events(revision) 等建立索引。数据库新版本需 migration；启动时遇到不支持的高版本拒绝写入。事件与状态变更必须同一 SQL 事务提交。大文件内容不进入数据库。

### 6.2 文件身份和版本

同一相对路径可在历史上关联不同 Artifact，但同一时刻不能多个不同内容版本被声称为 present 且有效。登记时记录 size、mtime_ns、设备/inode（本地可用时）及可选 SHA-256，明确指纹强度。元数据指纹不是内容强校验；高风险归档前重新比对并拒绝不匹配。大型文件不默认全量哈希；提供显式强校验模式。

若外部工具覆写已登记文件，不能假装旧版本仍存在：标记旧 artifact 缺失/冲突，旧运行及依赖结果失效，登记新版本时明确新的输入/输出关系。数据版本最好使用不同路径，避免重复复制；不依赖 Git 存储 GB 级数据。

只有由 BioFlow 已登记、归属明确且非 protected 的生成文件可进入归档候选；原始资源、项目外路径、共享软/硬链接风险文件、目录递归删除和所有未登记文件默认排除。一个 Artifact 被其他运行用作 input/output/script/evidence 均计作引用。

## 7. DAG、分支与级联算法

### 7.1 基本约束

令 G=(V,E)，V 是 Run 及受保护输入节点（必要时将独立输入登记为 source run），E 方向为 parent → child，代表必需依赖。直接文件输入若有已知生产者，登记时同时产生对应 run dependency；未知生产者需要显式标记 incomplete，不自动猜测。

新边登记前检查两端存在、非自环、添加后无环；严格检查输入 artifact 的 producing_run 与边一致。依赖不完整的节点可以作为历史候选，但不可擅自声称完整可追溯，更不能自动清理其可能引用的文件。

### 7.2 级联失效

```python
# 伪代码：实际写入在事务服务中
affected = {root_run} | descendants(graph, root_run)
for run_id in affected:
    set_validity(run_id, "invalidated", reason)
    mark_current_claims_ineligible(run_id)  # 由当前状态派生，不删除历史
record_event("cascade_invalidate", root_run, affected)
```

只传播到明确登记的依赖后代；独立分支不受影响。若依赖存在未知部分，预览报告未登记风险，不能保证已覆盖真实全部依赖。任何分支末端闭包包含失效运行，都被实时报告 unusable；不修改历史接受决定，不自动重算或删除文件。

### 7.3 分支闭包与剪枝

Branch closure = tips ∪ 全部祖先。设目标废弃分支集合 T、明确保留的非废弃分支及活动/受保护引用集合 K：

```python
target_closure = union(closure(b) for b in T)
keep_closure = union(closure(b) for b in K)
exclusive_runs = target_closure - keep_closure
```

剪枝首先改变目标分支状态，排除其默认上下文；仅其中不被保留分支引用的运行可标记 rejected（保留科学错误导致的 invalidated 状态，不覆盖原因）。未归属分支的运行如果依赖待废弃节点，列为冲突/未知，不自动剪除，要求用户选择处理范围。

分支剪枝与节点强制失效的区别：共享上游默认保留；若用户明确要求删除必要共享节点，则拒绝剪枝并建议用户先查看级联失效影响。不能因为接受一个分支就自动剪除另外两个。branch compare 输出参数、输入版本、运行状态、可比指标和证据路径，不由程序替代科研判断。

### 7.4 文件清理候选

清理集合须同时满足：

1. 文件已登记并归属待处理运行独占成果，非原始数据/保护路径。
2. 所有直接引用和同路径别名均无保留/活动/未知引用；文件拥有者与引用一致。
3. 当前指纹与预览时一致，文件存在且是允许操作的普通文件。
4. 不包含数据库文件、配置、正式文档、未登记文件、共享脚本、符号链接、外部路径；硬链接或跨设备移动默认拒绝。
5. 没有未结束分析运行使用它，用户已明确确认操作范围。

只有可证明安全的文件进入 executable 清单；其余列为 blocked，并给出原因。保留历史节点、事件和结论来源元数据；默认不物理删除。

## 8. 事务、安全归档与恢复

### 8.1 变更和并发

每次写操作以 BEGIN IMMEDIATE 短事务执行，检查外键、项目 revision、目标状态并写 events；revision 单调增长。SQLite 设置 busy_timeout；默认选择与目标文件系统兼容的日志模式，不能假定 NFS/并行文件系统支持 WAL 或可靠锁；本地 SSD 可经测试启用 WAL。对于 HPC 共享文件系统，默认限制单写入进程；不可靠锁环境应拒绝并发写入或将项目状态经明确配置放在可靠本地磁盘（避免多副本混乱）。

### 8.2 预览与确认

preview 构造包含目标、受影响运行、所有文件、protected/blocked 列表、指纹、estimated_bytes、base_revision、expires_at 的 OperationPlan，计算规范 JSON SHA-256 digest。纯 --dry-run 不写数据库或文件；需持久确认时显式创建计划。apply 时必须提供 plan_id 或可校验计划文件 + digest，重新检查 revision、路径和指纹；任何变化使计划失效，要求重新预览。MCP 可读预览；高风险确认及文件物理操作由 CLI 控制。不能把 MCP tool 参数中的 confirmed=true 当作真实用户授权。

### 8.3 归档操作日志

SQLite 与文件系统不是同一原子事务，因此采用可恢复状态机而非宣称跨介质原子性：

1. 事务提交计划 applying 及 file_operations（pending）。
2. 在受控根内重新核对源路径、目标路径和指纹；归档目标 .bioflow/trash/<plan-id>/<artifact-id>/，保证不覆盖。
3. 同一文件系统内执行安全 rename，记录 moved，数据库更新对应 storage_status=archived。
4. 全部成功则计划 applied；发生错误保留已经执行的日志，标记 partial/failed，不假装整体成功。
5. doctor/recover 检查源和目标位置：源存在、目标不存在可重试；源不存在、目标存在且指纹吻合可补登记；二者都存在/不存在则人工处理。禁止盲目自动覆盖。

恢复命令先预览原位置是否已经有文件、依赖是否仍有效；目标冲突不覆盖。归档恢复只恢复文件存储状态，科学失效仍需另行处理。V0.1 只允许同设备普通文件归档，不自动跨设备 copy-delete；将永久 GC 延后至 P1。GC 仅处理归档文件，需额外确认并保留墓碑。

### 8.4 路径与权限

- 用 pathlib 和 resolve 做根目录包含性检查；拒绝绝对用户输入、..、外部 symlink、保护路径及 .bioflow 内部元数据路径的普通成果操作。
- 对写操作检查各路径组件，避免通过符号链接或路径替换逃逸；Linux 可使用 dir_fd/no-follow 等机制减小 TOCTOU 风险。高风险操作使用项目锁、重新校验；工具不是 OS 安全沙箱，外部程序仍须通过文件权限保护。
- 原始资源列表 Database 默认只读；不通过 chmod 改用户权限，不移除数据库内容。
- 不执行用户提供的 shell 表达式或加载不可信 Python/YAML 对象。所有文本读入均限量，默认不读取 FASTQ、BAM、RDS 等大型二进制内容。
- 日志默认最少必要字段，防止命令中的 token、凭据、私有内容误进入上下文。

## 9. Context Engine 与检查点

### 9.1 查询契约

get_context(project, query, module_id?, branch_id?, include_history=false, max_chars?, top_k?) 返回结构化数据：

- project_summary：项目名、相关模块状态。
- applicable_policy：当前适用的约束和来源。
- current_runs：有效运行与确认状态。
- current_artifacts：入口路径、版本、存在性和指纹状态。
- decisions：与当前有效节点关联且状态明确的记录。
- checkpoint：当前任务最近可用记录。
- warnings：失效、未验证、缺失、文档过时、截断、未知依赖等。
- sources：来源 ID/路径/版本/核验时间。
- truncated、next_cursor：预算超出时可按需继续。

### 9.2 检索算法

先按 project/module/branch 及有效性做结构化过滤，再检索相关文本。默认只包含 accepted + valid 的正式结果、当前明确指定探索上下文（标注 exploratory）以及必要的警告；invalidated/rejected/缺失产物的结论不得作为有效内容返回。历史诊断模式 include_history=true 可返回旧内容，但每条必须显示其状态、失效原因和版本，不与正式结果混合。

V0.1 使用模块名、方法名、基因 ID、运行 ID、文件名及有限文本匹配，按相关度、状态和时间排序；V0.2 可选 FTS5 BM25。中文不能假定 unicode61 完美分词；检查 trigram tokenizer 可用性，若不可用使用限量 substring/自定义安全分词。FTS 搜索参数必须安全转义；搜索命中后仍通过有效状态过滤，不能仅依赖索引副本。索引仅包含允许登记的文本和证据，重新索引可重建。失效/剪枝事务更新状态后，即使索引未刷新，也必须即时排除失效结果。

上下文使用确定性字符/条目上限（初始 10000 Unicode 字符、top_k=5，由项目配置），不将字符数冒充模型 token 数；如需要精确 token 计量再引入相应模型 tokenizer。优先保留硬性规则、有效入口和警告，长结论按条目截断并保留来源，不以模型自由摘要作为唯一事实。

### 9.3 会话状态

checkpoint 包含 session_key、任务描述、模块/分支、相关 run/artifact ID、已完成步骤、未决错误、实际执行证据及更新时间。允许保存未确认发现，但必须有状态标识。保存时不自动修改正式进度。新会话恢复前重查关联运行有效性，发现旧节点失效则提示不可继续引用。

MCP 自身不能保证客户端在每次上下文压缩前调用 checkpoint。第一版通过客户端简短项目指令和显式 MCP 工具调用恢复；后续才提供可选 Codex/Claude hooks。即使宿主不支持 Hook，CLI/MCP 核心功能仍然可用。

## 10. CLI 契约（拟定）

全局参数 --project、--json、--version、--help。读命令默认不写入正式数据；变更命令应在非交互模式下明确参数，不依赖确认提示；高风险由独立预览计划与交互/明确确认执行。

| 命令示例 | 语义 |
|---|---|
| bioflow init --dry-run | 预览初始化 |
| bioflow init | 初始化指定项目，保护已有文件 |
| bioflow module register "1.数据质控" | 登记已有一级目录 |
| bioflow module prepare <module-id> | 创建标准子目录 |
| bioflow status | 项目、分支、运行、有效成果状态 |
| bioflow config show | 合并后的规则及来源 |
| bioflow node create --module <id> --name QC | 建逻辑节点 |
| bioflow run register --node <id> --spec run.json | 登记新运行，版本自动分配 |
| bioflow run finish <run-id> --spec finish.json | 登记执行状态和证据 |
| bioflow run inspect <run-id> | 详情、输入、输出、历史 |
| bioflow graph --format tree | 展示图；共享节点标引用，不伪装成真正独立树 |
| bioflow graph --format json | 完整 nodes/edges |
| bioflow node invalidate <run-id> --reason "QC方法不正确" --dry-run | 级联失效预览，只读 |
| bioflow node invalidate <run-id> --reason "QC方法不正确" --prepare | 生成确认计划 |
| bioflow branch create --name harmony --tip <run-id> | 建探索分支 |
| bioflow branch compare harmony cca rpca | 比较分析证据 |
| bioflow branch accept harmony | 接受指定分支，不自动剪枝 |
| bioflow branch prune cca rpca --dry-run | 预览剪枝/冲突 |
| bioflow branch prune cca rpca --prepare | 生成逻辑剪枝计划 |
| bioflow plan apply <plan-id> --digest <hash> | 明确确认后应用逻辑变更 |
| bioflow artifact register --spec artifact.json | 登记成果 |
| bioflow artifact list --valid-only | 当前可用结果 |
| bioflow artifact archive --prepare --run <run-id> | 生成安全归档计划 |
| bioflow artifact restore --prepare --plan <id> | 生成归档恢复计划 |
| bioflow context --module <id> --query "MBS_7" | 有效上下文 |
| bioflow checkpoint save --spec checkpoint.json | 保存临时任务事实 |
| bioflow checkpoint show --latest | 读取最新任务状态 |
| bioflow progress preview --module <id> | 预览正式文档更新 |
| bioflow progress apply --plan <id> --digest <hash> | 明确更新正式进度 |
| bioflow params list --run <id> | 实际参数及来源 |
| bioflow validate --module <id> | 规范检查（P1 扩展） |
| bioflow doctor | 数据库、环境、路径和文件操作一致性诊断 |
| bioflow mcp | 本地 stdio 服务 |

所有命令中的占位符为 ID/值；node invalidate 虽入口称 node，参数明确是 Run ID（不能隐式解析“最新版本”）。建议在最终实现中同时提供 run invalidate 作为语义明确的标准命令，node invalidate 为兼容别名。

标准 JSON envelope 示例：

```json
{
  "ok": true,
  "project_id": "uuid",
  "revision": 14,
  "data": {},
  "warnings": [],
  "error": null
}
```

错误包含 code、message、details、可选 recovery_hint。退出码建议 0 成功、2 参数错误、3 项目/对象不存在、4 状态冲突、5 权限/安全检查失败、6 IO/数据库故障、7 校验失败；dry-run 若发现 blocked 应明确在结构化输出中区分，不能静默当作可执行。stdout 仅正常数据，stderr 日志；JSON 模式不混入 Rich 装饰。

### 10.1 运行登记样例

```json
{
  "method": "Harmony",
  "inputs": [
    {"run_id": "qc-run-uuid", "artifact_id": "qc-artifact-uuid", "role": "count_object"}
  ],
  "script": {"path": "2.细胞聚类/1.Script/01.Script-Harmony.R"},
  "parameters": {"theta": 2, "lambda": 1},
  "environment": {"R": "未记录", "harmony": "未记录"},
  "input_complete": true,
  "command": ["Rscript", "2.细胞聚类/1.Script/01.Script-Harmony.R"]
}
```

此为合成样例，不代表真实执行。register 记录拟执行配置；finish 必须记录实际结果、时间、退出码（若可获得）、文件指纹和证据。若实际配置变化，创建新版本或在运行完成前记录实际参数的审计事件；完成后不可覆写。未观察退出码不能自动断言成功。

## 11. MCP 契约

### 11.1 本地部署

使用 SDK 提供的 stdio transport；标准输出专用于 MCP 协议，日志写 stderr。MCP 会话启动固定 project root 和本地用户权限。示意客户端配置（实际字段随客户端版本核验）：

```json
{
  "mcpServers": {
    "bioflow": {
      "command": "/path/to/venv/bin/bioflow",
      "args": ["--project", "/data/Project/Safflower_scRNAseq", "mcp"]
    }
  }
}
```

不自动修改用户 Codex 配置，不假设任意客户端支持自动 Hooks 或某种批准 UI。MCP 端工具必须复用核心服务并按明确权限启用。

### 11.2 工具清单

R=read-only；W=非破坏登记；C=确认受控变更。在默认 MCP 模式下 R/W 可按用户配置开放，C 默认禁用写入、仅预览；确需开放时使用由本地 CLI 审批生成的一次性授权计划令牌，绑定作用域、revision、digest、有效期，服务端校验并消耗。不可由 Agent 自行将布尔参数当作授权。

| Tool | 输入字段（主要） | 输出 | 类型 |
|---|---|---|---|
| get_project_status | module_id? | 状态、告警 | R |
| get_project_policy | module_id? | 合并规范、来源 | R |
| get_context | query, module_id?, branch_id?, include_history?, max_chars? | 限量上下文、来源 | R |
| get_analysis_graph | module_id?, branch_id?, run_id?, depth? | 节点与边 | R |
| inspect_node | run_id | 具体运行、依赖和证据 | R |
| list_artifacts | run_id?, branch_id?, valid_only=true | 成果及状态 | R |
| register_analysis | node_id, run_spec | 新 run_id | W |
| register_artifact | run_id?, artifact_spec | artifact_id | W |
| finish_analysis | run_id, finish_spec | 运行记录 | W |
| save_checkpoint | checkpoint_spec | checkpoint_id | W |
| validate_outputs | module_id/run_id | 检查结果 | R |
| preview_invalidation | run_id, reason | 影响清单 | R |
| preview_prune | branch_ids | 剪枝清单/冲突 | R |
| invalidate_node | approved_plan_token | 逻辑失效结果 | C |
| accept_branch | approved_plan_token | 分支状态 | C |
| prune_branch | approved_plan_token | 逻辑剪枝结果 | C |
| preview_progress | module_id | 文档差异 | R |

第一版不通过 MCP 执行归档、恢复覆盖、正式进度直接写入、GC、任意命令、访问其他项目或更改保护策略。MCP 客户端可通过 get_context 等工具读取最新状态；登记工具必须防重复请求和越界路径。工具响应使用同一服务结构化模型，尽量短，长列表分页。

## 12. 正式进度、参数和规范校验

progress preview 只读指定模块、真实记录和模板，返回差异、未确认信息、目标文件原哈希和来源 revision。模板缺失、字段无法解析或当前文档格式未知时停止自动写入，允许人工审查或显式采用内置格式。apply 在明确确认后仅修改目标模块、保留其余文本、历史实质记录和中文格式；使用临时文件 + 同目录原子替换，写前检查原哈希，记录 export event。不能使用模板示例的数据和结论。处理外部并发编辑时拒绝覆盖。

参数记录保存实际版本、参考资源、阈值、统计逻辑和旧新配置；未确认标记未知。环境/参数采集 P1 使用安全参数数组调用有限允许的版本查询，不执行分析脚本；实际运行证据优先于当前环境推断。参数导出沿用用户模板，可预览，避免与状态数据库冲突。

验证接口返回 check_id、target、status(pass/fail/warning/manual/not_applicable)、evidence、message。V0.1 提供路径/命名/存在性/基本指纹校验；P1 支持 ast、R parse、Pillow DPI、PDF 字体与字号近似检查、openpyxl 样式及 SCI 表题。TIFF 栅格文字字号不可可靠检测；字体、审美、图注语义等需人工核验。资源校验只检查已登记的配置与观测信息；硬限制由 cgroups/Slurm 实现。

## 13. 测试设计与验收

### 13.1 测试矩阵

| Test ID | 对应需求 | 输入/操作 | 预期 |
|---|---|---|---|
| T01 | FR-01/02 | 既有项目初始化两次、中文路径 | 文件不变，仅工具元数据；无一级模块自动创建 |
| T02 | FR-03 | 错误配置、保护覆盖 | 明确拒绝；严格规则生效 |
| T03 | FR-04/06 | 同 Node 创建两个 Run，完成后改参数 | 不可覆写；新版本增加 |
| T04 | FR-05 | 多父节点、重复边、自环、循环 | 合法 DAG；非法边拒绝 |
| T05 | FR-08 | QC→Harmony→Cluster→Annotation/DEG | 传递失效，独立分支和原始输入不变 |
| T06 | FR-09/10 | QC→Harmony/CCA/RPCA，接受 Harmony 后剪枝 CCA/RPCA | 接受不隐式剪枝；剪枝后共享 QC 保留 |
| T07 | FR-09/10 | 保留分支依赖废弃节点、未归属下游 | 冲突提示，不能自动剪除保留依赖 |
| T08 | FR-07/17 | 两分支共用脚本、文件别名、硬链接 | 共享或不明确文件阻止归档 |
| T09 | FR-16/17 | 保护路径、..、外部 symlink、目录、未知文件 | 操作安全失败 |
| T10 | FR-17 | 预览后外部修改文件或项目 revision | apply 拒绝过期计划 |
| T11 | FR-17/22 | rename 后数据库更新前模拟崩溃 | 恢复日志可诊断、不会重复删除或覆盖 |
| T12 | FR-17 | 归档恢复原路径已有文件 | 拒绝覆盖，保留归档 |
| T13 | FR-11/12 | checkpoint 后失效旧运行、新会话恢复 | 不输出旧结论为有效；告警明确 |
| T14 | FR-12/20 | 旧索引仍命中废弃结论、中文基因名 | 实时过滤，检索预算与来源正确 |
| T15 | FR-13 | 自动 checkpoint、失效、用户 progress preview/apply | 自动操作不改正式文件；仅显式修改目标模块 |
| T16 | FR-14/15 | CLI 与 MCP 同服务输入 | 一致 ID、状态、错误语义；MCP 无物理删除 |
| T17 | FR-15/16 | MCP 伪造 confirmed=true、过期/重复令牌 | 拒绝未授权高风险操作 |
| T18 | NFR-04 | 两进程写入、数据库锁、异常中断 | 无部分 DB 写入、清晰重试/恢复提示 |
| T19 | NFR-05 | 1万节点/3万边合成图、GB级文件元数据模拟 | 实测时间、内存，默认不读取文件内容 |
| T20 | NFR-08 | DB 备份、版本迁移、破损 DB | 安全备份/诊断；失败不覆盖旧库 |

补充性质测试：随机 DAG 中级联失效集合等于图的所有后代；任意剪枝后保留闭包仍完整；任何自动归档候选不属于保留引用；默认 get_context 不包含 rejected/invalidated 科学结论。使用临时目录、合成数据和 mock 故障，不触碰真实项目。

### 13.2 发布门槛

- P0 需求及上述相关安全用例全部通过，并保留实际命令与结果；未通过项不得声称完成。
- 核心服务单元测试覆盖率目标 ≥85%，测试关键状态转换与失败路径优先，不以覆盖率代替安全验证。
- Python 包能在干净 Linux 虚拟环境安装，bioflow --help、doctor、init、graph、context 等冒烟通过。
- MCP 通过真实 stdio 握手、工具列表、只读查询、登记、权限拒绝集成测试；不能仅测试 Python 函数而宣称客户端可用。
- 完成一组独立项目的全链路演示，记录文件哈希保护证据和实际性能。
- 用户真实项目先以只读导入/复制出的合成结构验证，未经明确授权不修改其数据、配置或正式文档。

## 14. 实施阶段与开发交接

| 阶段 | 交付 | 验收 |
|---|---|---|
| 0 契约与脚手架 | pyproject、模型、测试夹具、开发规范 | 可安装、测试入口、需求映射 |
| 1 项目及存储 | config、发现、初始化、模块、SQLite migration | T01–T02、事务基础 |
| 2 分析图与版本 | node/run/artifact/依赖、状态转换 | T03–T05 |
| 3 分支与安全 | 闭包、逻辑剪枝、失效计划、归档恢复 | T06–T12、权限测试 |
| 4 上下文与文档 | 检索、检查点、正式文档预览/导出 | T13–T15 |
| 5 CLI/MCP | 完整接口封装及真实协议测试 | T16–T17 |
| 6 发布前验证 | 并发、迁移、性能、安装、README | T18–T20 与端到端 |
| P1 后续 | FTS5、图表检查、环境采集、物理 GC | 独立安全验收 |

Codex 开发工作规范：
1. 将本 PRD/TDD 纳入仓库 docs，并以 AGENTS.md 指向这些权威文档；建立 DEVELOPMENT.md、DESIGN_DECISIONS.md，明确当前阶段、已完成工作及测试证据。
2. 使用成熟库，不重复编写 DAG、MCP 协议或 SQLite 底层算法；优先最小可验证实现。
3. 每阶段先建立测试，完成实现、运行测试和检查后再推进；必要时更新设计决策记录。
4. 不将示意代码当作已经实现，不以 mock 或无断言测试掩盖缺失行为。
5. 保持版本化、项目安全和隐私边界；默认不发布远程仓库，不触碰用户真实科研数据。
6. 若发现设计冲突，记录可复现案例、影响范围和替代方案；按 PRD 保护科研数据与用户确认边界。
7. 发布前核对未完成需求、实际测试覆盖、MCP SDK 兼容性。不要将估计开发时间当作承诺。

## 15. 风险及取舍

| 风险 | 应对 |
|---|---|
| 依赖登记不全 | 明确 unknown/incomplete，拒绝危险归档，不假装自动追踪全部脚本 |
| 外部工具覆盖文件 | 指纹检查、版本化运行、冲突告警 |
| 数据库与文件操作不同步 | 持久计划、分步操作日志、恢复入口 |
| NFS/并发 SQLite | 文件系统实测、单写入策略、可靠本地状态部署 |
| 自动记忆导入错误结论 | 状态过滤、来源关联、正式确认与自动记录分离 |
| CLI/MCP 行为不一致 | 共享应用层及端到端测试 |
| 客户端不调用上下文工具 | 简短项目接入指引；可选 Hooks，不承诺强制自动恢复 |
| 图表语义无法程序检查 | manual 结果，不声称自动完成 |
| GB级数据指纹耗时 | 元数据为默认，强校验显式启用，归档前复核 |
| 产品范围膨胀 | V0.1 不开发 Web、LLM、通用流水线或任意脚本自动分析 |

## 16. 参考实现资料（开发时核查当前版本）

- NetworkX DAG API：https://networkx.org/documentation/stable/reference/algorithms/dag.html
- SQLite transaction：https://www.sqlite.org/lang_transaction.html
- SQLite FTS5：https://www.sqlite.org/fts5.html
- MCP Python SDK：https://github.com/modelcontextprotocol/python-sdk
- MCP 官方文档：https://modelcontextprotocol.io/
- Typer：https://typer.tiangolo.com/
- pytest：https://docs.pytest.org/
- Snakemake：https://snakemake.github.io/
- targets：https://docs.ropensci.org/targets/

上述为实现时需要查阅的技术入口，不表示已安装、验证或锁定具体版本。

---

设计结论：BioFlow 的权威管理对象是版本化分析运行、显式依赖、成果文件及其有效性，而非聊天记录。CLI 与 MCP 只是两个统一服务入口。第一版应以安全、可恢复的探索分支管理和有效上下文为核心，先实现再通过真实项目验证，不依赖任何额外 AI 服务。
