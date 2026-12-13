# 开发记录

权威需求见 `docs/PRD.md`，技术设计见 `docs/TDD.md`，设计取舍见 `docs/DESIGN_DECISIONS.md`。
本文件只记录**实际完成的工作与测试证据**；未完成或未验证的内容单独列出，不以推测代替。

- 当前版本：0.2.0（P1 完成，V1.0 验证待做）
- 更新日期：2026-12-11
- 当前阶段：阶段 0–5 与 P1（FR-18 ~ FR-22）已完成并测试；阶段 6（发布前验证）部分完成

## 1. 开发与测试环境

| 项 | 实际值 |
|---|---|
| 操作系统 | Linux（Ubuntu 24.04 LTS，内核 6.8.0，测试机）；早期开发在 Windows 上进行 |
| Python | 3.12.7（主验证环境）与 3.11.18（兼容性复跑）；3.13.14（早期 Windows） |
| networkx / pydantic | 3.7 / 2.14.4 |
| typer / rich / PyYAML | 0.29.3 / 15.0.0 / 6.0.4 |
| MCP SDK | 2.3.0（v2 的 `MCPServer`，见设计决策 D01） |
| pytest / ruff | 9.2.0 / 0.17.7 |

本次验证使用仓库内隔离的 `.venv/` + `pip install -e '.[dev,mcp]'`。系统 `python3`
缺少 `ensurepip`，因此 venv 由本机 Anaconda 的 Python 3.12.7 创建；
未改动系统 Python，未使用任何真实科研数据。

## 2. 阶段状态

| 阶段 | 状态 | 说明 |
|---|---|---|
| 0 契约与脚手架 | 完成 | `pyproject.toml`、分层结构、模型、迁移 SQL、测试夹具 |
| 1 项目及存储 | 完成 | 初始化、模块、规范加载与校验、SQLite 事务与修订号 |
| 2 分析图与版本 | 完成 | 节点、运行、依赖、不可覆写的版本 |
| 3 分支与安全 | 完成 | 闭包、接受、逻辑剪枝、失效计划、归档与恢复 |
| 4 上下文与文档 | 完成 | 上下文过滤与预算、检查点、正式进度差异预览与应用 |
| 5 CLI/MCP | 完成 | 全部命令、JSON envelope、退出码；17 个 MCP 工具与令牌授权 |
| 6 发布前验证 | 部分 | 并发锁、备份、规模测试、干净环境安装已做；见第 5 节未验证项 |
| P1 增强 | 完成 | 永久回收、深度校验、FTS5、环境观测、恢复修补 |

## 3. 测试证据

### 实际 Codex 客户端接入与 token 对照

使用本机 `codex-cli 0.173.0`、`gpt-6.2-sol` 和 medium 推理设置。两组均使用两个独立的
`codex exec --ephemeral` 会话。BioFlow 组只通过项目 MCP 操作。文件组通过受限的通用文件 MCP
读取等价的节点及运行台账，用一个 JSON 文件保存交接和结果。初次预检的失败尝试未计入。

两组均选中同一个 QC v2 产物，登记 Louvain 分析（resolution 0.65）及合成作业 9151，保留日志路径，
并在第二个会话恢复并结束各自原先登记的运行。观测时间、退出码、产物路径及最终回执经独立核对，
合成原始数据哈希一致。

| 指标 | BioFlow MCP | 文件台账 |
|---|---:|---:|
| 第一阶段输入 token | 427,481 | 114,493 |
| 第二阶段输入 token | 350,263 | 146,221 |
| 累计输入 token（含缓存） | 777,744 | 260,714 |
| 缓存输入 token | 689,920 | 167,680 |
| 未命中缓存的输入 token | 87,824 | 93,034 |
| 输出 token | 2,449 | 1,643 |
| MCP 调用 | 17 | 11 |

每组一次测量，token 来自 Codex JSONL 的 `turn.completed.usage`。原始输入与输出相加，
BioFlow 组为 780,193，文件组为 262,357，约 2.97 倍。未命中缓存的输入比文件组低 5.6%，
本次运行的缓存命中率存在差异，费用及长项目性能需另行测量。

