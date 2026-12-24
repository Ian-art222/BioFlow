# BioFlow 4.2.0

2026-12-24 · Linux x86_64 · Python 3.11 / 3.12 · SQLite schema 4

这次更新让同一幅图的多次修订可以成组管理。打开 `bioflow web`，在「回收站」勾选两个版本即可并排查看 PNG。选择「还原」可以只找回原文件，选择「设为当前」可以重新采用历史版本并预览旧版回收范围。

## 从 4.0.0 升级后有哪些变化

- **成果版本**　同一分析节点下，每版使用独立运行和输出路径。用 `bioflow version add RUN_ID --reason "本版改动"` 登记。第一版成为当前版，后续版本先作为候选。用 `bioflow version list` 查看版本和回收情况。
- **项目回收站**　切换前先预览还原、回收及保留清单。共享文件和受保护文件留在原位，原路径被占用时拒绝覆盖。可用 `--keep N` 保留最近使用的版本，0 表示全部保留。移动须由本地 CLI 按计划和摘要确认，回收站不会自动清空。
- **图件交付**　明确标为 `figure` 的自有、未保护 PNG、PDF、SVG、TIFF、JPEG 在 16 MiB 以内可登记强摘要。工作台只提供版本组内通过核验的 PNG 预览。项目绘图指引要求在对话中展示 PNG，并提供矢量文件及办公文档的本地链接。
- **实时依赖图**　整合此前 4.1.0 开发版的图形工作台，可搜索、筛选、缩放和追溯上下游。原 `bioflow graph --format html` 已移除，请改用 `bioflow web`。tree、JSON、DOT、Mermaid 和其他 HTML 报告保留。
- **Codex 接入**　`bioflow init --workspace` 在项目内挂载七项技能。普通初始化不挂载。未扩大 MCP 写入权限。

[版本操作示例](https://github.com/Ian-art222/BioFlow/blob/v4.2.0/README.md#成果版本与回收站) · [更新记录](https://github.com/Ian-art222/BioFlow/compare/v4.0.0...v4.2.0)

## 安装与升级

下载下方的 wheel、tar.gz 和 SHA256SUMS-4.2.0 到同一目录。校验时使用发行附件中的 tar.gz。离线安装前将 WHEELS 设为已备齐依赖的本地目录。

```bash
set -eu
sha256sum -c SHA256SUMS-4.2.0
python3.12 -m venv "$HOME/.venvs/bioflow-4.2.0"
source "$HOME/.venvs/bioflow-4.2.0/bin/activate"
python -m pip install --no-index --find-links "${WHEELS:?}" './bioflow-4.2.0-py3-none-any.whl[mcp,validation]'
python -m pip check
bioflow --version
```

升级前停止写入，备份整个项目并保留旧程序。在项目副本中运行 `bioflow workspace upgrade --dry-run`，核对计划后再升级。外部 CLI 更新不会自动更换项目内程序或覆盖个人指引。已有弱指纹不会自动升级，旧图也不会自动移动。详见[升级与恢复](https://github.com/Ian-art222/BioFlow/blob/v4.2.0/docs/UPGRADE.md)。

## 验证范围和限制

全量测试通过 833 项，0 失败、0 跳过。在 Linux、Python 3.12 环境验证两种发行包，从 4.0.0 和 4.1.0 开发版分别演练升级、CLI/MCP/Web 查询、备份恢复及程序回滚。详见[发布检查清单](https://github.com/Ian-art222/BioFlow/blob/v4.2.0/docs/RELEASE_CHECKLIST.md)。

工作台仅绑定 IPv4 回环地址，同机用户可能看到项目数据和已登记图片。请仅在可信设备使用。严格离线环境需另行隔离浏览器和子进程。HPC、NFS 和跨主机写入暂不支持。详见[已知限制](https://github.com/Ian-art222/BioFlow/blob/v4.2.0/docs/LIMITATIONS.md)。

## SHA-256

```text
d1be49efe145993ef556695441d81e219584540d330d17f15781c10a70f47a9b  bioflow-4.2.0-py3-none-any.whl
63834bab23e788d1f4ed3655610dfd1c143a4aa316bf6fbdada800076eea9357  bioflow-4.2.0.tar.gz
```
