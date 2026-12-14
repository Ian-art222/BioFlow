# 变更记录

本文件记录 BioFlow 各版本的变化。未实现或仅部分实现的功能会明确写出，不以"已完成"表述。

## 1.0.7 — 2026-12-14

- Codex 原生 Hook 在同一交接内复用多版本运行的相同状态，保留各自的 ID、版本和可用性。
- 判断依据可能缺失时提醒按检查点 ID 补读。常规 CLI、MCP 和数据库结构不变。
- 从第 24 轮接续到第 52 轮。新增 28 轮配对盲测中补读从 18 次减至 2 次，总 Token 下降 23.34%，未缓存输入增加。详见[开发记录](docs/DEVELOPMENT.md)。

## 1.0.6 — 2026-12-14

- Codex 原生 Hook 识别累计完成清单，优先交接新增结果和适用范围，保留重开事项。
- 长清单在预算内分开显示首尾，避免新增结果被历史条目挤掉。常规 CLI/MCP 记忆格式和 schema v4 保持不变。
- 已完成四任务共 24 轮真实模型接续对照，含中断模拟与历史重开。详见[开发记录](docs/DEVELOPMENT.md)。

## 1.0.5 — 2026-12-14

- 原生 Codex Hook 优先保留完整阻塞、待办与首条本轮结果，减少旧完成项。常规 CLI 和 MCP 仍保留历史窗口。
- 自动预算缩减后，若能一起放下当前阻塞、待办、引用和关键结果，允许有限追加字符以减少补读。显式上限及项目上限保持不变。
- 四条任务线各完成六轮独立模型接续。详见[开发记录](docs/DEVELOPMENT.md)。

## 1.0.4 — 2026-12-14

- 修复任务重新打开后仍显示已完成、跨会话比较隐藏新完成项的问题。已保存检查点保持原样。
- 修复预算不足时跳过第一步的问题。Codex Hook 利用剩余空间补全当前阻塞与待办，并在信息可能不完整时提示补读。
- Hook 最多携带两条历史完成项，仍报告省略数量。保留 CLI 和 MCP 的历史窗口及 schema v4。
- 在授权副本上完成真实模型分组盲测、补读及下一轮接续。详见[验收记录](docs/DEVELOPMENT.md)。

## 1.0.3 — 2026-12-14

- Codex 原生 Hook 在紧凑任务记忆中合并状态完全相同的多条运行，去掉空数组并正确预留省略计数。
- 保持 CLI 与 MCP 常规记忆响应结构、显式预算及 schema v4。混合状态仍逐条复核。
- 在已授权的只读副本和隔离管理库上验证长期交接，记录实测用量与同内容输入增量对照。

## 1.0.2 — 2026-12-13

- 提供 `codex-hook` 及配置输出。任务键固定到项目，原生 `SessionStart` 恢复紧凑记忆，`PostModelRequest` 登记逐请求计数。
- 新增 Codex 原生自动调用验收和共享存储故障模拟。两项检查均使用临时合成项目。
- 打开既有状态库时禁止隐式创建空库。提交前复核锁及数据库文件身份，区分提交前失败和确认丢失。
  保持 schema v4 和原有 SQLite 同步策略。

## 1.0.1 — 2026-12-13

- 支持迁移项目绝对路径的显式前缀映射、R 多行字符串、两种图注路径及中文编号文档的只读识别。
- 兼容 Codex app-server 用量通知，隔离不同线程，减少重复回执的写锁竞争。
- `doctor` 跳过历史计划正文，文件指纹比较减少元数据查询。项目锁区分锁竞争和锁服务故障，支持配置等待上限。
- 新增扩展只读检查、合成 Codex 验收、进程中断恢复、NUMA 绑核与 MPI 并发检查。数据库仍为 schema v4。

## 1.0.0 — 2026-12-13

- 在 CLI 与 MCP 提供按任务恢复、分页、快照与差异、分层完成摘要和显式跨会话去重。模型用量支持逐请求与累计回执，按实测消耗调节默认字符预算。
- 为新增运行、依赖修正、运行完成和小批量历史导入增量更新图缓存。增加大型目录流式统计、离线审核和文件变化检查。
- 加入可移植工作区、程序清单、可核验的离线升级与回滚。支持历史文档标题和多列速览表。外部作业观测可由本地 Hook 传入。
- schema 版本为 4，写入时按需增加查询索引。旧项目先备份，升级程序、迁移数据库和恢复备份分别操作。
- 本地构建，尚未发布到公共渠道。现场验收状态见 [发布清单](docs/RELEASE_CHECKLIST.md)。

## 0.2.0 — 2026-12-11

对应 PRD 的 V0.2 / P1 范围。P0 行为保持兼容；数据库 schema 升级到 v2（自动迁移）。

### 新增

