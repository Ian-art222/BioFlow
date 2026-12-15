# BioFlow 4.0.0

适用于 Linux x86_64 单机科研项目、分析流程和 AI Agent 上下文管理。支持 Python 3.11、3.12 和本地文件系统，状态库沿用 schema 4。

## 如何开始

从本次 GitHub Release 下载 wheel、sdist 和 SHA256SUMS-4.0.0，在同一目录核验。离线安装需要预先备好与平台和解释器匹配的依赖。请将 WHEELS 指向该目录。

```bash
set -eu
sha256sum -c SHA256SUMS-4.0.0
python3.12 -m venv "$HOME/.venvs/bioflow-4.0.0"
source "$HOME/.venvs/bioflow-4.0.0/bin/activate"
python -m pip install --no-index --find-links "${WHEELS:?}" './bioflow-4.0.0-py3-none-any.whl[mcp,validation]'
python -m pip check
bioflow --version
demo="$(mktemp -d)"
bioflow --project "$demo" init
bioflow --project "$demo" --json status
```

升级 1.0.7 前停止所有写入，备份整个项目并保留旧程序。在副本预演升级。数据库恢复、程序回滚和科研文件恢复是三个独立操作。详见[升级与恢复](https://github.com/Ian-art222/BioFlow/blob/v4.0.0/docs/UPGRADE.md)。

## 主要变化

- 统一 CLI、MCP、Web、检查点及恢复的文件校验。受控小文件原位改写会触发复核，必需依赖的风险沿下游传播，历史运行结果保留。
- 本地 Web 支持双标签同步、失效游标重读和过期响应保护。归档和恢复按操作标识区分已登记确认、补登记和结案。
- 支持检查点、任务记忆、证据审阅和变更提案。科学结论仍由人员确认。未扩展 MCP 写入权限，检查点写入使用本机 CLI。

## 验证范围和限制

Python 3.11、3.12 各自离线安装 wheel 和 sdist，在合成项目验证 CLI、只读 MCP、本地 Web、旧版升级、迁移、数据库恢复及程序回滚。每格合并主机与隔离浏览器测试后覆盖 903 项及 40 个子测试。详见[发布检查清单](https://github.com/Ian-art222/BioFlow/blob/v4.0.0/docs/RELEASE_CHECKLIST.md)。

Web 使用 IPv4 回环和本地资源。历史 Firefox 会话出现过外联，触发原因未完全确定。严格离线环境须对服务、浏览器、驱动、解析器及子进程实施系统级网络隔离。尚无独立网络隔离认证。真实模型配对、效率及 Token 节约率尚未验证。HPC、NFS 及跨主机并发暂不支持。

## SHA-256

```text
2152305faa23f964f9a435492580db82e809ab75f4273c8dbec85bfdc321c368  bioflow-4.0.0-py3-none-any.whl
a93042b51275c0f7d7fe670cda115f1ca7dd35c9c9b9fd4a7e6b6ad0b4c65ea9  bioflow-4.0.0.tar.gz
```
