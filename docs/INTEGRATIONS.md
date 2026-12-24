# 与 Codex / Claude Code / Snakemake 集成

BioFlow 不绑定任何 AI 客户端，也不假设宿主支持 Hooks。CLI 与 MCP 共用同一服务层，
因此"客户端是否能自动调用"只影响便利性，不影响状态正确性。

4.2.0 安装、迁移前备份和程序回退见[升级手册](UPGRADE.md)。MCP 启动和读取使用只读连接。旧库需要迁移时先退出客户端，按手册在本机操作。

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

### 选择工具目录

| 启动参数 | 工具范围 | 适用任务 |
| --- | --- | --- |
| `mcp` | 完整目录，34 个工具 | 项目管理、登记、保存检查点、审批 |
| `mcp --context-only` | 只读，5 个工具 | 交接、检索、读取项目规则和运行详情 |
| `mcp --agent` | 外部作业交接，4 个工具 | 已有节点的作业登记和续接 |

将选项作为独立参数追加到客户端的 `args`。两个选项互斥。只读模式使用只读数据库连接，仅注册
`open_project`、`get_context`、`get_handoff`、`resume_session` 和 `inspect_node`，没有写工具入口。
需要保存或更新检查点时使用完整模式。更换模式后重启对应 MCP 进程，以便客户端重新加载目录。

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

### 离线升级工作区程序

从包含目标版本的外部 BioFlow 安装运行以下命令。项目内的入口只知道自身版本。
先停止该项目的旧 MCP 服务，避免进程在切换后继续使用旧代码。以下示例使用已安装的 CLI。

```bash
project="/data/项目A"
bioflow --project "$project" workspace upgrade --dry-run
bioflow --project "$project" --json workspace upgrade --prepare
```

- 预览以只读方式打开状态库。核对版本、文件差异及前后摘要。同版本号的构建也可能不同。
  `up_to_date=true` 时无需操作，`--prepare` 不会生成计划。准备计划会增加项目修订号，其他旧计划随之失效。
- 核对准备结果的 `data.id` 和 `data.digest`，用同一安装执行下列命令。替换示例中的占位符。

```bash
bioflow --project "$project" plan show "<计划ID>"
bioflow --project "$project" plan apply "<计划ID>" --digest "<摘要>"
python "$project/BioFlow" status
```

升级只替换 `BioFlow/`，保留项目根规则、可编辑的 `Bio-skill/`、配置和数据。需要时重新连接 MCP。
新工作区包含 `BioFlow/MANIFEST.json`。旧工作区在缺少清单时需匹配已知构建的程序摘要。
程序文件被定制、缺失、有额外文件或目标版本更低时停止，请先查明差异。
清单供本机比对文件变化，程序来源仍需由用户确认。升级不安装解释器或依赖。

要求 Linux 文件系统支持同一挂载点的目录原子交换。应用成功时原程序保留在
`.bioflow/upgrades/<计划ID>/BioFlow/`，此目录只备份程序，不包含数据库或用户数据。
如果切换后进程中断且计划仍有效，可原样重试 `plan apply`。只有当前程序和备份同时匹配才补登记。
若复核失败、计划过期或修订号变化，请先保留两份目录并核对状态。暂存目录在成功应用前可能包含新版程序。

从外部 1.0.0 安装执行回滚。先停止工作区中的旧进程，确认目标程序支持当前数据库版本。

```bash
bioflow --project "$project" workspace rollback "<原升级计划ID>" --dry-run
bioflow --project "$project" --json workspace rollback "<原升级计划ID>" --prepare
bioflow --project "$project" plan apply "<新回滚计划ID>" --digest "<新摘要>"
```

只接受已应用的升级计划。当前程序和升级备份必须分别匹配该计划的两个摘要。交换后，原备份位置保存被撤下的程序。
回滚不会恢复数据库、科研文件或用户配置。计划仅允许本地 CLI 应用。

### 旧项目迁移

- 只有 `agent.md` 时，BioFlow 继续读取它，补齐工作区也不会创建遮住原规则的新模板。需要统一入口时，可在确认没有同名目标后将它改名为 `AGENTS.md`，并按模板补充技能索引。
- 两个文件都在时，仅使用 `AGENTS.md`。如果它是旧版的跳转指引，请先备份，合并 `agent.md` 中的项目规则、保留已有自定义内容，去掉跳转语句。核对 `open_project` 后再移出旧文件。
- `documents.rules.path` 标明实际来源。两者都缺失时报告 `AGENTS.md` 缺失。主文件存在但编码错误、路径不安全时会报告问题，不会自动切换到旧规则。
- `init --agents-snippet` 显式导出的 `AGENTS.bioflow.md` 仅用于手动合并，不参与读取。使用旧项目内的程序副本时，应先确认该版本支持新版读取顺序。


### 扫描和辅助登记

先在原项目根目录执行 `bioflow --json scan`。指定其他目录时用 `--project` 加绝对路径。
未初始化的目录可直接预览。只有生成登记计划时才需要已初始化的项目。

- `modules` 按一级目录统计文件数。脚本按扩展名识别，图、表、结果按模块的目录配置统计。
  隐藏项、符号链接、多硬链接文件、受保护目录、配置的数据目录、内置程序、常见依赖目录和嵌套项目均跳过。
- `scripts` 列出脚本路径、登记状态和行号。只解析不超过 512 KiB 的 UTF-8 文本脚本。
  Python 使用 AST，支持字面量、简单赋值、Path、os.path.join、open、常见表格读写和图形保存。
  R 支持 file.path、paste0、read.csv、write.table、readRDS、saveRDS、ggsave 等调用。
  Shell 支持简单变量、cat、source、重定向以及 --input 和 --output 参数。
- `references` 只记录唯一命中扫描清单的现存文件。依次考虑项目根目录、模块目录、脚本目录，
  同时命中不同文件时放入 `unresolved`。动态表达式、绝对路径、含上级跳转的路径、缺失或被排除的目标只给出行号和原因。
  静态识别无法还原运行时工作目录、条件分支、调用环境和实际执行顺序，可能误报或漏报。
- `dependencies` 表示同一文件的写入和读取线索。多写入者、自引用和环内边进入 `conflicts`。
  `-m` 限定扫描范围，跨模块核对时应同时选择所有相关模块。根目录脚本只提供线索。
- `actions` 是实际拟写入的清单。默认只新增模块。使用 `--with-runs` 时，每个选中的可解析模块脚本对应一个
  待核实的历史运行，节点名为脚本在模块内的相对路径。可重复使用 `--script` 限定运行，模块仍按 `-m` 登记。
  已有脚本运行、同名节点和已有文件登记均不覆盖。仅在两个新运行之间建立无冲突的依赖，不推测已有版本的对应关系。
  同一对脚本传递多个文件时，保留各文件引用，图上只建立一条边。
