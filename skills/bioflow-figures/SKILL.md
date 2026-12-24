---
name: bioflow-figures
description: 在 BioFlow 模块绘图、导出论文 PDF 和 TIFF、编写双语图注或复核图件交付时使用。
---

# 单图交付

核对项目绘图策略、模块、来源分支和已确认数据。沿用整套图件的尺寸、颜色、组序、字体和字号。若只请求调整图件，不重跑上游分析。

每幅图一个目录。以第 2 幅为例，文件都放在 `2.Figure/Figure 2. Overview/`。

- Figure 2. Overview.R 为本图的独立脚本
- Figure 2. Overview.pdf 与 Figure 2. Overview.tif 使用同一绘图对象和物理尺寸
- Figure 2. Legend.txt 单独存放中英文图注

每次绘图或修订完成后，从同一绘图对象另存 PNG 预览图，在对话中逐幅直接展示，例如 `![图 2](/项目/图2.png)`。在图下附上本次导出的 PDF、SVG 等矢量文件的可点击本地链接，例如 `[PDF](/项目/图2.pdf)`。使用实际绝对路径，空格写成 `%20`。交付前核对预览和链接指向同一版本，缺失的文件说明原因。

默认 TIFF 为 300 DPI，所有文字用 Arial，最终尺寸下字号至少 6 pt。保留图主体和必要图例，不添加图内标题或冗余注释。字体不可用时报告实际情况，不把替代字体标作 Arial。

英文图注以 `Figure 2. ` 开头，中文以 `图2. ` 开头。按面板顺序描述对象、编码和已核实的统计方法、缩写、误差线及样本量。两个版本逐项对应，不补造显著性或结论。

交付前核对四件套、文件可打开、裁切、字体、字号、分辨率和面板对应关系。已登记产物可用 bioflow validate --run 运行ID --deep 辅助检查。清楚区分自动检查、人工检查和未验证项。

## 修图与版本回收

同一幅图沿用同一分析节点，每次修订登记新运行。每版使用独立子目录或文件名，先保留旧文件。共享绘图数据按既有成果 ID 登记为输入。完成运行时把 PNG、PDF、SVG 和 TIFF 标为 `figure`，把本版独占的绘图表标为 `table`。把绘图参数及用户要求的修改记录在本次运行中。

在允许写入的 BioFlow 项目中，预览图核对无误后运行 `bioflow version add RUN_ID --reason "本次改动"`。只把本图的可核验输出纳入组，必要时重复使用 `--file 相对路径`。超限、未核实和受保护的文件留在原位并向用户说明。已有版本可用 `bioflow version list` 查询。使用项目自带程序时将命令中的 `bioflow` 换成 `python BioFlow`。

向用户展示新图及链接，列明旧版拟回收文件、共享保留项和冲突。用户要替换时用 `bioflow version switch RUN_ID` 预览，要仅找回旧文件时用 `bioflow version restore RUN_ID`。用同参数加 `--prepare` 生成计划，核对范围，获得用户明确确认后才用 `bioflow plan apply PLAN_ID --digest DIGEST`。检查返回状态，部分完成或中断时先用 `bioflow recover` 检查。不得直接移动回收站文件、自动清空或修改科学确认状态。
