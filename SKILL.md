---
name: literature-kg-lean
description: Use for 文献知识图谱构建 (literature knowledge graph) cases with papers in /input. The agent extracts an evidence-bound graph in small JSON part files; scripts/kgcheck.py verifies sha256, quotes byte-exactly, ids, numbers, comparison direction and arms, and writes /app/output/result.json with every output_contract field, graph.json, nodes.csv, edges.csv and report.md, plus a numbered defect list.
---

# 文献知识图谱构建（精简版）

你负责读论文、抽取节点和关系；脚本负责核对原文短引、合并分片、对齐 output_contract。

`KG` = `python3 <本文件所在目录>/scripts/kgcheck.py`（没有 python3 就用 python）。目录默认 `/input`、`/app/work`、`/app/output`，以任务提示为准。

## 流程（必须按顺序，每步回复要短）

0. 读 `/input/case.json`、`/input/task.md`、`/input/corpus-manifest.json`，然后运行
   `KG inventory --input /input --work /app/work --out /app/output`
   它核对每个文件的 sha256，把每篇论文写成 `/app/work/papers/<source_id>.txt`（每段前有 `[paragraph_id]`），说明出版社 XML 是同一篇论文、`material.json` 只是汇总索引，列出 contract 字段，并先写一份如实的 partial `result.json`。
1. 逐篇抽取。先写研究骨架：研究或制备了什么、处理或暴露、对照、测量的结果指标、设计或场景；再写关键结果（数值和条件）、比较、方法、材料。写成小文件 `/app/work/parts/<paper>-<n>.json`，每个文件最多约 25 条记录，不要一次写长回复。
   - 节点：`{"id", "type", "name", "aliases", "paper", "paragraph_id", "quote"}`
   - 边：`{"id", "subject", "predicate", "object", "paper", "paragraph_id", "quote", "conditions", "attribution", "certainty"}`
   - `quote` 从该段的一句话里逐字复制；`subject`、`object` 写节点 id。id 全局唯一，如 `A-n3`、`B-e7`。
2. 写 `/app/work/parts/alignment.json`：`merges`（只合并概念，写 `basis`，两篇各有一个节点）和 `kept_apart`（外观相似、措辞相同的样品、队列、不同论文的条件、同一篇的两个组，写 `reason`）。
3. 写 `/app/work/parts/findings.json`：`conflicts`（真正的不一致，两句原文都给出）、`not_reported`（写明查过哪里）、至少 3 个 `queries`（问题、回答、所用节点和边的 id、状态）。contract 里脚本对应不上的字段写在 `extra` 里。
4. 运行 `KG build --work /app/work --out /app/output`。它合并分片，写出 `result.json`（case_id、status、开头的 overview、contract 全部字段）、`graph.json`、`nodes.csv`、`edges.csv`、`report.md`，并打印编号的缺陷清单。没有缺陷才是 success，否则是 partial 并写明原因和限制。
5. 按清单改一次分片文件，再运行一次 build，然后停止，用两行话说明状态和数量。

预算：64 次请求、900 秒、每次回复 16384 token。尽早写分片，每写两个分片就 build 一次，随时都有可保存的结果。

## 规则

- 准确比数量重要：方向或对象写错的一条关系比少写一条更糟。
- 每个对象只用一个名称；同一对象再次出现时沿用已有 id。
- 主语是这句话真正在说的东西；把组分加入主体后的性质变化，主语是组合物（如 SnO2/phosphorene composite），不是组分本身。
- 引用他人工作的句子 `attribution` 写 `cited`，引言背景写 `background`；推测性措辞 `certainty` 写 `hedged`，否定写 `negated`。
- 不显著不是改善：原句说无显著差异时不要写 improves、reduces、outperforms，用 compared_with 或写入 not_reported。
- 比较边：`X higher_in A` 的 A 是 than 之前的一组；`A outperforms B` 的 A 是 than 之前、更好的一方。
- 样品、器件、队列、数值结果、实验条件（type 为 sample、result、dataset、condition 等）永不跨篇合并；同一篇的对照组和处理组不能互为别名，也不能合并。
- 数字只来自所引的那一句：result 的名称和查询回答里的每个数字都要在所引句子里。
- 位置是组织方的 paragraph_id，不是 PDF 页码。
- 根 DOI、标题、作者只属于第一篇论文。

## build 报告的缺陷

短引不是该段的逐字子串（附最接近的原句）；边或查询指向不存在的节点；result 名称或回答中的数字不在所引句子；比较边与 than 的两侧相反；同一篇的两个组被合并或写成别名；实例跨篇合并；合并缺 basis、不合并缺 reason；冲突缺一侧原文；contract 字段没有内容；查询少于 3 个。空白、大小写、破折号或引号不同的短引，以及只是段落号写错的短引，脚本会改成原文字符并记录在 change_record，不算缺陷。

## 异常处理

| 情况 | 处理 |
| --- | --- |
| inventory 显示 ERROR（文件缺失、sha256 不符、没有段落） | 如实写入 not_reported 和限制，继续处理其余论文；没有任何正文时 status 为 unable_to_determine |
| JSON 分片写错 | build 报告文件名和出错位置，改正即可 |
| 查询在图中找不到证据 | status 写 not_reported 或 undetermined，不凭记忆回答 |
| 时间或请求将尽 | 立即 build；未完成部分会写在 status_reason 和 uncertainty |

记录格式见 `references/schema.md`，标注经验见 `references/annotation-notes.md`。