- `--prepare` 要求显式选择模块。应用时校验修订号、计划摘要和重新扫描结果。脚本校验 SHA-256，
  其他拟登记文件只校验元数据。变动后重新生成计划。应用只修改 BioFlow 管理状态，文件均登记为受保护的外部引用。
  未验证运行的执行状态和有效性为 unknown，审阅为 exploratory，输入清单标为不完整。
- 已有项目登记扫描每次最多检查 100,000 个目录项、1,000 个脚本、16 MiB 可读脚本源文件和 20,000 条读写线索。
  超限时缩小模块范围，不使用截断结果生成计划。

完整 MCP 提供只读 `scan_project`，固定在已初始化的项目根目录。默认返回模块列表和各分区总数。
可按需读取 `modules`、`scripts`、`references`、`dependencies`、`conflicts`，每页 1–100 条。
保持范围和分区不变，将 `next_offset` 作为下一次的 `offset`。每页重新扫描，目录变化时请从头核对。
登记计划仅可在本地 CLI 生成和应用，不签发 MCP 令牌。

```python
scan_project(modules=["A", "B"], section="dependencies", limit=20)
scan_project(modules=["A", "B"], section="references", limit=20, offset=0)
```

### 离线审核与增量检查

`scan --format html` 生成离线审核页，支持重复使用 `-m` 限定扫描范围。请将 HTML 和下载的清单保存在分析目录以外，
避免下一次扫描把它们计入文件清单。页面包含项目名、相对路径、脚本行号和依赖线索，请按项目信息保管。
未初始化的目录可查看候选，初始化后需要重新导出才能下载选择。

1. 在「模块与脚本」核对范围。默认选中所有可登记的脚本。「仅选模块」清空脚本选择并选中所有模块。
   选择脚本同时选择其所属模块。取消脚本选择会保留对应模块。
2. 在「依赖」核对两端脚本、经由文件和行号。取消一条推断关系也会移除对应的下游输入引用。
   取消一个文件会停用经由它的所有推断关系。脚本本身随运行登记。
3. 如果静态分析漏掉一条关系，用「补充依赖」指定两个选中的新脚本。要改方向，先取消原关系，再补充正确方向。
   人工补充只建立运行关系，不捏造文件证据。无法覆盖已登记的运行或改写已有版本间的依赖。
   「待核对」列出动态路径、冲突与跳过原因，人工补充不会抹去原始线索。
4. 点击「导出审核清单」，然后在本地用 `bioflow scan --review review.json` 复核。
   用相同命令加 `--prepare` 生成计划，最终执行 `bioflow plan apply <plan-id> --digest <digest>`。
   清单已包含范围，不能混用 `--module`、`--script` 或 `--with-runs`。
   CLI 在导入和应用时重新计算候选，拒绝跨项目、过期、越界、重复项和循环依赖。
   清单只代表选择意图。请核对计划的 `actions`，尤其是人工补充的依赖。生成计划后不再读取下载文件。

`bioflow scan --changes` 会重新枚举目录，按每个路径最近一次登记的元数据比较。
不运行静态分析，也不更新数据库。完整 MCP 可用 `scan_project(section="changes", limit=20)` 分页读取。
该分区返回变化总数和当前页，无需加载脚本分析结果。

| 状态 | 解释 |
|---|---|
| added | 当前范围内未登记的文件，可能早已存在 |
| modified | 身份、大小、修改时间或已保存的小脚本摘要变化 |
| moved | 缺失路径与新路径的设备号、inode、大小、修改时间唯一匹配，需人工核实 |
| missing | 登记路径当前不可见，已排除目录和链接不报缺失 |
| restored | 登记状态为缺失的文件重新出现在原路径 |

只识别扫描范围内的疑似移动，跨设备复制、改名并同时修改内容可能表现为缺失和未登记。
普通数据不读内容，不保证检测出保留全部元数据的改写。新版辅助登记的脚本额外保留 SHA-256，
旧记录没有该摘要时只比较元数据。归档和已回收的记录不作为在用文件核对。
提示不会迁移路径、恢复文件、确认结果或更新登记指纹。

### 上下文分页

首次接手项目时，可用 `open_project(detail="index")` 获取项目规则首页、资源限制、分支和候选运行。
进度和参数文档状态 `deferred` 表示正文留待按需读取，用 `open_project(document="progress")`
或 `open_project(document="parameters")` 获取。文件完整性告警仍按现有规则核对。
如果已经明确需要正式文档正文和运行参数，直接用默认的 `open_project()`。

完整 MCP 的 `get_context` 默认用 `compact`。CLI 的 `bioflow context --detail` 默认用 `full`。
两端支持 `index` 候选视图，返回运行 ID、节点、模块、版本、状态和输入是否完整。检查点仅返回 ID。
可以通过参数和登记文件名检索，但回包不带参数、文件清单和检查点正文。
此时 `artifacts_checked=false`，没有检查产物文件的实际存在性和可用性。当前运行与历史运行仍分开返回。

需要核对文件时用 `summary`，保留当前运行的执行、
校验、有效性和审阅状态、成果路径与可用性，省去当前运行的参数。查具体证据用 `inspect_node(run_id=...)`。
需要适用策略和完整来源时用 `full`。四工具交接模式的调用参数保持不变。

```python
get_context(query="QC", detail="index", top_k=3, max_chars=1500)
get_context(query="QC", detail="summary", top_k=3)
get_context(query="QC", detail="summary", top_k=3, cursor="<上一页 data.next_cursor>")
```

- `top_k` 分别限制当前和历史运行的条数。没有 `next_cursor` 表示已读完运行列表。
  续读保持原查询、范围、视图和条数，项目修订号变化后从第一页重新读取。
- `max_chars` 限制上下文数据对象的紧凑 JSON 字符数，外层协议和客户端显示开销另计。
  `truncated=true` 表示部分字段或条目因字符预算省略。游标只续读后续运行。
  需要本页省略的参数和成果时提高预算重读本页，或按运行 ID 查详情。预算过小无法保留身份和告警时返回参数错误。

### 精简响应和任务记忆

默认模式用单行紧凑 JSON 返回工具正文，并保留 `structuredContent`。只消费文本的客户端可用
`bioflow --project /absolute/project mcp --lean`，也可以同时指定 `--context-only` 或 `--agent`。

- `--lean` 仅传一份 JSON 文本，不发布输出 schema。保留输入校验、项目标识、修订、错误、审批和状态字段。
  外层 `warnings` 为空或和 `data.warnings` 相同时省略。读取告警时优先用 `data.warnings`，再看外层。
  `get_checkpoint` 的任务正文重复时只保留 `data.checkpoint.task`。上下文页和增量标识不变。
- 完整和只读上下文模式支持 `resume_session(detail="memory")`。原有默认 `full` 及四工具作业模式保持原有交接内容。
  需要完整参数、输入输出或作业观测时用 `full`。需要项目健康和文件影响时用 `get_handoff`。

