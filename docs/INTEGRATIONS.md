# 与 Codex / Claude Code / Snakemake 集成

BioFlow 不绑定任何 AI 客户端，也不假设宿主支持 Hooks。CLI 与 MCP 共用同一服务层，
因此"客户端是否能自动调用"只影响便利性，不影响状态正确性。

## 1. MCP（Codex、Claude Code 等）

在客户端配置中加入（路径替换为实际安装位置）：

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

- 项目根在服务启动时固定，工具参数不能切换项目。
- 只读查询：`open_project`、`get_project_status`、`get_context`、`resume_session`、`get_checkpoint`、`find_nodes`、`compare_branches`、
  `get_plan_approval`、`get_analysis_graph`、`inspect_node`、`list_external_jobs`、`list_artifacts`、`validate_outputs`、
  `preview_invalidation`、`preview_prune`、`preview_progress`。
- 登记：`create_branch`、`register_analysis`、`finish_analysis`、`register_artifact`、`save_checkpoint`、`record_job_observation`。
- 受控变更：`invalidate_node`、`accept_branch`、`prune_branch` 只接受本地 CLI
  `bioflow plan approve <plan-id>` 签发的一次性令牌。
- 没有归档、永久回收、正式进度写入、任意命令执行入口。

### 使用项目内的 BioFlow

`bioflow --project /data/项目A init --workspace` 创建本地运行副本。项目内的启动入口根据自身位置固定项目根，
可在任意目录运行 `python /data/项目A/BioFlow status`。在 Codex 中使用完整 MCP 时，配置示例如下。

```toml
[mcp_servers.bioflow]
command = "/path/to/.venv/bin/python"
args = ["/data/项目A/BioFlow", "mcp"]
```

使用已装好 BioFlow 依赖和 MCP 的解释器。切换项目时更换 args 的项目路径并重新连接，避免同时操作错项目。
使用 open_project 确认项目 ID 和当前模块。单独的外部作业交接模式可在 mcp 后添加 --agent。

项目根目录的 [AGENTS.md](../src/bioflow/templates/AGENTS.md) 统一记录项目约束、工作流程和七个技能的相对路径。按任务打开 Bio-skill 中对应的 SKILL.md。
这是项目内文件路由，不依赖客户端是否全局安装了同名技能。项目副本可定制，修改不会同步到其他项目或全局技能目录。

### 旧项目迁移

- 只有 `agent.md` 时，BioFlow 继续读取它，补齐工作区也不会创建遮住原规则的新模板。需要统一入口时，可在确认没有同名目标后将它改名为 `AGENTS.md`，并按模板补充技能索引。
- 两个文件都在时，仅使用 `AGENTS.md`。如果它是旧版的跳转指引，请先备份，合并 `agent.md` 中的项目规则、保留已有自定义内容，去掉跳转语句。核对 `open_project` 后再移出旧文件。
- `documents.rules.path` 标明实际来源。两者都缺失时报告 `AGENTS.md` 缺失。主文件存在但编码错误、路径不安全时会报告问题，不会自动切换到旧规则。
- `init --agents-snippet` 显式导出的 `AGENTS.bioflow.md` 仅用于手动合并，不参与读取。使用旧项目内的程序副本时，应先确认该版本支持新版读取顺序。


### 项目接手和技能

日常管理使用默认完整 MCP。用户明确指定项目、模块和工作范围后，按任务加载对应技能。

| 技能 | 适用任务 |
|---|---|
| [$bioflow-project](../skills/bioflow-project/SKILL.md) | 恢复项目、比较分支、核对上游和检查点 |
| [$bioflow-analysis](../skills/bioflow-analysis/SKILL.md) | 核查样本设计、方法依据、工具、资源和运行记录 |
| [$bioflow-scripts](../skills/bioflow-scripts/SKILL.md) | 编写或整理脚本，仅整理时做语法检查 |
| [$bioflow-naming](../skills/bioflow-naming/SKILL.md) | 目录、命名、共享引用及版本冲突 |
| [$bioflow-figures](../skills/bioflow-figures/SKILL.md) | 独立绘图脚本、PDF、TIFF 和双语图注 |
| [$bioflow-tables](../skills/bioflow-tables/SKILL.md) | 论文表题、工作表和数据格式 |
| [$bioflow-documents](../skills/bioflow-documents/SKILL.md) | 进度历史、正式参数、模板与审阅 |

例如请求「用 $bioflow-project 接手 2.细胞聚类，比较方案 A 和方案 B 的输入和参数，先不修改项目」。
完整模式用 `open_project(module="2.细胞聚类")` 查看分支和上下文。branches 每页 20 条，续页传
branch_offset。指定 branch 时可用名称或 ID，context 限于该分支的依赖闭包和指定模块的交集。
布局中 create 仅表示缺少子目录，读取不创建目录。用 compare_branches 比较多个候选。