客户端验收发现，非交互配置需为测试所用的 MCP 工具配置调用授权。直接复制已登记的项目会改变
inode，产生指纹漂移，本次正式对照使用原位生成的合成项目。成功的 BioFlow 路径发生四次参数校验重试，
分别涉及运行登记、结束登记和保存检查点。恢复阶段先查了一次全局上下文，还需调用运行详情补齐参数与输入。

实验脚本、回执和用量数据位于本机 `~/tmp/bioflow-codex-bench-20261211-m1/`。

#### 类型化输入和精简恢复后的复测

沿用同一合成 scRNA-seq 演示、任务、文件台账对照、Codex CLI 版本、模型和推理设置。
登记场景相同，BioFlow 组的第二个会话使用 `resume_session`。两组均验证了原运行 ID、
输入产物、参数、作业与日志、退出码和输出内容，合成原始数据哈希一致。

| 试验 | 输入 token（含缓存） | 未命中缓存的输入 token | 输出 token | 工具调用 |
|---|---:|---:|---:|---:|
| 优化前 BioFlow | 777,744 | 87,824 | 2,449 | 17 |
| 优化后 BioFlow | 482,406 | 80,614 | 1,405 | 10 |
| 首轮文件对照 | 260,714 | 93,034 | 1,643 | 11 |
| 复测文件对照 | 291,087 | 48,527 | 1,676 | 11 |

优化后的 BioFlow 总 token 为 483,811，较 780,193 下降 38.0%。恢复阶段的调用从 7 次降至 4 次，
输入 token 从 350,263 降至 218,454，参数校验失败从 4 次降至 0 次（两阶段合计）。
复测时 BioFlow 总 token 为文件对照的 1.65 倍。各组每轮各一次，客户端缓存和 Agent 的工具选择存在差异。

全量测试通过 272 项，Ruff 检查通过。复测脚本、回执和用量数据位于本机
`~/tmp/bioflow-codex-bench-20261211-m2/`。

#### 精简上下文与写入回执后的三轮配对复测

复用上一轮的 `benchmark.py` 和 `file_mcp.py`（逐字节核对），保持模型、推理设置和任务不变。
每轮原位创建独立合成项目，文件组使用相同项目导出的台账。每组两个独立会话，先验收登记和交接，
再放入合成产物并验收恢复与结束。三轮两组均选中相同 QC v2 输入和节点，保留各自原运行 ID，
参数、作业 9151 的两次观测、日志、退出码、回执、原始数据哈希及输出内容一致。每个项目仅有一个
本次登记的运行。未提交真实作业。全量 pytest 通过 272 项，Ruff 通过。

本机 `~/tmp/bioflow-codex-bench-20261211-m3/` 中第 1、2 轮因客户端用量上限中断，未用部分记录续跑。
第 3 轮完整通过，BioFlow 与文件组总 token 分别为 449,177 和 293,359，调用 9 和 13 次。
恢复测试时客户端已升级，以下只汇总同为 Codex CLI 0.177.4 的第 4–6 轮。
总 token 为累计输入（含缓存）加输出，命中率为缓存输入之和除以输入之和。均值四舍五入。

| 轮次与组别 | 总 token | 缓存输入 | 未缓存输入 | 输出 | 命中率 | 工具调用 |
|---|---:|---:|---:|---:|---:|---:|
| 4 BioFlow | 353,385 | 286,629 | 65,075 | 1,681 | 81.50% | 9 |
| 4 文件 | 212,988 | 176,544 | 34,774 | 1,670 | 83.54% | 12 |
| 5 BioFlow | 318,320 | 257,006 | 59,805 | 1,509 | 81.12% | 9 |
| 5 文件 | 212,565 | 164,739 | 46,183 | 1,643 | 78.10% | 11 |
| 6 BioFlow | 357,585 | 290,097 | 65,928 | 1,560 | 81.48% | 9 |
| 6 文件 | 212,310 | 164,710 | 45,984 | 1,616 | 78.17% | 11 |
| BioFlow 均值 | 343,097 | 277,911 | 63,603 | 1,583 | 81.38% | 9 |
| 文件均值 | 212,621 | 168,664 | 42,314 | 1,643 | 79.94% | 11.33 |