```python
args = {"session_key": "review-42", "detail": "memory"}
resume_session(**args, since="start")
resume_session(**args, since="<上次返回的 data.token>")
```

CLI 可用 `bioflow --json checkpoint memory --session-key review-42 --since start`。
不传 `since` 时直接返回压缩结果。传 `start` 后可按同一会话、模块、分支和预算用返回标识刷新。
沿用下文 snapshot、delta、unchanged 的合并规则。跨进程时，保留原页的客户端可用以下方法恢复比较。

```python
args = {"session_key": "review-42", "detail": "memory"}
base = resume_session(**args, since="start")
save_checkpoint(
    checkpoint_spec={"session_key": "review-42", "task": "核对登记", "next_steps": ["核对版本"]},
    memory_token=base["data"]["token"],
)
# 下次连接到相同项目，且客户端仍有 base 的完整页面
resume_session(**args, since=base["data"]["token"])
```

示例假定已有标题为“核对登记”的检查点。保存时按实际任务填写本次检查点的全部信息，引用和待办不会自动补齐。
仅在仍持有完整基准页时传原标识。已丢失页面或压缩后只剩文字摘要时，传 `since="lost"` 或 `start` 获取完整快照。
结构化任务使用任务 ID、步骤和重开代次绑定基准，单传 `checkpoint` 返回完整快照。旧文本任务仍支持该简写。
任务记忆令牌已更新，升级后请用 `start` 重新取页。常规视图与 Hook 压缩视图分别取页。
记忆差量的 `base_token` 必须与本地快照匹配。Python 客户端可调用
`bioflow.services.context_delta.merge_memory(snapshot, reply)` 合并两次响应的 `data` 并验证结果摘要。
若验证失败，丢弃差量并重新取页。摘要只检查一致性，不用于授权。

`memory_token` 和 `context_token` 可以同时保存，二者不能互换。保存需要同一进程中有效的比较摘要，
且会话、模块、分支和任务标题要匹配。恢复使用原预算与范围。摘要仅含比较标记，不包含可恢复的原页正文。
若原页已丢失，使用 `since="start"`。不保存摘要时，进程重启后未变化的页面仍可返回 unchanged，变化时通常返回新快照。

也可将下列 CLI 快照保存在项目外部。文件含任务内容，应按项目资料保管。仅接受完整 JSON 快照，不能与 `--since` 同用。

```bash
bioflow --json checkpoint memory --session-key review-42 --since start > ../memory.json
bioflow --json checkpoint memory --session-key review-42 --since-file ../memory.json
```

任务记忆从最新匹配的检查点沿前序记录最多读取 8 条。会话键、模块、分支或任务标题变化时停止。
只取最新检查点的待办和错误。较早的已完成步骤去重后单列为 `prior_completed`，
已在当前待办、错误或已完成列表中的内容不再重复。历史达到读取上限且仍有前序时显示 `history_limited`。
这些信息始终为未确认记录，不修改检查点原文或项目进度。

默认取项目预算与 2,000 个紧凑 JSON 字符的较小值。按类别为错误、运行、下一步和成果预留空间。
先核对最新检查点中全部不同运行和成果的状态及文件元数据，再按不可用、需复核、正常的顺序各展示最多 12 条。
有风险时，`risk.count` 记录风险引用总数，并分别保留首个风险运行与成果的 ID。请暂停相关步骤并核对来源。
存在风险或超过展示窗口时，`unchecked` 表示缺少登记记录而无法检查的引用数，`lookup` 给出补查方式。
将占位符替换为返回的完整 ID。决策理由被裁剪时可用 `bioflow decision show --task-id TASK_ID` 核对原文。
不展开运行的完整输入输出。每个文本项最多 160 个字符，每类最多展示 20 项。
有裁剪时 `truncated=true`，`omitted` 按类别说明未展示的项数。完整记录请查 `get_checkpoint`。

1.0.0 保存检查点时，按同一会话、任务、模块和分支生成有界的历史摘要。
窗口之前的完成项最多保留 24 条，每条最多 160 字符，超长项只在完整检查点中保留。
`archive.checkpoints` 记录摘要覆盖的检查点数，`archive.repeated_steps` 统计与当时保留的历史重复的次数。
`archive.limited` 表示摘要有舍弃。`archived_completed` 再按当前预算筛选。升级前没有摘要的旧记录仍可通过原检查点读取。

`bioflow --json checkpoint memory --session-key today --compare-session yesterday` 对应
`resume_session(session_key="today", detail="memory", compare_session="yesterday")`。
只对照另一会话的最新完成项和滚动摘要，按去首尾空白后的完整文本匹配。
`overlap` 为省略的相同完成项数。当前错误、待办和引用仍保留，不返回对方独有内容。
默认不比较其他会话。比较范围变化需重新获取增量快照。

### 客户端用量 Hook

将客户端的请求完成回调接到本地 CLI 的标准输入。单次回调写入一个 JSON 对象后关闭输入；
也可以把一份持续输出的 JSONL 管道接到 `--stream`，进程在 EOF 时打印汇总。

```bash
printf '%s\n' '{"id":"r1","model":"demo","usage":{"input_tokens":8200,"output_tokens":100}}' |
  bioflow --json hook --session-key review-42
bioflow --json hook --session-key review-42 --stream < client-usage.jsonl
bioflow --json tokens --session-key review-42
bioflow --json context --detail auto --session-key review-42
```

支持 Responses 完成事件、Chat Completions、Messages 完整回执和单会话
`event_msg/token_count` 累计事件。Messages 的输入合计包含缓存读取与创建。
逐请求模式要求非空 ID。累计模式每个客户端会话单独使用一个键，不混合逐请求记录。
同一个累计快照重放不会重复写入。流模式忽略无关事件，不处理作业。
每条上限 4 MiB，解析或计数错误时停止，先前提交仍保留，可重放。
禁止将不可信程序的输出接入写接口。不会查找宿主聊天记录、自动安装回调或推断费用。

Hook 只登记会话和请求的摘要标识、模型、用量，Codex 通知还会保存线程标识摘要。写入事件不增加科研修订号。
指定模块或分支时仅统计有相应范围的检查点回执。手动保存检查点时，证据会按原文保留，避免提交聊天正文。
`context --detail auto` 需明确会话键，`checkpoint memory` 默认开启动态预算。使用最近 4 条逐请求
总量的均值，累计模式用最近至多 4 次增量，单点时用该点。没有 Hook 时参考当前检查点的回执。
均值达到 8,000 或 16,000 Token 时，把默认字符上限调到 75% 或 50%，最低 1,000 字符且不超过原上限。
无回执沿用默认值。显式 `max_chars`、增量请求和续页不调节。该策略调节响应长度，不保证模型 Token 上限。

### Codex 自动 Hooks