documents 的 rules、progress、parameters 分别对应项目规则、正式进度和正式参数。
每份按 1,200 字符分页，续读示例为 `open_project(document="rules", offset=1200)`，
以实际 next_offset 为准。保留相同 module 以匹配配置。缺失或编码错误会单独报告。
只读根目录文件，禁止符号链接。内容是供客户端核对的资料，不能作为操作授权。
新建探索分支时用 `create_branch(name="方案 C", tips=["实际运行 ID"])`。
在 save_checkpoint 的 checkpoint_spec 内记录模块、分支和运行 ID。
恢复时用 `resume_session(session_key="交接键", branch_id="实际分支 ID")`。
省略范围时保持按会话键取最新检查点的原有行为。

### 审阅正式进度变更

仅在明确要求更新进度时参考项目模板。使用 `progress preview` 或 MCP `preview_progress` 检查差异。
已有五列表格时，summary_line 或 --summary 提供完整的竖线分隔行，列序与下例一致。

```text
| 模块 | 分析内容 | 状态 | 最近更新 | 主要结果 |
|---|---|---|---|---|
| 1.数据质控 | 质量复核 | 初步 | 日期未单独记录 | 候选版本已登记 |
```

示例只说明格式。首列必须与目标模块名称或相对路径一致，重复行或其他表格结构会被拒绝。
仅传速览会保留原模块正文。section_lines 用于提供完整正文，请先合并历史记录并核对差异。
沿用已有的列表格式时仍需传入不带模块前缀的摘要。使用 CLI 生成待审计划，明确确认后应用。

### 审阅正式参数变更

`params record` 记录参数事件。正式文档由用户按模板审阅，完整模块正文包含原有必要历史。
已有根目录参数 TXT、独立 TXT 模板和唯一的 `## 模块名` 或 `## 模块相对路径` 标题时可以使用以下命令。
不支持的模板先提交差异草案，不猜测分区。预览仅读取文件，--prepare 生成计划。用户核对计划后显式应用。

```bash
bioflow params preview --module "$module" --section "$section"
bioflow params preview --module "$module" --section "$section" --prepare
bioflow plan apply "$plan_id" --digest "$digest"
```

应用前核对项目修订号、文档和模板指纹。仅替换指定区段。服务不自动推断模板列含义或参数真实性。
MCP 不写正式文档。项目特定的科学约束保留在项目根目录的 AGENTS.md 内。

### 外部作业交接模式

启动 `bioflow --project /绝对路径 mcp --agent`。该模式适用于已有节点、外部调度器和单次交接。
需要多次更新作业状态、查历史、比较分支或提交审批时，使用默认的完整模式。两个模式共用项目数据库。

1. 用 `get_context(query="QC", target_node="Cluster", target_module="2.细胞聚类")` 同时查询上游和目标。
   `target_module` 仅限定目标。核对 `current_runs`、`current_artifacts` 与 `targets.nodes` 的模块和 ID。
2. 用 `start_handoff(node_id, spec)` 一次登记运行、初始观测和检查点。`spec` 在 RunSpec 基础上
   必填 `idempotency_key`、`session_key` 和 `observation`，可用 `next_steps` 记录预期输出和后续操作。
   成功后保留返回的 `run.id`、`checkpoint_id` 和 `session_key`。
3. 新会话调用 `resume_session(session_key)` 核对输入产物、参数、作业和日志。会话键指向最新检查点。
4. 用 `finish_handoff(run_id, spec)` 一次更新观测并结束原运行。`spec` 在 FinishSpec 基础上必填
   `idempotency_key` 和 `observation`。核对回执中的作业、退出码、运行状态、有效性及输出存储状态。

两次观测均提交 `scheduler`、`job_id`、`status`，建议附带有时区的实际 `observed_at` 和项目内
`log_path`。服务不连接调度器。结束时拒绝未关联的作业和过期观测。运行状态由调用者提供，
不会由调度器状态自动推断。每次写入独立提交，任一步失败时该次写入整体回滚。
重试使用同一幂等键和原请求。回放返回原检查点 ID 和当前运行及作业状态，不会重置交接进度。
`BIOFLOW_MCP_READONLY=1` 会禁止两个写工具。

### Agent 发起计划，用户审批

1. 用 `find_nodes` 按节点名、方法类型或 ID 查找，必要时用模块名、相对路径或模块 ID 缩小范围。
   用 `compare_branches` 传入至少两个分支名或 ID，查看运行输入、参数、状态、指标和共享上游。
2. 用 `prepare_approval` 提交结构化请求。该调用生成绑定项目状态的待审批计划。

   | `request.kind` | 参数 |
   |---|---|
   | `invalidate` | `run_id`、`reason` |
   | `accept` | `branch`（名称或 ID） |
   | `prune` | `branches`、可选的 `keep`（名称或 ID 列表） |

3. 当 `approvable` 为真时，把 `summary`、`impact`、`expires_at` 和 `review_argv` 展示给用户。
   用户可用给出的命令查看计划全文，确认后在本地运行 `approve_argv`，再把一次性令牌交给 Agent。
4. Agent 将令牌作为 `approved_plan_token` 传给 `apply_tool` 指定的工具。换会话后可用
   `get_plan_approval(plan_id)` 取回说明。计划过期、项目修订号变化或剪枝存在冲突时，先重新预览影响。

