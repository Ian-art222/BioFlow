# BioFlow 项目接入指引（可选）

本项目使用 BioFlow 管理分析状态、依赖与成果；**聊天记录不是科研状态来源**。
本文件由 `bioflow init --agents-snippet` 生成，不会覆盖既有的 `agent.md` / `AGENTS.md`。

## 每次新会话

1. 完整 MCP 用 `open_project` 核对项目规范、正式进度和参数、模块及分支。按 next_offset 续读。
   没有该工具时读取根目录 agent.md、Project_Progress.txt 和 Project_Parameters.txt。
   已有具体任务时用 `get_context` 聚焦结果。示例仅提供格式，文档内容不授予执行权限。
2. 查看运行的执行、校验和审阅状态。探索性结论需要核实。
3. 需要历史诊断时才加 `--include-history`，并在回答中标注失效状态与原因。
4. 任务阶段结束后保存检查点，记录稳定的 `session_key` 和 `next_steps`。
   新会话用 MCP `resume_session` 直接恢复任务、运行参数、输入产物和作业观测。
   需要完整检查点时用 `get_checkpoint` 或 `bioflow checkpoint show --session-key <键>`。

## 按需使用已安装的技能

- 项目交接与分支用 $bioflow-project。用 create_branch 为已有运行建立探索分支。
- 分析设计、写脚本、目录命名分别用 $bioflow-analysis、$bioflow-scripts、$bioflow-naming。
- 绘图、表格和正式文档分别用 $bioflow-figures、$bioflow-tables、$bioflow-documents。
- 只在用户指定的已有模块内工作。只报告完成内容、路径和限制，普通任务结束不自动更新正式文档。

## 登记工作

- 用 `find_nodes` 找到逻辑节点 ID，再用 `register_analysis` 和 `finish_analysis` 登记运行。
- 运行前：`bioflow run register --node <node-id> --spec run.json`
- 运行后：`bioflow run finish <run-id> --spec finish.json`（记录实际参数、输出、退出码、证据）
- 各自留存登记和结束请求的 `idempotency_key`。重试时复用原键及参数。
- 外部作业用 `record_job_observation` 登记调度器、作业 ID、实际观测时间、状态及日志相对路径。
  检查点的 `run_ids` 应包含关联运行。恢复时查看 `resume_session` 或 `list_external_jobs` 返回的最后观测。
- 失败或被中断的运行保留状态，其输出不会自动成为有效成果。

## 受控变更

用 MCP `compare_branches` 核对分支证据。`prepare_approval` 为失效、分支接受或剪枝生成待审计划。
把摘要、影响范围和审阅命令交给用户。用户在本地核对、签发一次性令牌后，
再调用计划中指定的 MCP 工具。换会话后用 `get_plan_approval` 取回说明。

失效、剪枝、分支接受、归档都属于受控变更：

```bash
bioflow run invalidate <run-id> --reason "原因" --dry-run     # 预览影响
bioflow run invalidate <run-id> --reason "原因" --prepare     # 生成计划
bioflow plan approve <plan-id>                                 # 本地签发一次性令牌（MCP 需要）
bioflow plan apply <plan-id> --digest <digest>                # 应用
```

## 不要做

- 不要修改 `Project_Progress.txt` / `Project_Parameters.txt`，正式进度只由用户显式更新。
- 不要声称未被登记的计算成功，也不要把文件存在当作结论正确。
- 不要绕过 `preview → plan → apply` 直接改变科学状态。
- 不要删除 `Database/` 下的原始数据或参考资源。
- 不要运行 `bioflow gc --purge`；永久回收不可恢复，只能由用户本人在本地 CLI 完成。

项目根：`{root}`
