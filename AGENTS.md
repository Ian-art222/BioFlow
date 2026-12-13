# AGENTS.md — BioFlow 仓库开发规范

本项目实现 BioFlow：本地优先的生物信息学项目管理与分析规范化工具。
权威需求文档位于 `docs/PRD.md` 与 `docs/TDD.md`，二者冲突时以 PRD 的保护边界为准。

## 硬性约束

1. 分层依赖方向固定：`cli`/`mcp` → `services` → `core` + `storage`。
   `core` 与 `storage` 不得导入 `typer`、`rich` 或 MCP SDK。
2. CLI 与 MCP 不实现业务规则，只调用共享服务层。
3. 任何写操作都在 `BEGIN IMMEDIATE` 事务内完成，并同时写 `events`。
4. 科学确认、运行成功、有效性、归档状态分别记录，不得合并成一个"成功"字段。
5. 高风险操作（失效、剪枝、归档、恢复、正式文档写入）必须经过
   `preview → plan → apply`，MCP 变更工具需要 CLI 签发的一次性令牌。
6. 不读取大型二进制内容（FASTQ/BAM/RDS），不做默认全量哈希。
7. 测试只使用临时目录与合成数据，绝不触碰真实科研数据。

## 工作方式

- 每阶段先写测试，再实现，再运行 `pytest`。
- 设计变化写入 `docs/DESIGN_DECISIONS.md`，进度与测试证据写入 `docs/DEVELOPMENT.md`。
- 不提交、不推送、不联网、不安装系统软件。
