# 发布与 V1.0 验收清单

本文件区分"0.2.0 已验证"与"V1.0 仍需真实环境确认"，避免把合成数据结果当成最终发布依据。

## 0.2.0 已验证（本机 Linux）

- [x] 256 个测试通过，0 skipped；覆盖率 90%
- [x] `ruff check src tests examples` 通过
- [x] wheel 在干净 venv 安装，`bioflow --version`、`--help`、`doctor` 正常
- [x] 合成 scRNA-seq 全链路演示：初始化、运行、分支、失效、进度、永久回收、诊断
- [x] 原始数据哈希在演示前后不变
- [x] schema v1 → v2 自动迁移；损坏数据库拒绝覆盖
- [x] Python 3.11.18 独立 venv 全量测试通过（256 passed）
- [x] 只读验收脚本在合成项目上验证 `read_only_verified=true`

## 0.2.0 使用前人工检查

- [ ] 备份状态库：`bioflow backup --to /path/state-$(date +%F).sqlite`
- [ ] 若要启用永久回收：确认 `cleanup.permanent_delete_enabled: true` 的影响范围，
      先用 `--dry-run` 查看 blocked 原因，再 `--prepare`
- [ ] 首次在真实项目运行 `bioflow doctor` 与 `bioflow validate`
- [ ] 确认团队知道：`progress`、`params`、永久回收只能由人显式执行

## V1.0 发布门槛（尚未全部满足）

- [ ] 在一个真实科研项目的**只读副本**上完成初始化、登记、上下文恢复、失效演练
- [ ] 在真实项目只读副本上运行 `scripts/readonly_acceptance.py` 并保存报告
- [ ] 用真实 `Project_Progress.txt` / `Project_Parameters.txt` 核对模板解析规则
- [ ] 在目标 HPC/NFS 路径复跑全量测试
- [ ] NFS 上验证文件锁与 SQLite journal 策略（可能需要把状态库放本地磁盘）
- [ ] 至少一个 Codex 或 Claude Code 客户端完成真实 MCP 会话（含压缩后 checkpoint 恢复）
- [ ] 永久回收在真实数据副本上演练：备份、墓碑、失败恢复、不可恢复说明
- [ ] 确认包名、许可证、版本号与发布渠道（PRD 第 13 节）

## 发布命令

```bash
python -m pytest
python -m ruff check src tests examples
python -m pip wheel . --no-deps -w dist
python -m venv /tmp/bioflow-release
/tmp/bioflow-release/bin/pip install 'dist/bioflow-0.2.0-py3-none-any.whl[mcp]'
/tmp/bioflow-release/bin/bioflow --version
```

V1.0 之前不要把 0.2.0 的宣传语写成"已完成真实项目验证"。