- 总量比为 1.61，单轮范围 1.50–1.68。未缓存输入比为 1.50。上一轮单样本总量比 1.65，
  两组绝对用量分别下降 29.1% 和 27.4%。客户端版本和缓存均有变化，无法独立归因于回包优化。
- 登记阶段平均输入 201,524 对 104,996，恢复阶段 139,990 对 105,982。
  登记占输入差距的 74%。缓存输入贡献了两组输入差距的约 84%。
- 按客户端日志中工具 result 的紧凑 JSON UTF-8 字节统计，BioFlow 合计从 35,331 降至平均 24,627。
  上轮 get_context 占登记回包 10,419 / 22,522 字节。本轮默认精简为 5,111 字节，
  两轮显式请求 full 各为 8,541 字节，实际均值 7,398。三轮均主动请求完整检查点并随即
  resume_session 复查（平均 3,427 字节）。finish_analysis 从 3,052 降至 1,177 字节，
  结束后均未再次读回，省去上轮 4,696 字节的查询。恢复阶段固定 3 次调用。
- stdio 实测 tools/list 中工具数组大小为 25 项 18,811 字节对 2 项 631 字节。
  这是进一步测试按任务暴露工具的依据。回包包含文本和结构化表示，工具目录也可能按需加载，
  无法从这些字节数推算具体模型输入或费用。统计见 `summary.json`、`catalog.json` 和各轮 JSONL。

#### 四工具交接模式三轮配对复测

沿用上一节的 Codex CLI 0.177.4、gpt-6.2-sol、medium、两次独立会话及原位生成的同款合成项目。
只改 BioFlow 的启动参数和允许调用的工具名。提示词、文件服务、回执 schema 与验收逻辑保持不变。
三轮先核对登记与恢复后的记录，再汇总 `turn.completed.usage`。两组回执、指定上游、节点、
resolution、作业观测和日志、退出码、产物路径及输出内容一致，原始输入哈希相同。
每轮都只登记了一次新运行并在第二会话结束该运行。第 4 轮 Codex 还把同一输出路径写入
BioFlow 的 parameters.output_path，验收字段一致，额外元数据有差异。

| 轮次与组别 | 总 token | 缓存输入 | 未缓存输入 | 输出 | 命中率 | 工具调用 |
|---|---:|---:|---:|---:|---:|---:|
| 4 BioFlow | 188,418 | 154,214 | 33,204 | 1,000 | 82.28% | 5 |
| 4 文件 | 190,984 | 147,354 | 41,842 | 1,788 | 77.88% | 12 |
| 5 BioFlow | 188,396 | 142,810 | 44,558 | 1,028 | 76.22% | 5 |
| 5 文件 | 237,026 | 199,914 | 35,287 | 1,825 | 85.00% | 13 |
| 6 BioFlow | 188,477 | 154,294 | 33,071 | 1,112 | 82.35% | 5 |
| 6 文件 | 212,273 | 176,167 | 34,571 | 1,535 | 83.60% | 10 |
| BioFlow 均值 | 188,430 | 150,439 | 36,944 | 1,047 | 80.28% | 5 |
| 文件均值 | 213,428 | 174,478 | 37,233 | 1,716 | 82.41% | 11.67 |

- 总量含缓存输入和输出，命中率按输入加权。相对上一节 BioFlow，总量下降 45.1%，
  调用从 9 降至 5。同期文件组总量上升 0.38%。本轮总量比 0.883，调用减少 57.1%。
  未命中缓存的输入均值仅低 0.8%，其中一轮更高。样本量小，无法据此推算费用或大型项目表现。