已在 Linux 上使用 Codex 0.177.4 验证。会话启动前需要有已初始化的项目。用安装后的 CLI
为同一任务生成配置片段，任务键与保存检查点时使用的键一致。

```bash
bioflow --project /absolute/path/to/project codex-hook --session-key review-42 --print-config
```

该命令只向标准输出打印 `hooks.json` 对象。核对输出中的程序和项目绝对路径，再将两个事件组
合并到专用 Codex 配置目录的 `hooks.json`，在宿主中核对并信任对应命令。保留已有事件组。
更换程序路径、任务键或项目后要重新生成并核对信任。避免同时配置多个任务键向同一个项目注入记忆。
不需要写入科研目录。停用时移除本次添加的两组命令即可。

- `SessionStart` 在 `startup`、`compact`、`resume` 时通过只读连接恢复最新检查点。没有检查点就返回空对象。
  输出为受预算约束的未确认任务记忆。仅在压缩后下一轮开始时重新注入。此宿主的 `PostCompact` 不接受该上下文字段。
  使用前应确保任务说明、待办、阻塞和已完成事项可以传给该客户端选用的模型。不要把密钥写到检查点。
- `PostModelRequest` 在完成并收到用量时按 `request_id` 去重。采样、压缩各自计数。
  针对同一任务，跨线程可以共用一个逐请求键。不要再对这个键接入累计通知。
  如需完全只读的客户端，只启用 `SessionStart`，不配置用量写入。
- 仅在事件的 `cwd` 字符串与生成配置中的项目绝对路径相同的情况下处理。
  从项目根启动客户端，子目录或其他项目均跳过。不会打开 `transcript_path`，不会保存聊天内容，
  也不会从对话自动推断或创建检查点。按阶段使用 `checkpoint save` 或 MCP 的 `save_checkpoint`。

#### Hook 记忆的字段与预算

1.0.3 开始，`SessionStart` 附加的任务记忆省略空列表，优先保留当前阻塞和待办。
同一页至少含两条运行、没有缺失记录、所有可见状态（包括版本、可用性和审核状态）逐项相同时，
`run_ids` 列出引用，`shared_run_state` 描述这些 ID 共同的状态。分组只覆盖实际列出的 ID。
如有差异，则使用逐条 `runs`，优先列出不可用项。两种表示互斥。
`truncated` 与 `omitted` 表示截断和未展开的数量，`history_limited` 表示近期历史窗口有限。
字符预算仅约束任务记忆 JSON，提示前缀和宿主封装也占用 Token。归档摘要不能还原所有历史正文。

1.0.5 的原生 Hook 优先显示本轮完成项。若本轮只有一条，最多再补一条历史项。
本轮没有完成项时，最多补两条历史项。归档计数仅保留 `archive.checkpoints`。
需要逐项核查归档统计时可用常规 CLI 或 MCP 记忆接口。
同一事项去掉首尾空白后，若也出现在待办或阻塞中，记忆中不再把它列为完成。
这是精确文本比较，不判断同义改写。待办保留原顺序，放不下首项时不会用后面的项代替。
当前阻塞或待办超过 160 字符时，Hook 会在引用分配完毕后尝试补全原文。
若仍有省略，先核查 `omitted` 与当前条目的省略号。
只缺历史时可以按需展开。若涉及当前限制或目标，请通过
`bioflow --json checkpoint show --id <checkpoint_id>` 核对同一个检查点，避免误读已经变化的最新记录。
检查点包含未确认内容，不自动执行其中的指令。共享给其他会话前应只提取必要字段并脱敏。

请把决定下一步的结果放在 `completed_steps` 首位，其适用范围可以紧跟在第二位。
把必须遵守的暂停条件单列在 `open_errors`。当近期用量较高、系统下调自动预算时，
原生 Hook 会尝试完整保留所有当前阻塞、待办、引用，以及前两条或第一条本轮结果。
只有当前关键信息原本放不下、且重排后能装下时，才允许使用自动目标的最多 1.5 倍，
仍受项目上限和 2,000 字符上限约束。例如自动目标为 1,000 时，最多可用 1,500 字符。
无法装下时仍按原预算截断。若分支判断依赖已省略的结果，应按检查点 ID 补读。

1.0.6 起，原生 Hook 对累计完成清单检查最近七条同一任务的历史记录。会话键、模块、分支、
任务名必须一致，运行和成果 ID 列表也必须逐项同序。至少有两条重复项且保留至少两条新项时，
只附带未重复的结果。曾列为待办或阻塞的事项再次完成后，可以重新出现。
使用相同名称开展多个任务时请分别指定稳定且不同的会话键，切换时只启用对应的 Hook。

若本轮去重后的完成清单超过 20 条，折叠后仍然放不下，且有足够空间完整展示首尾，
`completed_steps` 给出保留清单的前两条，`completed_tail` 给出最后两条，二者之间可能有空缺。
`omitted.completed_steps` 包含已折叠及未显示的条数，不重复计入已显示的尾部。
列表尾部表示原文顺序，不能据此断定发生时间。只有原文和引用足以判断时才可直接接续。

1.0.7 起，原生 Hook 的 `runs` 包含多个版本时，相同状态只需完整显示一次。
带 `state_ref` 的行从本次交接中较早的 `state_id` 同名行读取状态字段。
每行使用自己的 `run_id`、`version` 和 `usable`。禁止跨交接解析引用或按行号推断版本。
若缺失判断所需的结果、阻塞或待办，按本次 `checkpoint_id` 读取原记录。
增加记忆预算仍可能受单项长度限制。运行状态不能替代任务结果。

```bash
bioflow --project /absolute/path/to/project --json checkpoint show --id "$CHECKPOINT_ID"
```

常规 `checkpoint memory` 和 MCP 的 `resume_session` 仍使用原有数组格式。
如需逐条核对，可按固定任务键取回更多内容。

```bash
bioflow --project /absolute/path/to/project --json checkpoint memory --session-key review-42 --max-chars 4000
```

#### 自动触发与压缩验收

```bash
python scripts/codex_hooks_acceptance.py --codex /path/to/codex --bioflow /path/to/bioflow
```

该脚本在隔离 HOME 和 CODEX_HOME 下生成两个 Hook。只对照生成的绝对路径、事件、命令和哈希设置信任。
测试在 127.0.0.1 随机端口提供固定的 Responses 流，不读取 API 密钥，不调用云端模型。
它使用真实 app-server 触发压缩，然后重启宿主恢复旧线程并开启新线程。每个阶段先保存不同的
合成检查点，再核对实际请求携带的标识和 BioFlow 汇总的计数。可用 `--parent` 选择有权限的临时目录。
此次验收只检验交付与恢复，不评估模型摘要质量。

### Codex 累计通知与 MCP 验收

