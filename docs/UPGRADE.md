# 4.2.0 离线安装、升级和恢复

正式支持 Python 3.11 和 3.12，升级演练使用隔离的合成项目副本。Linux x86_64、SQLite、支持文件锁和硬链接的本地文件系统。程序交换及归档恢复分别需要 renameat2 的 EXCHANGE 和 NOREPLACE，同一设备内操作。使用可信单用户目录。HPC/NFS、跨主机写入、真实断电和物理介质故障未验证。先在副本演练，不要直接覆盖唯一工作副本。

4.2.0 沿用 schema 4。旧项目的弱指纹不会自动升级，历史文件不会自动进入回收站。升级程序保留工作区 AGENTS.md 与 Bio-skill 自定义内容，需按项目情况合并新版绘图指引。升级便携程序后重新启动 Web 服务并刷新浏览器。旧版导出的 HTML 文件由用户管理，升级不会清理项目中的历史报告。

## 从空环境安装

将 PY 设为目标解释器绝对路径，WHEELS 为匹配解释器、平台和 ABI 的完整离线依赖目录，PKG 为含双包和 SHA256SUMS-4.2.0 的只读发行目录。保留旧版的独立程序环境。使用新建的目录，不复用旧环境。

```bash
set -eu
export PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
unset PYTHONPATH
cd "${PKG:?}"
sha256sum -c SHA256SUMS-4.2.0
lab="$(mktemp -d)"
"${PY:?}" -m venv "$lab/wheel"
"$PY" -m venv "$lab/source"
"$lab/wheel/bin/python" -m pip install --no-index --find-links "${WHEELS:?}" './bioflow-4.2.0-py3-none-any.whl[mcp,validation]'
"$lab/source/bin/python" -m pip install --no-cache-dir --no-index --find-links "$WHEELS" ./bioflow-4.2.0.tar.gz
for env in wheel source; do
  "$lab/$env/bin/python" -m pip check
  "$lab/$env/bin/bioflow" --version
done
```

两者应显示 4.2.0。基础安装包含 Pydantic、PyYAML、NetworkX、Typer、Rich 和传递依赖。MCP 需要 SDK 2 及其依赖，深度校验需要 Pillow、openpyxl、PyMuPDF。源码构建还需 Hatchling ≥1.24 及其构建依赖。离线缺包时记录缺失名称与 ABI，不能以跳过依赖解析作为通过依据。SHA-256 仅核对文件一致性，来源另核。请使用 Release 附件中的正式 sdist，GitHub 自动生成的源码快照不参与双包校验。

## 先备份再迁移

停止 Web、MCP、后台任务及其他写入端。在受信本地存储保留一致的整个项目副本，包含配置、隐藏目录、程序、规则、技能和成果。不要复制活动中的 SQLite 主文件，也不要拆散 WAL 与主库。先核对项目 ID、版本、空间和文件系统。P 指向合成副本的绝对路径，B 指向项目外私有备份目录。使用 4.2.0 CLI。

```bash
bf="$lab/wheel/bin/bioflow"
"$bf" --project "${P:?}" --json backup --to "${B:?}/before.sqlite"
"$bf" --project "$P" --json workspace upgrade --dry-run
```

备份仅含状态库，拒绝重名、符号链接和受保护目录。不会备份成果或可执行程序。旧 schema 1–3 的首次写连接会在 .bioflow 内先生成 before-vN-UUID.sqlite，事务中迁移至 4 并记录 schema_migrated。4 保持原版本，高于 4 拒绝。预览发现 blocked、清单差异无法解释、锁异常、磁盘不足或旧库备份无法核验时停止。程序已是目标版本时无需交换。

## 经审阅升级和程序回滚

先审查 dry-run 的新增、变更和移除清单，再执行 prepare。以下 ID 和摘要取自该次输出。每次应用前单独核查 plan show，若修订改变应重新预览。

```bash
"$bf" --project "$P" --json workspace upgrade --prepare
"$bf" --project "$P" --json plan show "$UPGRADE_ID"
"$bf" --project "$P" plan apply "$UPGRADE_ID" --digest "$UPGRADE_DIGEST"
"$lab/wheel/bin/python" "$P/BioFlow" --json status
"$bf" --project "$P" --json doctor
```

核对项目 ID、修订、事件、个人规则和成果。旧程序保存在 .bioflow/upgrades 下。要回退程序，使用 4.2.0 CLI，明确选择已应用的升级 ID，另行生成回滚计划。

```bash
"$bf" --project "$P" workspace rollback "$UPGRADE_ID" --dry-run
"$bf" --project "$P" --json workspace rollback "$UPGRADE_ID" --prepare
"$bf" --project "$P" --json plan show "$ROLLBACK_ID"
"$bf" --project "$P" plan apply "$ROLLBACK_ID" --digest "$ROLLBACK_DIGEST"
```

回滚只交换 BioFlow 程序。状态库仍含操作历史，未撤销科学决定、迁移或文件变动。旧程序不兼容新库时仅在匹配的恢复副本上启动。收到未知提交结果时，先重开只读检查状态、事件和程序清单，避免重复执行。

## 数据库恢复演练

1. 预览备份来源、项目 ID、schema、修订、事件尾部和对应文件快照。列出快照后将缺失的记录。保持原工作区停写，保留现场。
2. 冻结恢复计划，记录源备份摘要、目标新目录、匹配版本及人工核准。仅在新目录恢复可信的同时间点配置和项目文件。确认目标没有状态库、日志或 WAL 残留。
3. 在新目录的 .bioflow 下以独占新文件方式从 before.sqlite 恢复 state.sqlite。不得原地覆盖。使用只读连接复核，下面的 DB 指向新库。

```bash
"$PY" - "$DB" <<'PY'
import sqlite3, sys
from pathlib import Path
db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
assert not db.execute("PRAGMA foreign_key_check").fetchall()
print(db.execute("PRAGMA user_version").fetchone())
print(db.execute("SELECT project_id,schema_version,revision FROM project_meta").fetchall())
print(db.execute("SELECT revision,action FROM events ORDER BY rowid DESC LIMIT 5").fetchall())
db.close()
PY
```

4. 核对原始清单、事件和成果指纹，设备或 inode 改变时逐项人工复核。只有确认一致才切换入口。发现损坏、缺文件或未知提交时保持隔离。数据库副本无法恢复丢失的外部内容。

## 维护者复测

在单独的源码检出目录使用匹配的开发环境和空的临时 HOME、TMPDIR。先确认工作区与正式标签一致。在 3.11、3.12 各执行一次。OLD_CLI 指向另一环境安装的可信 1.0.7，仅在服务、浏览器、驱动、解析器及全部子进程均受系统级网络隔离时设置浏览器变量。测试只使用合成数据。

```bash
PYTHONPATH=src python scripts/release_check.py "$PKG"/*.whl "$PKG"/*.tar.gz
"$lab/wheel/bin/python" -I scripts/installed_acceptance.py "$OLD_CLI"
export BIOFLOW_TEST_WHEEL="$PKG/bioflow-4.2.0-py3-none-any.whl"
export BIOFLOW_TEST_GECKODRIVER="${DRIVER:?}"
python -B -m pytest -p no:cacheprovider --tb=short -ra
ruff check --no-cache src scripts tests examples
node --check src/bioflow/web/app.js
```