- 登记阶段平均输入 105,614 对 97,683，恢复阶段 81,769 对 114,029。每轮第一会话均调用
  get_context、start_handoff、resume_session，第二会话调用 resume_session、finish_handoff。
  登记后仍有一次回读。全部工具调用无错误。每轮 revision 57 有登记、观测和检查点三个事件，
  revision 58 有观测和结束两个事件。
- BioFlow 工具目录从 18,811 降至 7,065 字节，工具回包合计从平均 24,627 降至 13,552 字节。
  本轮同时调整了工具目录与写入流程，无法单独量化每项贡献。
- 本机记录见 `~/tmp/bioflow-codex-bench-20261211-m4/` 下的 `summary.json`、`catalog.json`、
  `validate.py`、各轮 JSONL 及回执。未提交外部作业。
- 全量 pytest 通过 274 项。随后新增同一观测与运行结束共存的用例，补强事务审计断言，
  单独复跑 `tests/e2e/test_agent_profile.py` 三项均通过。Ruff 全仓检查通过。

外部作业追踪本地验证

- 全量 `pytest -p no:cacheprovider` 通过 271 项测试，Ruff 检查通过。
- 针对时区转换、重复提交、迟到观测、调度器和运行范围、只读模式、日志路径以及 schema v4 迁移增加回归覆盖。
- 在 `examples/synthetic_scRNAseq/build_demo.py` 生成的项目上，用两个独立的 MCP stdio 连接完成登记和恢复。
  第二个连接读回作业 ID、日志路径和最后观测，再登记 `COMPLETED`。BioFlow 运行的结果仍待登记。
- 合成项目演示和 MCP 验收均通过，两次作业会话前后的合成原始数据哈希一致。

Agent P1 本地验证

- 全量 `pytest -p no:cacheprovider` 通过 266 项测试，Ruff 检查通过。
- 新增真实 stdio 验收，覆盖节点查找、分支对比、计划审阅、CLI 签发令牌和 MCP 应用。
- 相关回归覆盖同名节点定位、只读模式、剪枝依赖冲突、过期修订号和令牌重复使用。
- 在 `examples/synthetic_scRNAseq/build_demo.py` 生成的同一个临时项目上，比较 Harmony、CCA 和 RPCA，
  为 QC v2 准备失效计划，审阅后由 CLI 签发测试令牌，并通过真实 stdio 调用应用。
  演示和 MCP 验收均通过，合成原始数据哈希一致。

Agent P0 本地验证

- `pytest -p no:cacheprovider` 通过 262 项测试，含运行重试、状态与退出码校验、schema v1/v2 升级到 v3。
- MCP 端到端测试通过真实 stdio 建立两个独立连接，验证跨连接重试、按任务恢复、引用告警和上下文筛选。
- `examples/synthetic_scRNAseq/build_demo.py` 全部场景通过，演示前后原始数据哈希一致。

V0.2.0 发布基线

在仓库根目录执行，结果为 2026-12-11 的实际输出。

```text
$ python -m pytest
256 passed in 71.49s   （0 skipped）

$ # Python 3.11.18（独立 venv）
$ python -m pytest
256 passed in 78.85s   （0 skipped）

$ python -m pytest --cov=bioflow --cov-report=term
TOTAL   4653 statements   90%   (新增模块 86%–93%，核心服务 81%–100%)

$ python -m ruff check src tests examples
All checks passed!
```

只读验收脚本 `scripts/readonly_acceptance.py` 已在合成项目上验证：
`read_only_verified=true`、`changed_files=[]`，并已加入 e2e 测试。

- `mcp/server.py` 在进程内覆盖率中显示 0%，因为它由真实 stdio 子进程测试覆盖
  （`tests/e2e/test_mcp.py::test_stdio_handshake_lists_tools`），进程内统计不到。
