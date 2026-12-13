---
name: bioflow-naming
description: 规划或检查 BioFlow 项目目录、脚本和成果命名、图件配套路径、分支版本与重名冲突时使用。
---

# 路径清单

先读取模块策略和现有文件名。区分建议、已存在和实际新建。一级目录由用户管理，只在指定模块内部准备子目录。默认布局如下。

| 用途 | 模块下的相对路径示例 |
|---|---|
| 分析脚本 | 1.Script/01.Script-整理样本.R |
| 单图脚本与图件 | 2.Figure/Figure 1. Overview/ 下的 Figure 1. Overview.R、Figure 1. Overview.pdf、Figure 1. Overview.tif |
| 双语图注 | 2.Figure/Figure 1. Overview/Figure 1. Legend.txt |
| 论文表格 | 3.Table/Table 1. Sample summary.xlsx |
| 结果对象 | 4.Result/分支名/结果名_v2.rds |

普通脚本用 编号.Script-主要作用.扩展名。图目录与图、R 脚本共用主名，图注只保留编号和 Legend。表格文件名和结果版本示例可随项目调整。

根目录 Database 在各模块间共享。Genome 放参考和索引，Annotation 放注释，RawData 放原始数据，Metadata 放样本和分组，Reference 放公共参考资源。记录来源和版本，避免重复复制大文件。保护原始数据，不把处理结果混入 Database。

写入前检查路径是否仍在指定模块内、是否已有同名文件、是否被其他分支共享。重命名先列旧路径、新路径及引用影响，未经允许不移动、删除或覆盖。登记时用项目根相对路径。