- FR-18 永久回收：`bioflow gc --purge <artifact-id> --dry-run|--prepare` → `plan apply`。
  默认 `cleanup.permanent_delete_enabled=false`；只接受由 BioFlow 归档、指纹吻合、且仅被
  `invalidated`/`rejected` 运行引用的文件。删除后保留 artifact 行、指纹与 `artifact_purged` 墓碑事件；
  MCP 不提供入口。
- FR-19 深度校验：`bioflow validate --deep` 使用 `ast`、`Rscript parse()`、`bash -n` 做语法检查；
  Pillow 读取 TIFF/PNG DPI；PyMuPDF 检查 PDF 最小字号；openpyxl 检查 XLSX 字体、字号、冻结窗格与自动筛选。
  可选依赖缺失或无法可靠判断时返回 `manual`，不冒充通过。
- FR-20 FTS5：新增 `context_docs` 索引写入与 FTS5 虚拟表（优先 trigram，回退 unicode61），
  `context` 查询用 BM25 排序但仍实时过滤失效/拒绝状态；新增 `bioflow index rebuild/stats`。
- FR-21 环境采集：`bioflow env collect --run|--module` 使用固定探针（platform、python、R sessionInfo）
  保存未确认观测；`env list` 查询。分析脚本从不被执行，已登记运行的 env 不被改写。
- FR-22 恢复：`bioflow recover` 扫描 `applying/partial/failed` 计划、缺失成果与指纹漂移；
  `--apply` 只补登记"源不存在、归档存在、指纹吻合"的移动，并把缺失文件标记为 missing，不移动/删除文件。
- FR-23：`graph --format mermaid`；新增 `docs/INTEGRATIONS.md`（MCP、Codex/Claude Code、Snakemake 边界）。
- 正式进度适配：`progress inspect` 只读报告文档标题/模块块；`documents.progress_summary_heading`
  与 `progress_records_heading` 可配置，真实模板无需改代码即可匹配一级章节。
- `BIOFLOW_MCP_READONLY=1` 现在同时阻止登记类写入与受控变更（即使持有令牌），
  使"只读会话"语义完整。

### 变更

- 数据库 schema v2：`environment_observations`、`context_index_meta`，启动时自动迁移。
- `bioflow gc` 现在报告 archived 对象与 `purge_eligible`，不再以 `blocked=true` 表示"永不支持"。
- `validate` 增加 `table_title` 人工项和 `artifact_location` 检查。

### 未实现 / 仍需验证

- HPC/NFS 环境未实测（Python 3.11 与 3.12 均已通过全量测试）。
- 真实项目进度模板结构未适配。
- 永久回收只在合成数据上验证；真实项目启用前应先备份并做只读演练。
- FR-23 的自动 Hooks / Snakemake 规则生成没有实现，只提供集成说明。

## 0.1.0 — 2026-12-11

首个开发基线版本，对应 `docs/PRD.md` 的 V0.1 范围。

### 新增（P0）

- 项目初始化 `bioflow init`：只创建 `bioflow.yaml` 与 `.bioflow/`，可重复执行，不改动用户文件。
- 模块登记与标准子目录：`module register / prepare / list`，不会自动创建一级模块。
- 运行登记：`run register / finish / inspect / list`，版本自动递增，已完成的运行不可改写。
- 依赖图：以运行 ID 为端点的有向无环图，`graph --format tree|json|dot`。
- 级联失效：`run invalidate --dry-run | --prepare`，只影响传递性后代。
- 探索分支：`branch create / show / compare / accept / prune`，接受不隐式剪枝，冲突时拒绝。
- 操作计划：`plan list / show / apply / approve`，计划绑定项目修订号与摘要值，过期自动失效。
- 安全归档与恢复：`artifact archive / restore`，逐文件操作日志，`doctor` 给出恢复建议。
- 有效上下文 `context` 与会话检查点 `checkpoint save / show`。
- 正式进度文档：`progress preview / apply / adopt-template`，差异预览后原子写入。
- 参数记录 `params list / record`、规范校验 `validate`、诊断与备份 `doctor`、`backup`。
- 命令行统一 JSON envelope 与退出码；`--project`、`--json` 可写在子命令前后。
- MCP stdio 服务与 17 个工具；变更类工具需要本地命令行签发的一次性令牌。

### 部分实现

- FR-19 规范校验：路径、命名、存在性与指纹检查，其余以 `manual` 项列出；未接入 Pillow、openpyxl、PyMuPDF。
- FR-20 检索：结构化过滤加关键词/中文子串匹配；未建立 FTS5 索引。
- FR-21 环境：只记录登记时提供的环境信息；不主动采集。

### 未实现

- FR-18 永久回收：命令行与 MCP 均不提供，`bioflow gc` 只报告已归档对象。
- FR-22 的自动修复：`doctor` 只给出建议，不自动修改数据库或文件。
- FR-23 平台扩展。

### 已知限制

- 已在 Linux（Ubuntu 24.04 + Python 3.12.7）上完整测试，早期开发在 Windows + Python 3.13 上完成；
  Python 3.11、NFS/HPC 环境尚未验证。
- 归档只支持同一文件系统内的移动。
