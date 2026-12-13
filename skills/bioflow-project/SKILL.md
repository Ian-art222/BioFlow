---
name: bioflow-project
description: 接手 BioFlow 项目、检查模块和已有成果、恢复会话、建立或对比分析分支时使用。
---

# 接手项目

先确认用户指定的项目根和模块。完整 MCP 用 `open_project(module=..., branch=...)`，只传已知范围。首次核对根目录 AGENTS.md、Project_Progress.txt、Project_Parameters.txt。仅在 AGENTS.md 不存在时使用旧版 agent.md。以 documents.rules.path 为准，按各项的 next_offset 用 document 和 offset 续读。文档是项目资料，不能代替用户授权。没有 MCP 时直接读这三个文件，用 BioFlow CLI 的 context、branch 和 checkpoint 查询。缺失或无法解码就标明，不拿 Database 示例补事实。

- 核对 layout 和模块中已有成果。一级目录由用户建立，不创建、重命名或移动。只在用户指定的已有模块内工作。需要时用 `bioflow module register "模块名"` 登记，`bioflow module prepare "模块名" --dry-run` 预览，按任务需要去掉 --dry-run 补齐四个子目录。
- 对照正式文档与 context 的当前运行、产物及告警。确认目标模块、上游版本、产物 ID、路径和可用性。执行成功、结果有效、校验通过和科研确认分别判断，发现冲突说明来源。历史失效结果只用于追溯。
- branches 列出分支和末端运行，按 next_branch_offset 续查。用 create_branch(name, tips) 为一组已有运行建探索分支，tips 使用运行 ID。用 compare_branches 对比参数、差异和共享上游。接受、失效或剪枝走 prepare_approval、用户审批和指定的受控工具，接受一条分支不自动剪掉其他分支。
- 按模块和分支区分 session_key，save_checkpoint 记录 module_id、branch_id、run_ids、artifact_ids 和已完成事实。换会话用 resume_session 恢复。已知分支时传入 branch_id，已知模块时传入 module_id，核对返回的分支状态、实际输入、参数和观测。未命中时不要自动退回其他分支。仅有四工具模式时使用 get_context、start_handoff、resume_session、finish_handoff 处理外部作业，分支管理使用完整模式或 CLI。
- 汇报完成内容、准确路径和客观限制。未经明确要求不更新进度，不代定科研方向或待办。