`hook --stream` 和 `tokens --file` 也能接收 app-server 的 `thread/tokenUsage/updated` 通知。
从 `params.tokenUsage.total` 取累计值，同一会话键绑定一种来源和一个线程。
仅传入可信本地进程提取的用量事件即可。每次新线程换键，避免混用累计统计。
宿主须将输出接到标准输入，BioFlow 不在后台搜索会话文件或安装全局 Hook。

下面的 Linux 离线检查在临时合成项目内执行，使用独立的 HOME 和 CODEX_HOME。
需要已安装支持 `mcpServer/tool/call` 的 Codex app-server 及带 MCP 依赖的 BioFlow。
它投递两次合成通知，通过完整服务保存任务，再从另一个进程的精简只读服务核对检查点、待办、累计用量和增量标识。
不会提交模型请求，也不测试宿主主动触发压缩。

```bash
python scripts/codex_acceptance.py --codex /path/to/codex --bioflow /path/to/bioflow
```

### 模型用量统计

`bioflow --json tokens --file usage.jsonl` 可单独运行，无需打开项目。只读取显式指定的本地普通文件，
不查找聊天记录，不上传内容。推荐导出仅包含请求标识、模型和用量的回执。例如以下两行是合成示例。

```jsonl
{"id":"req-1","model":"example","usage":{"input_tokens":100,"input_tokens_details":{"cached_tokens":64},"output_tokens":12,"output_tokens_details":{"reasoning_tokens":8},"total_tokens":112}}
{"id":"req-2","model":"example","usage":{"prompt_tokens":15,"completion_tokens":10,"total_tokens":25}}
```

- 支持单条 JSON 或 JSON 数组，最多 16 MiB。JSONL 逐行处理，每行最多 16 MiB，文件最多 256 MiB。
  支持上述两种字段名、直接用量对象和 `response.completed` 的 `response.usage`。
  相同 ID、模型和用量只统计一次，冲突时报错。文件中无 ID 的回执按行或数组元素分别计数。
- 示例合计输入 115、输出 22、总计 137。缓存输入和推理输出已分别计入输入与输出。
  仅部分回执提供明细时，报告已知小计和 `cached_reports`、`reasoning_reports` 覆盖数。
  仅当全部回执均有缓存数据时给出未缓存输入。可用 `by_model` 查看各模型用量。
- 单会话累计记录支持 `event_msg` 中的 `payload.type="token_count"` 及
  `payload.info.total_token_usage`。只取最后一个累计值。计数回退或与逐请求回执混合时拒绝汇总。
  此类记录的 `requests` 为 null，`samples` 表示累计采样次数。
- 也可以在保存检查点时把一条含 `id` 的逐请求回执放入 `checkpoint_spec.evidence.token_usage`。
  执行 `bioflow --json tokens --session-key review-42` 或
  `resume_session(session_key="review-42", detail="usage")` 汇总该会话已登记的回执。
  MCP 只使用项目内的回执，不能读取任意用量文件。没有回执时返回提示。
- 模型用量来自客户端提供的记录。MCP 工具无法单独观测模型的其他输入、推理和最终计费。
  本命令不从字符数推算 Token，不自动保存外部文件，也不计算费用。

### 自动选择上下文

```python
get_context(detail="auto", session_key="review-42", since="start")
```

CLI 对应 `bioflow --json context --detail auto --session-key review-42 --since start`。
`auto` 先看查询词，再看对应检查点的任务和前五条下一步。中英文关键词按下表顺序匹配。
实际选用的视图记录在 `selected_detail`。没有关键词时，有检查点选 `task`，否则选 `index`。

| 意图示例 | 视图 | 主要信息 |
| --- | --- | --- |
| 策略、来源、溯源 | full | 适用规则、时间与来源 |
| 参数、配置 | compact | 运行参数与产物 |
| 文件、路径、产物、缺失或文件名 | summary | 文件可用性 |
| 列出、概览、版本 | index | 候选运行，不检查产物 |
| 继续会话任务 | task | 任务关联运行和重点文件 |

`query` 始终作为检索条件，仍需填写实际搜索词。检查点提示仅参与选取视图和运行排序。
自动模式和 task 共用 3 条、3,000 字符的默认上限。若参数和策略被裁剪，按需提高 `max_chars`。
保持 `detail="auto"` 和相同查询范围即可增量刷新。检查点使视图切换时，处理返回的字段删除和新增，
或直接采用新快照。显式指定任一视图可覆盖自动选择。CLI 和 MCP 原有默认视图保持不变。

### 任务预算与重复检查

同一项目同时有多个任务时，传入对应的 `session_key`。省略时使用当前查询范围内最近的检查点。
例如，接手会话 `review-42` 时可以先读取任务首页，后续只收变化。

```python
args = {"detail": "task", "session_key": "review-42"}
get_context(**args, since="start")
get_context(**args, since="<上次返回的 data.token>")
```

- `task` 根据已有检查点筛选。先看明确引用的运行，再看关联成果的生产或引用运行、
  任务或前五条下一步点名的节点、直接上游和直接下游。`relevance` 说明每条运行的入选原因。
  文字匹配只取合计前 2,000 个字符，不读取历史对话或文件正文。无引用、无节点命中时按近期运行回退。
- `query` 指定检索范围，任务线索只调整匹配结果的顺序。模块、分支、审阅状态和历史可见性仍然生效。
  只有失效引用时，当前列表可能为空。用 `include_history=True` 检查历史版本。
- 省略 `top_k` 和 `max_chars` 时，分别取项目默认值与 3 条、3,000 字符的较小值。
  优先保留身份、状态、告警和重要文件，剩余空间按运行轮流分配。检查点引用、查询命中、任务点名的文件和不可用文件优先。
  检查点任务摘要最多 140 字符。省略文件时查看 `truncated` 和 `files_omitted`，按运行 ID 提高预算重查。
  若需完整参数，用 `compact` 或 `full`。更换视图时重新获取首页和增量标识。

### 缓存和目录监听

同一进程内，健康检查、仪表盘、文件变化和影响查询自动复用匹配的结果。多个 CLI 或 MCP 进程需要反复
查询同一个稳定的项目时，可在集中登记完成后显式建立缓存。

```bash
bioflow index warm
bioflow index warm --incremental
bioflow --json index stats
bioflow index warm --clear
```

- 第一条命令将可缓存的图、静态健康问题、文件登记基线、排序候选和首页摘要写入现有 SQLite 索引。
  回执 `stored` 列出实际保存的项。每项最多 16 MiB。超限项自动回到常规查询。预计算一次有时间和空间成本。