- 规模测试带有 `perf` 标记，对机器负载敏感；在较慢的机器上可用 `-m "not perf"` 跳过。
- 深度校验测试使用真实 Pillow/openpyxl/PyMuPDF 生成合成文件；R 语法测试在本机 R 4.4.1 上执行，
  缺少 `Rscript` 时自动跳过。

### 规模测试（NFR-05，`tests/e2e/test_perf.py`）

合成数据：10,000 个运行、500 个节点、30,000 条依赖边。文档目标为状态/局部图 ≤2 秒、级联预览 ≤5 秒。
下表为本次 Linux 实测（与 `tests/e2e/test_perf.py` 相同的构建代码，临时目录）：

| 操作 | 实测 | 目标 |
|---|---|---|
| 项目状态查询 | 0.148 s | ≤ 2 s |
| 上下文查询（带关键词） | 0.287 s | ≤ 2 s |
| 级联失效预览 | 0.036 s | ≤ 5 s |

该结果来自本机 Linux（Ubuntu 24.04，临时目录），不代表 HPC 或网络文件系统上的表现。

### 安装验证

```text
$ python -m pip wheel . --no-deps -w /tmp/bioflow_wheel2   # wheel 内含 SQL 迁移与模板
$ python -m venv /tmp/bioflow_install_venv2
$ /tmp/bioflow_install_venv2/bin/pip install '/tmp/bioflow_wheel2/bioflow-0.2.0-py3-none-any.whl[mcp,validation]'
$ /tmp/bioflow_install_venv2/bin/bioflow --version
bioflow 0.2.0
$ python synthetic_scRNAseq/build_demo.py --bioflow /tmp/bioflow_install_venv2/bin/bioflow
全部场景通过，用时约 30s；原始数据哈希保持不变
```

安装验证使用新建的干净虚拟环境；示例复制到仓库外运行，避免 `build_demo.py` 的
`PYTHONPATH` 回退把仓库源码当成已安装包。`bioflow init` 也能从安装包正确读取模板与迁移。

## 4. 需求与测试对应

| 需求 | 状态 | 主要测试 |
|---|---|---|
| FR-01 项目初始化 | 完成 | `test_project_lifecycle.py`、`test_cli_extra.py::test_init_new_project_with_space_and_chinese` |
| FR-02 模块管理 | 完成 | `test_project_lifecycle.py`、`test_modules_edges.py` |
| FR-03 规范配置 | 完成 | `test_policy_graph.py` |
| FR-04 运行登记 | 完成 | `test_runs.py`、`test_safety_edges.py` |
| FR-05 依赖图 | 完成 | `test_runs.py::test_multi_parent_integration_node`、`test_policy_graph.py` |
| FR-06 分析版本 | 完成 | `test_runs.py::test_versions_increment_and_no_overwrite` |
| FR-07 成果登记 | 完成 | `test_services_extra.py`（成果部分）、`test_safety_edges.py` |
| FR-08 级联失效 | 完成 | `test_invalidation.py` |
| FR-09 探索分支 | 完成 | `test_branches.py` |
| FR-10 安全剪枝 | 完成 | `test_branches.py`（剪枝冲突相关用例） |
| FR-11 会话检查点 | 完成 | `test_context.py`、`test_services_edges.py`（检查点用例） |
| FR-12 有效上下文 | 完成 | `test_context.py` |
| FR-13 进度与参数 | 完成 | `test_progress.py`、`test_context.py::test_checkpoint_does_not_touch_formal_progress`；标题可配置 + `progress inspect` |
| FR-14 命令行 | 完成 | `test_cli.py`、`test_cli_extra.py` |
| FR-15 MCP | 完成 | `test_mcp.py`、`test_mcp_extra.py` |
| FR-16 安全与审计 | 完成 | `test_safety_edges.py`、`test_paths.py`、`test_locking.py` |
| FR-17 安全归档 | 完成 | `test_archive.py`、`test_recovery.py` |
| FR-18 永久回收 | 完成 | `test_purge.py`（策略开关、当前引用拒绝、墓碑、指纹复核、计划过期） |
| FR-19 图表/脚本校验 | 完成（可自动部分） | `test_validators_deep.py`（Python/R/Shell 语法、TIFF DPI、PDF 字号、XLSX 样式） |
| FR-20 检索增强 | 完成 | `test_index.py`（FTS5、短查询回退、失效过滤、重建、注入安全） |
| FR-21 环境采集 | 完成 | `test_environment.py`（固定探针、R sessionInfo、不修改运行 env） |
| FR-22 中断与恢复 | 完成（安全子集） | `test_recovery_repair.py`（归档补登记、缺失标记、拒绝自动刷新指纹） |
| FR-23 平台扩展 | 部分 | Mermaid 导出与 `docs/INTEGRATIONS.md`；未做自动 Hooks/Snakefile 生成 |

