---
name: literature-kg-evidence
description: Use for 文献知识图谱构建 (literature knowledge graph) cases. Builds an evidence-bound graph from the papers in /input and writes /app/output/result.json with every output_contract field. Every entity and relation cites source_id, paragraph_id and a verbatim quote checked by script; cross-paper merges and non-merges are logged with a basis; at least 3 queries run with evidence. Covers entity and relation extraction, alias alignment, source binding, graph queries, incremental update.
---

# 文献知识图谱构建（证据绑定）

你读论文、写短行；脚本取原句作逐字短引、核对、对齐、查询，并写出 `result.json`、报告和图谱文件。

## 流程

`KG` = `python3 <本文件所在目录>/scripts/kg.py`（没有 python3 就用 python）。

1. `KG start --input /input --work /app/work --out /app/output`：给出论文标签、contract 字段和第一个分段的原文（每句前有引用号，如 `[A:abs-p1.3]`）。
2. 按输出最后的 `NOW` 写片段文件（最多 14 行），然后 `KG next --work /app/work`。
3. 一直照 `next` 最后的 `NOW` 去做，直到出现 `DONE`；之后用两三句话说明状态、数量和限制。不要读 `scripts/` 源码。

## 行格式（字段用 ` | ` 分隔）

```
E 类型: 主语 | 关系 | 类型: 宾语 | 引用号 | 适用条件
N 类型 | 名称 | 别名;别名 | 引用号
M same|different | 一篇中的名称 | 另一篇中的名称 | 依据
C 不一致之处 | 引用号 | 引用号
X A 或 * | 原文没有报告的内容 | 查过的位置
Q 问题 | 查询 | 回答，引用写成 (A:abs-p1.3) | 状态
```

例：`E sample: PEAI device | outperforms | sample: control device | A:s3-p10.2 | PCE`

- 类型：material method metric task result conclusion sample dataset condition instrument researcher concept。干预（药物、疫苗、处理）是 material 或 method。
- 关系：uses applied_to measured_by has_result outperforms compared_with improves reduces causes supports contradicts part_of characterized_by has_condition，或照原文写成 snake_case。
- 查询：`neighbors 实体`、`relation 关系 [of 实体]`、`compare 指标`、`path a -> b`、`type 类型`、`shared`、`conflicts`、`search 词`。

## 规则

- 准确比数量重要。引用号指向说出这件事的那一句：两端都在句中，关系和方向与原句一致。
- 主语写原句真正在说的东西；“把 X 加入 Y 后 Y 的性质提高”的主语是加了 X 的 Y。
- 每篇第一个分段先写研究骨架：研究对象、处理或暴露、对照、主要指标、设计或条件。
- 每篇约 15–35 条关系，包括方法、仪器、数据集和表格里的关键数值；同一对象只用一个具体名称。
- 原句说不显著，不写成 improves/reduces/outperforms；引用他人工作加 `| cited`，推测加 `| hedged`，否定加 `| negated`。
- 样品、队列、数据集、条件、结果只属本篇，永不跨篇合并；同一篇的两个组别也不合并。概念合并要有依据。
- 数字只写所引句子里的；不一致的两句用 C 行，都保留；原文没有的用 X 行，不要猜。
- 段落号是材料自带编号，不是 PDF 页码；根 DOI、标题、作者只属第一篇。

## 异常

输入缺失或无正文时 `start` 会说明并写 failed 结果；被舍弃的行不用重写；时间将尽时 `next` 会提示收尾；无法运行 Python 时按 `references/manual.md` 手写结果。字段说明见 `references/result-fields.md`，示例见 `examples/`。