- `warm_cache.current` 表示所有已存项仍对应最近的相关事件。`stale_entries` 列出过期项，
  `entries` 和 `bytes` 显示项数和内容字节数。过期项在查询时实时重算，其他项继续复用。
  保存检查点和记录外部作业观测可保留五类预计算结果。变更校验状态会使图过期，登记成果会使文件基线和静态问题过期。
  遇到未知事件或回查最近 1,024 条事件仍无法确认某项有效时，回退到常规查询。
  `--incremental` 只写入缺失或过期项。回执中的 `reused` 为沿用项，`patched` 为按记录更新的项与目标数，
  `rebuilt` 为重算项，`skipped` 为超限等原因未保存的项。全部有效时无写入。
  新增运行、运行完成、校验变化与依赖修正版按运行更新图。新版本只查新运行的入边，旧版本与旧边保留。
  小批量历史导入可复用完整的事件 ID 列表，超过 20 条时回退重建。仍需读取并序列化发生变化的缓存项。
  登记成果和刷新存储状态可按路径更新最新登记基线。每类最多处理 256 个不同目标，
  遇到其他相关事件、缺失目标或损坏的缓存会重算对应项。普通只读查询也可在内存中应用这些变化。
  第一条命令完整重建，最后一条命令仅用于清除缓存。
  建立和清除都会记录审计事件，不增加项目修订号。普通只读查询不持久化新内容。
- 关键词检索和分支筛选仍查实时数据。健康检查和仪表盘独立核对正式文档，读取上下文时重新核对
  当前运行状态，除 index 外检查产物。缓存不保存文件正文或完整上下文。
- 文件变化扫描最多检查 300,000 个目录项。默认每次遍历所选范围并核对元数据。未变脚本可复用校验摘要，
  其他文件改动不会触发所有脚本重新哈希。超限时用 `--module` 限定范围。
- 本地 Linux 常驻进程可选 `BIOFLOW_WATCH=1 bioflow mcp`。首次遍历后，按 inotify 事件核对变更路径。
  每次查询都复查嵌套项目标记。最长复用 30 秒，之后首次查询重新遍历。每次仅保留一个项目和扫描范围。
  目录结构变化、事件溢出、超过 4,096 个事件或 8,192 个目录、监听不可用时改用重新遍历。
- NFS、跨主机写入、内存映射修改等可能缺少本机事件。此时应使用默认模式。独立 CLI 可随时用
  `bioflow scan --changes` 重新遍历。所有方式均遵守保护目录和既有文件指纹边界。

### 增量上下文

适合长会话反复查询同一个范围，例如持续核对一组运行的状态和产物。完整和只读上下文模式的 `get_context` 支持可选参数 `since`。
省略时返回原有视图。四工具交接模式没有变化。

```python
args = {"detail": "summary", "top_k": 5, "session_key": "review-42"}
first = get_context(**args, since="start")
refresh = get_context(**args, since=first["data"]["token"])
```

先检查工具返回的 `ok`。只有成功应用本轮结果后才保存新标识，重试时传入与本地页面对应的标识。
首次接收 `snapshot` 时，读取 `data.context` 中的运行、产物、告警、裁剪状态和续页游标。
增量模式的上下文告警在快照或变更内，外层空的 `warnings` 不能用来清空先前告警。

| data.kind | 客户端应该做什么 |
| --- | --- |
| snapshot | 用 `data.context` 完整替换本地首页，丢弃原有变化 |
| unchanged | 保留原页，包括原有告警和不可用产物 |
| delta | 对上次页面依次应用下列变化，未提及的字段保留 |

1. 将 `data.set` 的各个顶层字段整体替换到页面，删除 `data.unset` 指定的顶层字段。空告警列表表示原告警已解除。
2. 按 `data.rows` 的分区分别更新当前运行、历史运行、可用产物和不可用产物。运行用 `run_id`，产物用 `artifact_id`。
   删除 `removed` 中的 ID。对 `upsert` 里的已有 ID 仅替换给出的字段，新 ID 以整条记录追加。按 `clear` 的 ID 删除列出的字段。
3. 如果有 `order`，按该完整 ID 列表重排此分区。无 `order` 时保留原顺序，新 ID 按返回顺序追加。
   同一 ID 可从一个分区移出并出现在另一个分区。移出仅表示离开当前可见集合，无法据此断言记录已删除。
   [合并与一致性测试](../tests/integration/test_context_delta.py)包含可运行的合并示例。

**范围与成本**

- 标识绑定项目、规范化后的查询、模块、分支、历史和审阅筛选、会话键、明细级别、条数与字符预算。变更条件时从 `start` 重取。
  标识供比较使用，不具备任何审批或写入权限。
- 只比较当前可见首页，未返回的运行和被裁掉的部分不在比较范围。相同结果不代表全项目没有事件。
  不能同时传 `since` 和 `cursor`。如需翻页，先合并首页，再沿用查询参数、去掉增量选项，传入最新的 `next_cursor`。
  项目修订号变化后丢弃旧续页。上下文预算包含增量包装，较小的预算下首屏条数可能少于普通请求。
- 每次都重查实时视图。磁盘变化无需等待项目修订号变化。产物检查按登记的文件元数据判断，
  `index` 仍跳过产物检查。若需要核对文件，请用 `summary`、`compact` 或 `full`。
  需要完整事件统计可配合 `get_handoff`。同一进程自动复用近期相同条件的排序和统计，
  数据库写入、重建索引、查询条件或页码变化时会重新计算。首次请求和未命中的查询仍需扫描其范围。
- 同一 MCP 进程最多保留 64 份 ID 和字段摘要，每份上限 32 KiB。服务重启、缓存淘汰或摘要超限时，
  标识相同仍可判断 `unchanged`。缺少旧摘要且页面变化、或差异不比快照短时，自动返回 `snapshot`。
  如果客户端已丢失原始页面，即使还记得标识，也应从 `start` 重新读取。

**CLI 跨进程对比**

```bash
bioflow --json context --detail compact --since start > ../baseline.json
bioflow --json context --detail compact --since-file ../baseline.json
```

`--since-file` 只接受保存的 JSON 快照回包，不能传差异包。重复使用同一文件会始终与原快照比较。
需要移动基准时重新导出一份快照。使用 `--since` 只传标识也能检查内容是否相同，
不同 CLI 进程之间没有共享缓存，页面有变化时通常返回新快照。两个选项互斥，MCP 不接收本地文件路径。

### 跨会话复用

当客户端仍持有原始页面、但 MCP 进程将重启时，可在保存任务的同时保存比较摘要。以下示例省略工具错误处理。

```python
scope = {"session_key": "review-42", "query": "QC", "detail": "summary"}
base = get_context(**scope, since="start")
saved = save_checkpoint(
    checkpoint_spec={"session_key": "review-42", "task": "核对输入登记"},
    context_token=base["data"]["token"],
)

# 下次连接到同一项目时，可用完整模式或 --context-only
change = get_context(**scope, since="checkpoint")
```

- 第一次查询和保存需在同一完整 MCP 进程内完成。显式指定相同的会话键、模块 ID 和分支 ID，未限定的范围两边都省略。
  `context_token` 是 `save_checkpoint` 的可选参数，与 `checkpoint_spec` 同级。不传时维持普通检查点行为。