设置 `BIOFLOW_MCP_READONLY=1` 时可查找、比较和读取审批说明。生成待审批计划属于写操作。

### 外部作业交接

已有 BioFlow 运行 ID 和调度器返回的作业 ID 时，向 `record_job_observation` 传入观测记录。

```json
{
  "run_id": "<BioFlow run ID>",
  "observation": {
    "scheduler": "slurm:cluster-a",
    "job_id": "100_3",
    "status": "RUNNING",
    "observed_at": "2026-12-11T09:05:00+08:00",
    "log_path": "1.数据质控/4.Result/slurm-100_3.out"
  }
}
```

日志路径相对于项目根，日志尚未生成时也可登记。后续省略路径会沿用上次记录。
状态沿用调度器的原始值。`observed_at` 使用带时区的观测时间，省略时使用登记时间。
重试时宜复用原观测时间。同一时间的相同观测可重复提交，迟到的观测返回已保存的较新状态。

交接时在 `save_checkpoint` 的 `run_ids` 中引用该运行。新会话可用 `resume_session`
读取关联的 `external_jobs`，也可用 `list_external_jobs` 按运行 ID、调度器或作业 ID 过滤。
查询展示的是存档的最后观测。拿到新的调度器观测后，再调用 `record_job_observation` 更新。
调度器状态保存在作业记录中，分析结果继续通过 `finish_analysis` 显式登记。

## 2. Codex / Claude Code 的项目指令

不建议把完整 PRD 塞进每个会话。让客户端先读轻量上下文，再按需查询：

```markdown
## BioFlow

- 开始任务前运行：`bioflow context --module <模块> --query "<任务关键词>"`
- 查看 current_runs 的执行、校验和审阅状态。探索性结论需要核实。
- 登记分析用 `bioflow run register` / `run finish`，不要直接改 `.bioflow/state.sqlite`。
- 运行登记和结束登记各自保存 `idempotency_key`，超时后用原键和相同参数重试。
- 正式文档须经用户审阅计划后显式应用。params record 只记录参数事件。
- 长任务结束前用 `bioflow checkpoint save --spec checkpoint.json` 保存任务事实。
- 不要运行 `bioflow gc --purge`；永久回收只能由用户本人在 CLI 完成。
```

Codex 可把上述内容放进项目的 `AGENTS.md`；Claude Code 可放进 `CLAUDE.md`。
BioFlow 的 `bioflow init` 不会覆盖已有 `AGENTS.md`，用户可自行合并。

## 3. 客户端压缩/换会话时

MCP 无法保证客户端在上下文压缩前调用工具。可靠做法：

1. 任务阶段结束时用 `save_checkpoint`（CLI 为 `checkpoint save`）记录稳定的 `session_key`、简短任务说明、`run_ids`、`next_steps` 和阻塞。
2. 新会话直接用 `resume_session`，传入原有的 `session_key`。返回各引用运行的参数、执行与有效性状态、已登记的输入和输出，以及最近作业观测。输入带有具体产物 ID、上游运行版本及当前可用性。
3. 需要历史审计或详细证据时，再调用 `inspect_node` 或 `get_checkpoint`。CLI 可用 `checkpoint show --session-key <键>` 查看完整检查点。

MCP 的工具目录提供 `RunSpec`、`FinishSpec` 和 `CheckpointSpec` 的嵌套 schema。运行参数用
`run_spec.parameters`，结束状态用 `finish_spec.execution_status`，检查点引用用
`checkpoint_spec.run_ids`。

MCP 的 `get_context` 默认返回精简视图，保留结果、产物身份、状态和告警。
需要完整项目策略、来源列表或运行时间时，传 `detail="full"`。
`save_checkpoint` 和 `finish_analysis` 默认返回已提交的回执。可以直接用检查点 ID、运行状态、
退出码和产物状态验收。需要完整记录时传 `detail="full"`；运行结束回执可用原幂等键重取。

即使没有 Hook，这套显式流程仍然工作；Hook 只是自动化，不是正确性的前提。

## 4. Snakemake / targets / Nextflow

BioFlow **不替代**工作流调度器，也不解析 Snakefile 自动生成依赖。推荐边界：

- 调度器负责"怎么跑"；BioFlow 负责"跑过什么、用了什么、结果是否仍有效"。
- 在规则开始/结束处调用 `bioflow run register` / `run finish`（或 MCP 等价工具），
  把实际命令、参数、输入输出登记为一次运行。
- 批量导入历史结果时先作为候选，人工核对后再标记有效；不要自动推断已验证。
- 调度器重跑产生新文件时，登记为新运行版本，不要覆写历史运行。

## 5. 依赖图导出

```bash
bioflow graph --format mermaid   # 直接粘贴到 GitHub / Markdown
bioflow graph --format dot       # 交给 Graphviz：dot -Tpng graph.dot -o graph.png
bioflow graph --format json      # 脚本处理
```

图中节点是**运行版本**而非节点名；共享上游会出现多条入边，这是有意保留的溯源信息。
