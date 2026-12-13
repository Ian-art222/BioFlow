# 示例：合成 scRNA-seq 项目

这个目录提供一个**完全合成**的端到端演示，不包含任何真实科研数据。它通过真实的
`bioflow` 命令行（读取 JSON envelope）走完 PRD 里的主要场景，因此也是一份可执行的验收脚本。

## 运行

```bash
# 已安装 bioflow 时
python build_demo.py

# 未安装时（脚本会自动把仓库的 src/ 加入 PYTHONPATH）
python build_demo.py

# 保留生成的项目以便查看
python build_demo.py --out /tmp/bioflow_demo_project
```

`--out` 指向的目录必须为空，脚本不会在非空目录中演示。

## 演示内容

| 步骤 | 对应需求 | 断言 |
|---|---|---|
| 1. 初始化 | FR-01 | 用 `init --workspace` 生成统一入口 `AGENTS.md` 和项目技能，原始数据哈希保持不变 |
| 2. 登记运行 | FR-04/05/06/07 | 7 个运行形成 QC → Harmony/CCA/RPCA → Cluster → Annotation/DEG 的依赖图，全部 `valid` |
| 3. 接受与剪枝 | FR-09/10 | 接受 harmony 后 CCA/RPCA 仍是探索状态；剪枝后共享的 QC 保留、文件未被删除 |
| 4. 归档与恢复 | FR-17 | 共享的 QC 成果被列为 `blocked`；独占成果归档后可恢复 |
| 5. 级联失效 | FR-08/12 | 预览列出 7 个受影响运行；失效后默认上下文为空；原始数据不变 |
| 6. 新版本 | FR-06 | 修正方法登记为 QC v2，v1 保持失效且不被覆写 |
| 4b. 检索与环境观测 | FR-20/21 | FTS5 索引可用；固定探针只观测环境，不执行分析脚本 |
| 7. 正式进度 | FR-13 | 只修改目标模块，文档其他内容保持不变 |
| 8. 永久回收 | FR-18 | 归档后用 CLI 计划确认；文件删除，artifact 行与墓碑保留 |
| 9. 诊断与备份 | NFR-08/22 | `doctor` 无错误，`recover` 无待处理项，备份文件生成 |

运行成功的最后一行类似：

```text
全部场景通过，用时约 30s；原始数据哈希保持不变：dd943a2a86a57299…
```

## 手动跟随

`specs/` 里是可以直接用于命令行的登记样例：

```bash
bioflow run register --node <node-id> --spec specs/run.qc.json
bioflow run finish <run-id> --spec specs/finish.qc.json
```

样例中的路径、参数和数值都是合成的，仅用于说明字段含义。
