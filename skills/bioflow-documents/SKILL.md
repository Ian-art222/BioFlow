---
name: bioflow-documents
description: 核对或按明确请求起草 BioFlow 的 Project_Progress.txt、Project_Parameters.txt、模块历史和参数变更记录。
---

# 正式文档与证据

先读项目根目录现有文档和对应 Database/Project_Progress_example.txt 或 Database/Project_Parameters_example.txt。样例只规定格式，项目数据、结论和路径均从实际证据获取。模板缺失或结构不兼容时说明差异，未经用户选择不自动套用内置模板。

## 进度

只有用户明确要求更新时才准备变更。沿用模板字段和表格，保留两个一级章节，不设全局更新时间。

- 进度模块速览按模块列出分析内容、状态、最近更新、主要结果。五列 Markdown 表的 summary_line 传完整一行，第一格严格匹配模块。仅改速览时不传 section_lines。仅追加历史时使用 `--append` 和 `--line`，先确认已有唯一的模块标题。默认传入 section_lines 会替换模块正文，须保留原历史和其他有效字段。
- 模块分析记录同步维护当前状态、历史更新记录、分析内容、分析方法、主要结果、关键决策及说明、当前有效文件。仅修改涉及的模块，保留历史。只为实际进展、确认的决策、结果或正式文件变化追加贡献。区分对话日期和执行日期，未知写“日期未单独记录”。
- 区分初步、候选、正式结果和客观限制。只列正式对象与主要入口，不写计划、优先级、待办、完整命令、逐文件日志或重复参数。查看 progress inspect，用 progress preview 审阅差异，只有明确授权和相应计划才能通过 CLI 应用。检查点不自动转成正式记录。

## 参数

按模板分类和模块维护操作系统、环境、软件包版本、参考及数据库版本、数据版本、样本范围、用途、统计方法、阈值和实际关键参数。以正式脚本、真实运行环境和已确认配置为依据。未确认写“未记录”或“待核实”。保留变更日期、模块、参数名和新旧值，不写聊天、进度、结论或待办。

先用 `bioflow params inspect` 核对模板和已登记模块的标题匹配行。用 params list 核对事实，必要时用 params record 记录变更事件。事件不会自动改写正式参数文件。已有正式参数文件和独立模板时，用 `bioflow params preview --module "模块名" --section "完整模块正文"` 预览。只追加变更记录时传 `--append`。替换时必须保留必要历史。模块名或模块相对路径标题需唯一匹配。进度与参数的模块标题默认二级，可分别配置 progress_module_level 和 parameters_module_level 为 3。正文禁止同级或更高层标题。确认差异后可用 --prepare 生成计划，由用户审阅并通过 CLI plan apply 应用。结构不匹配时交付差异草案，说明尚未落盘。

完整 MCP 可以用 `inspect_documents` 只读核对两份文档，用 `preview_progress` 或 `preview_parameters` 查看差异，追加时指定 `append=true`。MCP 预览不会生成计划或写入文档。
