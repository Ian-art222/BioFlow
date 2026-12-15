# 参与 BioFlow 开发

请先读 AGENTS.md 与[已知限制](docs/LIMITATIONS.md)。使用 Linux 和 Python 3.11 或 3.12，在独立虚拟环境安装开发依赖。所有测试只使用临时项目与合成数据。运行 `python -m pytest` 和 `python -m ruff check src tests scripts examples`。浏览器用例仅可在服务、浏览器、驱动、解析器及所有子进程都受系统级隔离的环境运行。

公开仓库包含产品、安装校验与公开回归用例。另行保管的组织者评测集、生成器、内部账本和原始日志不随公开代码分发。请勿提交科研数据、私人路径、凭据或评测答案。变更涉及数据保护时请附上原始失败与合成回归步骤。
