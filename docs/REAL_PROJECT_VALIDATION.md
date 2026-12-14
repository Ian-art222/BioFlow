# 项目只读验收

脚本适用于已经初始化、与安装程序兼容的 BioFlow 项目副本。现场人员先在受控位置创建一致的静态副本，
确认 SQLite 已正常关闭且没有待恢复的日志，再将副本只读挂载。不要对运行中的数据库做普通文件复制。
本仓库开发测试只使用临时合成项目。

## 使用

在项目副本外运行。报告须为项目外尚不存在的文件。报告可能含有内部路径和告警，应仅保存在授权范围内。

```bash
python scripts/readonly_acceptance.py \
  --project /mnt/readonly/project-copy \
  --bioflow /path/to/.venv/bin/bioflow \
  --out /tmp/bioflow-acceptance.json
```

脚本对照两次目录快照，包含项目根、隐藏路径、符号链接本身和 SQLite 状态目录。比较设备号、inode、
权限与类型、大小、mtime 和 ctime。快照不读取文件正文、不跟随链接，也不做全量哈希。
元数据相同不能保证文件内容逐字节相同。脚本保留两份路径清单，空间消耗随条目数增长。
大目录宜先用 `bioflow --project /mnt/readonly/project-copy --json census` 估算规模。

七项命令为 status、doctor、validate、progress inspect、index stats、params list 和 context。
请使用 1.0.7 的 CLI。上述命令以只读连接打开数据库，既不迁移旧 schema，也不更改 journal 模式。
命令会按原本职责读取配置、文档和登记信息。操作系统提供的只读挂载仍是最终保护。

### 迁移目录与编号文档

旧项目如果未初始化，可在授权的独立准备副本中创建管理元数据。准备完毕关闭所有写进程，再将副本
设为只读，验收时保持原有脚本、数据与正式文档不变。不应复制活动中的 SQLite 文件或使用硬链接。
如需静态分析带原路径的脚本，在准备副本的 `bioflow.yaml` 现有配置段中添加一行。

```yaml
directories:
  source_root: /previous/location/project
```

该前缀只用于字面替换，不访问原位置。只接受规范的 POSIX 绝对目录。
替换结果必须命中副本自身扫描清单。受保护目录、链接、上级跳转、未命中及多义引用仍会被排除。
映射只适用于历史脚本扫描，不改写文件或脚本。运行登记须单独审核，仍为未验证状态。

在验收命令中加 `--extended` 可同时检查 `params inspect`、`census`、`scan --changes`，
并要求进度及参数文档均可识别。报告提供耗时、失败类型、模块覆盖与目录统计。
`coverage.unique` 是可唯一定位的标题数量，`missing` 和 `duplicate` 仍需单独检查。
编号文本的 `editable` 为 false，编号匹配须核对实际名称。新增文件计数相对于已登记项，
可能包含大量历史未登记文件。只有 `changed_files` 对应验收期间观测到的元数据差异。

## 如何判断结果

- 退出码 0 表示命令检查通过且元数据一致。1 表示检查失败或元数据变化，2 表示参数或项目路径不合要求。
- 先核对 `read_only_verified`、`changed_files` 和 `failed_commands`。任何意外变化都应停止验收并核查来源。
- `commands.doctor.details.ok` 和 `commands.validate.details.summary.fail` 会影响整体结果。
  `manual` 和 `warning` 请单独核对。模板缺失或不兼容会在进度检查详情中显示，不等同于命令执行失败。
- 使用 `params inspect` 另行核对参数文档。缺少正文或标题不唯一时保留原文，先在测试模板上调整配置。
- 初始化、登记、失效、回收和恢复涉及写入，不能在只读副本上进行。当前仓库将这些流程分开在临时合成项目中验证。

## 存储并发

```bash
PYTHONPATH=src python scripts/storage_acceptance.py \
  --parent /path/to/authorized/scratch --files 1000000 --workers 8 --rounds 40
```

只在允许批量创建临时文件且配额足够的测试盘运行。脚本新建临时合成项目，结束时清理。
测量流式目录统计和单主机多进程轮流写入与恢复，核对提交数量、不同修订号数量、数据库完整性和外键。
`read_retries` 只统计恢复时遇到并发修订变化后的重试。脚本不重试失败的提交。
默认使用 DELETE 日志。目标环境需单独检查跨节点锁、客户端缓存一致性、中断和重连。
本机结果不能证明 NFS 支持可靠的跨主机并发写入。未确认前保持单写入者，避免在共享文件系统上启用 WAL。


### 单机与跨主机并发检查

可在上面的临时合成盘测试中添加 `--crash-test`，让子进程在提交前退出，再验证修订号和事件均未保留。
`--cpus 0 16 32 48` 将普通进程轮流绑定到指定 Linux CPU，实际可用编号以运行环境为准。
`--lock-timeout 90` 只在临时项目中配置 `project.write_lock_timeout_s`。
有效整数为 1 至 300 秒，默认 5 秒。它只影响等待项目锁的时长，不自动重试提交，也不更改 SQLite 同步设置。

```bash
python scripts/storage_acceptance.py --parent /local/scratch --mpi local \
  --workers 8 --rounds 40 --lock-timeout 90 --crash-test
```

以下检查仅在已分配的多主机 Open MPI 作业中运行。各主机必须看到相同绝对路径的脚本、Python
环境和可写的共享测试盘。先确认挂载类型、路径、锁服务和剩余配额，勿在生产项目目录运行。

```bash
python scripts/storage_acceptance.py --parent /shared/test-scratch --mpi allocation \
  --workers 8 --rounds 40 --min-hosts 2 --lock-timeout 90 --crash-test
```

启动器等待所有进程确认项目 ID 和共享标记，汇总各进程提交数与去重后的主机名数量。
主机名只能辅助判断调度位置。须另行记录实际计算节点和文件系统类型。
未满足 `--min-hosts`、写锁超时、修订不一致或数据库检查失败都会使命令失败。
子进程退出不等同于断网。只有在隔离的存储演练环境中才能验证网络分区与重连。

### 本地共享存储故障模拟

使用包含 BioFlow 的 Python 环境，指定允许创建临时工作区的目录。

```bash
python scripts/storage_fault_acceptance.py --parent /local/scratch
```

命令在独立临时项目中运行真实 SQLite 事务，模拟失效的锁服务、过期句柄、锁路径替换和提交前中断。
模拟确认丢失时，先完成真实提交，再向调用者报告异常。重新打开数据库后检查重复回执、修订号、事件、
独立读连接的可见性及外键与完整性。报告的 `simulation` 为 true。没有修改挂载、阻断网络或连接其他主机。

提交前的数据库操作故障会返回 `not_committed`。若 COMMIT 返回异常，则返回 `unknown`。
先检查挂载并重新打开项目，核对审计事件、计划、检查点或用量，避免自动重复执行。文件操作还需核查
实际路径和操作日志。SQLite 事务回滚不能撤销已执行的外部文件操作。设备号和 inode 复核能发现可见的
文件替换，无法保证发现 NFS 租约丢失或客户端缓存造成的过期视图。