### 测试矩阵（TDD 13.1）

| 用例 | 结果 | 位置 |
|---|---|---|
| T01 既有项目初始化两次、中文路径 | 通过 | `test_project_lifecycle.py`、`test_cli_extra.py` |
| T02 错误配置、保护覆盖 | 通过 | `test_policy_graph.py` |
| T03 同节点两个运行、完成后改参数 | 通过 | `test_runs.py` |
| T04 多父节点、自环、循环 | 通过 | `test_runs.py`、`test_policy_graph.py` |
| T05 传递失效、独立分支不变 | 通过 | `test_invalidation.py` |
| T06 接受后剪枝、共享 QC 保留 | 通过 | `test_branches.py` |
| T07 保留分支依赖废弃节点 | 通过 | `test_branches.py` |
| T08 共用脚本、硬链接阻止归档 | 通过 | `test_archive.py`、`test_safety_edges.py` |
| T09 保护路径、`..`、目录、未知文件 | 通过 | `test_safety_edges.py`、`test_paths.py`（符号链接用例已在 Linux 执行） |
| T10 预览后文件或修订号变化 | 通过 | `test_archive.py`、`test_invalidation.py` |
| T11 归档中断后可诊断 | 通过 | `test_recovery.py` |
| T12 恢复时原路径已有文件 | 通过 | `test_archive.py` |
| T13 检查点后失效旧运行 | 通过 | `test_context.py` |
| T14 屏蔽废弃结论、中文检索、预算 | 通过 | `test_context.py` |
| T15 自动操作不改正式文件 | 通过 | `test_progress.py`、`test_context.py` |
| T16 命令行与 MCP 一致、MCP 无删除入口 | 通过 | `test_cli.py`、`test_mcp.py` |
| T17 伪造确认、过期或重复令牌 | 通过 | `test_mcp.py`、`test_mcp_extra.py` |
| T18 并发写入与锁 | 通过 | `test_locking.py`、`test_core_extra.py` |
| T19 万级节点规模 | 通过 | `test_perf.py` |
| T20 备份、迁移、破损数据库 | 通过 | `test_doctor.py`、`test_core_extra.py`、`test_project_lifecycle.py`（v1→v2 自动迁移、损坏库拒绝覆盖） |
| T21 永久回收与墓碑 | 通过 | `test_purge.py` |
| T22 FTS5 检索与失效过滤 | 通过 | `test_index.py` |
| T23 深度校验与缺失依赖降级 | 通过 | `test_validators_deep.py` |
| T24 环境观测不改写运行 | 通过 | `test_environment.py` |
| T25 归档中断修补与漂移拒绝 | 通过 | `test_recovery_repair.py` |

## 5. 未验证与未完成

1. **HPC / NFS 未验证**：`fcntl` 锁分支已在本地文件系统覆盖，但 NFS 或并行文件系统上的
   `flock` 与 SQLite 事务表现没有实际测试。
2. **真实项目模板未完全适配**：一级章节标题已可通过 `documents.progress_summary_heading` /
   `progress_records_heading` 配置，`progress inspect` 可只读报告实际结构；但模块层级仍固定为
   `## 模块名`，更复杂的真实模板仍需核对（PRD 第 13 节）。
