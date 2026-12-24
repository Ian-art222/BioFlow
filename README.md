# BioFlow

BioFlow 是一款本地优先的生物信息学项目管理工具。它把分析记录保存在项目目录中，方便你追溯结果、找回旧图，也让 Codex 在新会话中接着上次的进度工作。

[下载 v4.2.0](https://github.com/Ian-art222/BioFlow/releases/tag/v4.2.0) · [安装与升级](docs/UPGRADE.md) · [使用手册](docs/USER_GUIDE.md) · [接入 Codex](docs/INTEGRATIONS.md)

## 能做什么

- **追溯分析**　从一张图或一个结果出发，在依赖图中查看上游数据、脚本和参数。
- **管理版本**　并排对比两版图，确认后将旧图和独占数据移入回收站。共享文件留在原位，旧版随时可还原。
- **接续工作**　保存当前任务、已完成步骤和待解决的问题，换个会话也能继续。

## 快速开始

支持 Linux x86_64 和 Python 3.11 / 3.12。下载 wheel 后，在 Python 虚拟环境中安装。

```bash
python -m pip install './bioflow-4.2.0-py3-none-any.whl[mcp,validation]'
```

进入一个空目录，创建项目并打开本地工作台。

```bash
bioflow init --workspace
bioflow web --port 0
```

在浏览器打开终端显示的地址。按 Ctrl+C 停止服务。

已有分析目录？先看[如何接入已有项目](docs/USER_GUIDE.md#扫描已有项目并辅助登记)。BioFlow 不会自动重跑分析，归档和恢复都需要确认。

[命令速查](docs/USER_GUIDE.md#命令速查) · [成果版本与回收站](docs/USER_GUIDE.md#成果版本与回收站) · [更新记录](CHANGELOG.md) · [MIT 许可](LICENSE)