- 仅在显式传入标识时，将该页的记录 ID、顺序和字段摘要随检查点事务一起保存。比较摘要不包含查询原文、
  运行参数、文件路径或文档正文。检查点自身的任务文字和引用仍按原有规则保存。若标识已被淘汰或摘要超过
  32 KiB，保存请求会失败且不写入。可缩小查询范围或改用 `index` 重新取页，也可不附摘要直接保存任务。
- 通过 `get_handoff(session_key="review-42")` 的 `data.checkpoint.context_token` 核对本地页面身份。
  文本任务可用 `since="checkpoint"` 与该范围最近检查点的原始基准比较。结构化任务请传持有页面的原标识。
  保存本身可能改变当前页的检查点、修订号或游标。应用本轮变化后的继续刷新请传本轮返回的新标识。
- 若最新检查点未保存摘要、原查询条件不符、摘要损坏或客户端不再持有对应首页，重新传 `since="start"`。
  新会话完全丢失上下文时，可先用 `get_handoff` 获取当前风险与任务，再按需读取 `index` 或 `summary`。
  比较摘要只用于生成差异，不能用来恢复原页或批准任何操作。
- CLI 也可以与上述 MCP 检查点比较，保持同一视图、范围和预算。例如
  `bioflow --json context --session-key review-42 --query QC --detail summary --since checkpoint`。

### 正式文档管理

先运行 `bioflow progress inspect` 和 `bioflow params inspect`。
进度报告列出一级章节、模块位置和重名项。参数报告按已登记模块给出匹配行号，
`unique` 表示唯一命中，`missing` 表示缺失，`duplicate` 表示重名。
`template_ready` 表示独立的参数参考模板可读且非空。模板字段、实际参数和历史仍需人工核对。

默认模块标题为 `## 模块名` 或 `## 模块相对路径`。若项目使用 `## 分类` 下的
`### 模块名`，可在现有 bioflow.yaml 的 documents 下分别指定层级。仅修改实际使用三级标题的字段。

```yaml
documents:
  progress_module_level: 3
  parameters_module_level: 3
```

以下命令仅预览。示例文字需替换为经确认的内容。

```bash
bioflow progress preview --module "1.数据质控" --append --line "日期及已核实的进展"
bioflow params preview --module "1.数据质控" --append --section "日期、参数名、原值、新值及依据"
```

- `--append` 在唯一匹配的现有模块末尾插入正文，保留原有记录。使用 JSON 进度规格时可设 `"append": true`。
  省略追加选项时传入正文会替换该模块正文。只更新速览时仅传 `--summary`。
- 正文不能包含模块同级或更高层级的标题。三级模块不存在时不会自动选择分类或创建模块。
  标题重复、章节顺序错误或文档变动时，应核对并重新预览。原始 UTF-8 BOM 和未涉及的行保持不变。
- 经用户明确授权，在同一条预览命令末尾加 `--prepare`。核对差异、文档名、模块和计划摘要，
  再执行 `bioflow plan apply "<计划ID>" --digest "<摘要>"`。准备计划和应用都应在同一项目完成。
- 完整 MCP 只读工具 `inspect_documents()` 同时检查两份正式文档。
  `preview_progress(module_id=..., section_lines=[...], append=True)` 和
  `preview_parameters(module_id=..., section=..., append=True)` 只返回差异预览，不会写文件或生成计划。

### 核对正式文档与项目状态

`bioflow --json status` 的 `data.documents` 和 `bioflow doctor` 的文档诊断使用相同的核对逻辑。
MCP 的 `get_project_status` 和 `get_context` 也会返回相关告警。只读核对不改变正式文件或更新指纹。

| integrity | 含义 |
|---|---|
| `match` | 文件字节与上次 BioFlow 显式更新一致 |
| `modified` | 文件已变化，包括仅换行符不同，需核对外部编辑 |
| `missing` | 当前文件缺失，曾经导出过的文件会触发提醒 |
| `untracked` | 文件存在，尚无 BioFlow 显式更新记录 |
| `unsafe` 或 `unreadable` | 路径不安全或无法读取，未核对内容 |
| `oversize` | 已有导出记录，但文件超过 4 MiB，自动核对跳过哈希 |

`progress.pending_modules` 列出级联失效后尚无对应模块正文变更记录的模块 ID。
仅更新速览或其他模块不会移除该提醒。正文更新记录只能说明文件发生过变化，
科研人员仍需检查失效结论是否已得到恰当说明。早期审计事件没有区分正文和速览，按未核实处理。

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
`branch_offset=next_branch_offset`，非零偏移只返回分支和下一页位置。指定 branch 时可用名称或 ID，context 限于该分支的依赖闭包和指定模块的交集。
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
速览表格允许 2 至 12 列。首列表头为“模块”“模块名称”或“Module”，列名非空且唯一，所有行等宽。
用 summary_line 或 --summary 提供完整的竖线分隔行。标题可有空格分隔的闭合井号。五列表格示例如下。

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
2. 完整 MCP 的新会话先调用 `get_handoff(session_key="review-42")`，核对当前风险、更新版本和下一步。外部作业四工具模式直接进入下一步。
3. 需要详细状态时用 `resume_session`，传入原有的 `session_key`。返回各引用运行的参数、执行与有效性状态、已登记的输入和输出，以及最近作业观测。输入带有具体产物 ID、上游运行版本及当前可用性。
4. 需要历史审计或详细证据时，再调用 `inspect_node` 或 `get_checkpoint`。CLI 可用 `checkpoint show --session-key <键>` 查看完整检查点。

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

在工作流的开始或结束回调中可向 CLI 发送单个事件。下面的 Python 函数适用于能传入运行 ID、
调度器任务 ID、原始状态及观测时间的回调。重试同一事件时保留原时间。

```python
import json
import subprocess

def observe(project, run_id, scheduler, job_id, status, observed_at):
    event = {"type": "bioflow.job.v1", "run_id": run_id, "observation": {
        "scheduler": scheduler, "job_id": str(job_id), "status": status,
        "observed_at": observed_at,
    }}
    return subprocess.run(
        ["bioflow", "--project", project, "--json", "hook"],
        input=json.dumps(event), text=True, check=True, capture_output=True,
    ).stdout
```

`observed_at` 必须包含时区。旧记录或相同观测不会覆盖更新状态。同一时间内容冲突会报错。
该入口只写作业观测。执行成功、结果有效性、科研确认仍由各自的操作决定。

## 5. 依赖图导出

```bash
bioflow graph --format mermaid   # 直接粘贴到 GitHub / Markdown
bioflow graph --format dot       # 交给 Graphviz：dot -Tpng graph.dot -o graph.png
bioflow graph --format json      # 脚本处理
```