3. **永久回收未在真实数据上演练**：只在合成项目验证；开启前应先备份并在只读副本上演练。
4. FR-23 的自动 Hooks、Snakemake 规则生成未实现；只提供 Mermaid 与集成说明。

## 6. 下一步建议

1. 在目标 HPC/NFS 路径上复跑 `pytest`，补齐第 5 节第 1 项。
2. 用真实项目的只读副本核对进度模板结构，再决定是否扩展解析规则。
3. 在真实项目只读副本上演练 `gc --purge` 的备份、墓碑与恢复边界，再开放给用户。
4. 按 `docs/INTEGRATIONS.md` 在 Codex/Claude Code 中做一次真实 MCP 会话验证。


## 7. 项目上下文、分支交接与 Codex 技能

- 使用合成项目验证默认 MCP 的 open_project、create_branch 及按模块和分支恢复会话。
  文档分页使用原始附件副本，5 页共 5,649 个字符，拼接后与原文一致。模板不会用于填充缺失的正式文档。
- 运行 examples/synthetic_scRNAseq/build_demo.py 的全部场景。随后用两个独立的 stdio MCP 连接
  核对当前 QC v2、比较 harmony 与 cca 的共享上游，创建两个指向有效运行的探索分支，
  各自保存同一个 session_key。第二次连接按 branch_id 分别恢复两个检查点，分支、任务和运行 ID 均正确。
  三份根目录文档和合成原始数据的哈希保持不变。
- 七个技能均用 skill-creator 的 quick_validate.py 校验。已核对安装副本、界面提示及路径。
  该检查覆盖技能结构，不评估模型自动选择技能的准确率。未执行实际科研分析。
- 进度与参数回归覆盖表格列序、精确模块定位、速览单独更新、原文和模板漂移、摘要不符及按计划应用。
  图件回归覆盖同名独立 R 脚本和配套文件缺失。
- 最终全量 pytest 通过 283 项，Ruff 全仓检查通过。合成项目和测试日志保存在本机 `~/tmp/bioflow-workspace-check/`。

## 8. 通用项目初始化

- 新增 `init --workspace`。使用临时合成项目验证预览无写入、项目改名、跨目录启动 CLI 与 stdio MCP、
  两个项目的 ID 和分析分支隔离、已有数据与规则保留、重复运行、路径冲突及符号链接拒绝。
- 使用本地缓存的 Hatchling 构建 wheel，解包后以包内资源创建新项目并启动本地 CLI。
  检查源码和 wheel 生成的 agent.md 均包含七个可解析的技能路径，逐一比对内容。
- 在临时项目中自定义一个技能并移走另一个技能，调用项目内入口重新初始化，确认只补回缺失项。
  空白示例和打包验证未安装全局依赖，未读取实际科研数据。
- 全量 pytest 通过 290 项，Ruff 全仓检查通过。测试记录位于本机 ~/tmp/bioflow-layout-check/tests.log。

## 9. 项目规则统一为 AGENTS.md

- 工作区和合成示例都生成一份 AGENTS.md。规则入口包含项目接手、七个技能链接、运行登记与审批边界。
  保留旧版单文件项目，补齐工作区不会创建优先级更高的空白模板。同步项目技能说明和文档。
- 覆盖新旧文件共存、仅旧文件、缺失、分页、编码错误、符号链接拒绝、预览和重复初始化。
  合并前比对本机 BioFlow-Example 所有模板资产，确认无自定义变更后再备份和迁移，保留项目 ID。
- 离线构建 wheel 并解包验证，旧模板已移出。分别从项目外启动新项目和已迁移示例的 stdio MCP，
  open_project 首读及指定 rules 读取均返回 AGENTS.md，默认 1,169 字符一页读完，七个技能路径全部有效。
- 运行 examples/synthetic_scRNAseq/build_demo.py 通过所有场景，合成原始数据哈希未变。
- 全量 pytest 通过 293 项，Ruff 全仓检查通过。项目管理技能的仓库及本机安装副本通过 quick_validate 校验。
