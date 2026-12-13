# 真实项目只读验收

V1.0 的最后一个门槛是在真实项目的**只读副本**上验证。`scripts/readonly_acceptance.py`
把这一步固定成一个可复查的检查，不执行任何写命令。

## 使用

```bash
# 1. 复制一份真实项目（不要对原项目直接跑）
cp -a /data/Project/Safflower /tmp/Safflower-readonly

# 2. 在副本上运行只读验收
python scripts/readonly_acceptance.py \
  --project /tmp/Safflower-readonly \
  --bioflow /path/to/.venv/bin/bioflow \
  --out /tmp/safflower-acceptance.json
```

脚本会：

1. 对项目内用户文件做快照（`.bioflow/` 除外；超过 50 MB 的文件只记元数据，不读取内容）；
2. 依次执行只读命令：`status`、`doctor`、`validate`、`progress inspect`、
   `index stats`、`params list`、`context`；
3. 再次快照并比较，输出 `read_only_verified`、`changed_files`、`failed_commands`。

退出码：`0` 全部通过且文件未变；`1` 有命令失败或文件变化；`2` 参数/项目错误。

## 结果解释

- `ok=false` 且 `changed_files` 非空：先不要继续，检查是否有命令意外写入；
- `doctor` 返回 `ok=false`：数据库/成果/归档存在真实不一致，按 `details.recovery` 处理；
- `progress_inspect.supported=false`：把真实模板的一级章节关键字写入
  `documents.progress_summary_heading` / `progress_records_heading`，再重跑；
- `validate` 的 `manual` 项必须由人核对，脚本不会把它们当通过。

## 注意

- 只读命令在旧 schema 项目上可能触发**数据库迁移**；这属于工具元数据，不在用户文件快照内。
  迁移前建议先 `bioflow backup`。
- 脚本不检查 HPC/NFS 锁行为，也不执行 `gc --purge`；这两项按
  [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md) 单独演练。