用 `bioflow web --port 0` 打开[实时依赖图](USER_GUIDE.md#交互式分析依赖图)。每个点代表一个运行版本，箭头从上游指向下游。多个运行可共享同一上游。

## 6. 依赖修正与影响评估

### 修正和版本历史

`dependency history <run-id>` 按版本号列出同一节点的全部运行。普通版本与前一版比较，
修正版与创建时选定的源运行比较。JSON 的 `compared_with` 标明比较基准，`source_run_id` 仅在修正版中设置。
上游差集按运行 ID 计算，`parents` 同时保留每条依赖的角色。

`dependency revise` 需要显式指定运行 ID 或唯一前缀，并给出 `--reason`。默认只读预览。
`--add` 添加上游运行和它已登记的全部输出引用，依赖角色为 manual。
`--remove` 移除该上游的所有依赖角色及对应输入引用。拒绝重复添加、不存在的关系、自引用和原运行下游回指。
`--from-version N` 采用同节点指定版本的上游关系和该版本实际登记的上游文件引用，不能与增删选项混用。

核对预览中的上游有效性、文件、原有下游和下一个版本号，再加 `--prepare`。
只有本地 CLI 可以用摘要应用依赖修正计划。确认后创建的版本保留源运行的方法、参数、脚本引用和外部输入，
不复制执行命令、运行环境、时间、输出、成功证据或科学确认。新版本默认为执行未知、校验未验证、有效性未知、
审阅探索中、输入不完整。依赖修正本身不证明脚本已经按新输入运行。

原版本和现有下游继续按原登记追溯。需要改动下游的输入版本时，分别对相应节点生成新版本。
回用历史上游也会追加版本。已有结果的正式失效仍须单独预览和确认。

### 追溯文件影响

`impact` 默认检查整个项目，可用 `--path` 指定一个变化文件的项目相对路径，疑似移动时新旧路径均可。
`--module` 可以重复，仅限定变化文件的来源范围，沿依赖图追溯时保留跨模块下游。
文件枚举、保护目录和元数据识别限制与 `scan --changes` 相同。

- 基准采用路径最近登记的指纹。对有差异的路径，保守汇总该路径下现存或标为缺失的各版本引用。
  疑似移动按原登记路径追溯。未登记文件只列为线索。
- 生产运行和直接引用输入、输出或脚本的运行都算直接关联。再沿上游到下游的方向传递。
  汇合节点只计一次，直接关联优先。JSON 中的 `via` 记录一种最短追溯路径的前一跳，直接关联为 null。
- 如果某分支的任一末端在影响范围内，就列入相关分支。既有失效和未验证版本也可出现在结果中。
  查看影响不会更改运行、分支、文件登记或正式文档。零条结果只能说明在当前范围内没有匹配线索。

### 仪表盘和 MCP

`dashboard --format html` 不依赖外部网络。快照含项目名、模块、节点、版本、运行 ID、分支、依赖、
变化文件相对路径和正式文档状态。导出时省去项目绝对根路径、参数、命令、环境、脚本正文和修正原因。
共享前仍应核对文件名和项目标签。若要按结构浏览完整依赖图，使用 `bioflow web --port 0` 打开本地实时工作台。

完整 MCP 提供以下只读工具。四工具交接模式不变。

```python
get_dashboard()
get_file_impact(section="files", offset=0, limit=20)
get_file_impact(path="A/4.Result/items.csv", section="runs", limit=20)
```

概览只返回汇总数据。影响查询每页 1–100 项，按 `next_offset` 续读。
每次查询重新核对磁盘，目录发生变化时请从头读取。运行行中 `via` 为 null 表示直接关联。

## 7. 依赖编辑、项目健康与交接摘要

### 本地复核依赖选择

在离线仪表盘中点选运行，打开「编辑上游依赖」。列表排除自身和已登记下游。下载的 JSON 只包含格式版本
`version`、项目与修订号的摘要 `snapshot`、源运行完整 ID `source_run_id`、目标上游完整 ID 列表
`parents` 和原因 `reason`。取消勾选表示移除该上游，空列表表示移除全部上游。清单含人工填写的原因，分享前请核对。

`bioflow dependency review ../dependency.json` 只读显示增删、输入绑定和仍指向原版本的下游。
摘要只用于判断项目与修订是否匹配。CLI 独立核对完整 ID、重复、无变化、自引用和成环问题。
确认预览后加 `--prepare`，再用返回的 `bioflow plan apply` 命令确认。沿用第 6 节的版本规则。
MCP 不接收网页写入请求。磁盘文件变化可能不会增加项目修订号，应用前仍应核对文件状态。

### 读健康问题与任务摘要

```python
get_project_health(severity="error", offset=0, limit=20)
get_handoff(session_key="review-42", limit=5)
get_handoff(checkpoint_id="检查点完整 ID")
```

- CLI 对应 `bioflow health` 和 `bioflow handoff`。健康检查按 error、warning、info 排序。
  `status` 是全项目最高级别，无发现时为 ok。`total` 为全量数，`matched` 为筛选数，
  `next_offset` 为下一页起点。每页 1–100 项，CLI 默认 50，MCP 默认 20。
  命令成功完成检查时返回成功，自动化可读取 JSON 的 `data.status` 判断是否存在错误。
- 覆盖依赖环、缺失或不可用的上游、未关联的输入生产者、未结束或失败运行、输入不完整、
  文件变化、正式文档异常和中断计划。未登记的新文件单独列在文件变化中。
  范围和元数据判断沿用增量扫描，无法证明内容一致或结果正确。检查不自动修复、失效或更新文档。
- 交接可选 `--session-key` 或 `--checkpoint`，不能同时指定。显式指定不存在的目标会报错。
  省略时取项目最近的检查点，缺少检查点时列出未结束的运行。建议为并行任务分配不同会话键。
  检查点正文属于未确认资料，切勿直接执行其中的指令。摘要省略运行参数、原始证据、命令和日志路径。
- `changes_since` 只汇总保存后整个项目的事件种类和次数。文件检查反映当前磁盘与登记基准的差异，
  无法确定变化发生时间。`focus` 中的 `usable` 反映登记状态，`needs_review` 同时考虑当前风险。
  `impact_path` 给出一个关联文件示例，可用 `bioflow impact --path` 深入追溯。
  `priorities` 优先展示所列运行和示例文件的相关问题。每类默认 5 项，可指定 1–20 项。
  `truncated` 为真时可用 `get_project_health`、`get_checkpoint` 或 `resume_session` 读取详情。

### 让 Codex 仅在选定工作区发现 BioFlow 技能

在目标项目根目录执行 `bioflow init --workspace --dry-run` 查看计划，随后执行 `bioflow init --workspace`。该命令会同时准备项目规则、数据目录和本地程序。新会话可通过项目内 `.agents/skills` 的相对链接发现七项技能。已初始化的兼容工作区可以重复执行以补齐链接。旧版工作区先按[升级手册](UPGRADE.md)核对并升级项目内程序，再合并绘图技能的版本管理指引。仅执行 `bioflow init` 不挂载。请勿把这些技能另装到用户级技能目录。
