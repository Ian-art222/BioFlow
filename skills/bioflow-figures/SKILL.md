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

默认 TIFF 为 300 DPI，所有文字用 Arial，最终尺寸下字号至少 6 pt。保留图主体和必要图例，不添加图内标题或冗余注释。字体不可用时报告实际情况，不把替代字体标作 Arial。

英文图注以 `Figure 2. ` 开头，中文以 `图2. ` 开头。按面板顺序描述对象、编码和已核实的统计方法、缩写、误差线及样本量。两个版本逐项对应，不补造显著性或结论。

交付前核对四件套、文件可打开、裁切、字体、字号、分辨率和面板对应关系。已登记产物可用 bioflow validate --run 运行ID --deep 辅助检查。清楚区分自动检查、人工检查和未验证项。
