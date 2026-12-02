---
name: literature-kg-evidence
description: Use for 文献知识图谱构建 (literature knowledge graph) cases. Builds an evidence-bound graph from the papers in /input and writes /app/output/result.json with every output_contract field. Every entity and relation cites source_id, paragraph_id and a verbatim quote checked by script; cross-paper merges and non-merges are logged with a basis; at least 3 queries run with evidence. Covers entity and relation extraction, alias alignment, source binding, graph queries, incremental update.
---

# 文献知识图谱构建（证据绑定）

你读论文，用很短的行写出实体和关系，并指出是哪一句说的；脚本取出那一句作为逐字短引，核对名称和数字，拒收没有证据的行，然后做跨篇对齐、执行查询，写出含 output_contract 全部字段的 `result.json`、报告和图谱文件。

## 流程（每次回复只做一小步）

`KG` = `python3 <本文件所在目录>/scripts/kg.py`（没有 python3 就用 python）。目录以任务提示为准，默认 `/input`、`/app/work`、`/app/output`。

1. `KG start --input /input --work /app/work --out /app/output`
   输出 case_id、论文标签（A、B…）、contract 字段、行格式，以及**第一个分段的原文**：一句一行，行首是这句话的引用号，如 `[A:abs-p1.3]`。此时已保存一份诚实的 partial `result.json`。
2. 按输出最后的 `NOW` 写片段文件（如 `/app/work/kg/A-1.txt`），**最多 14 行**，以 E 行为主，只写这一段里原句明确说出的主要关系：所引的那一句里要有行上写的两个名称（或其数值），并且说的就是这个关系和方向。宁可少写几行确有把握的，也不写拿不准的。直接写文件，不要在思考里先打草稿。
3. 运行 `KG next --work /app/work`（可以和写文件放在同一次回复里）。它核对已写的行，报告原文不支持而被舍弃的行，并给出下一个分段的原文或下一步。被舍弃的行不用重写，接着往下做。
4. 重复 2–3。分段读完后，`next` 会要求写 `/app/work/kg/queries.txt`（对齐、冲突、未报告项、查询），之后各给一次机会改正查询和复查关系。
5. 一直照 `next` 最后的 `NOW` 去做，**直到它显示 `DONE` 才结束**：查询阶段完成前状态是 partial，中途停下会缺少对齐、冲突和查询。看到 `DONE` 后不再运行别的命令，用两三句话说明状态、数量和限制。

不要读 `scripts/` 下的源码，也不必自己再核对 `result.json`，需要的规则都在本页。论文全文在 `/app/work/papers/A.txt` 等文件里，可用于搜索。

## 行格式（字段用 ` | ` 分隔）

```
E 类型: 主语 | 关系 | 类型: 宾语 | 引用号 | 适用条件
N 类型 | 名称 | 别名;别名 | 引用号
M same|different | 一篇中的名称 | 另一篇中的名称 | 依据
C 冲突或不一致之处 | 引用号 | 引用号
X A 或 * | 任务需要但原文没有报告的内容 | 查过的位置
Q 问题 | 查询 | 回答，引用写成 (A:abs-p1.3) | 状态
```

```
E sample: PEAI–IPA device | has_result | result: PCE 21.92% (PEAI–IPA device) | A:s3-p10.2 | forward scan
E sample: PEAI–IPA device | outperforms | sample: control device | A:s3-p10.2 | PCE
E material: phenethylammonium iodide (PEAI) | reduces | metric: trap density | A:s3-p6.1
N instrument | X-ray diffraction | XRD | A:s2-p4.1
M different | PEAI | n-PEABr | iodide and bromide salts are different compounds
C storage test is called operational stability in the abstract but is dark storage in the results | A:abs-p1.5 | A:s3-p13.1
X B | MPP tracking stability | B reports light soaking at fixed voltage only (B:s3-p2.4)
Q Which treatment gives the highest PCE in each paper? | compare power conversion efficiency | A: PEAI–IPA device, 21.92% (A:s3-p10.2); B: 2P-1G, 25.11% (B:s3-p1.6). Different devices and conditions, not pooled.
```

- 一条 E 行同时声明两端和关系；写过的实体再出现时只写名称即可。`名称 (缩写)` 会自动记下缩写。
- 类型：material method metric task result conclusion sample dataset condition instrument researcher concept。药物、疫苗、处理等干预写成 material 或 method；sample 只用于具体的样品、器件、受试组或人群。
- 关系：uses applied_to measured_by has_result outperforms compared_with improves reduces causes supports contradicts part_of characterized_by has_condition；其他关系用原文的说法写成 snake_case（原文说 higher，就写 higher_in，不要换成 enriched_in）。方向为主语 → 宾语，outperforms 的主语是更好的一方；improves、reduces 的宾语是指标或性质，不是数值。
- 查询：`neighbors 实体`、`relation 关系,关系 [of 实体]`、`compare 实体或指标`、`path a -> b`、`type 类型`、`shared`、`conflicts`、`search 词`。
- 状态：answered partial not_reported undetermined conflicting（不写则由脚本判定）。

## 规则

- 准确比数量重要：一条方向或对象写错的关系比少写一条更糟。引用号指向**说出这件事的那一句**：句子里要同时出现两端（名称、别名或数值）并表达这个关系及其方向；主语写这句话真正在说的那个东西（是材料就写材料，不要写成用了它的器件；“把 X 加入 Y 后，Y 的某性质提高”的主语是加了 X 的 Y，如 SnO2/phosphorene，不是 X 本身）。只是同段共现、或要靠推断才成立的，不写。
- 名称用论文自己的写法，同一对象全篇只用一个名称（`next` 会列出本篇已用的名称，沿用它们）；不同的对照组、样品、器件分别命名（如 control film 与 control device），不要都叫 control。原句用别的说法指代已写过的对象时（如 the untreated film），仍用已有的名称，脚本会把两句都引上。result 的名称写“指标 数值 (对象)”，名称里的每个数字都要在那一句里。
- 具体的样品、器件、队列、数据集、数值结果、实验条件写成 sample、dataset、result、condition：它们只属于本篇，永不跨篇合并。材料、方法、指标、任务、仪器是概念，同名时脚本自动合并并记录依据。
- 跨篇合并要有依据：多词的同名术语脚本自动合并并记录依据；单个常见词（如 bandgap、stability）同名时不自动合并，由你用 `M same`（写明依据）或 `M different`（写明区别）决定。`M same` 也用于写法不同的同一概念，以及同一篇里指同一对象的两个名称（脚本并成一个节点）。M 行里写节点名称或论文原词；还不是节点的名称，脚本会到原文里找。不要强行合并，也不要把两篇的数值或条件合成一个结论。
- 引用他人工作的句子在行尾加 `| cited`，推测性措辞加 `| hedged`，否定结论加 `| negated`（常见标记脚本也会自动识别）。
- 适用条件只写论文里写明的；脚本在本篇找不到这个条件时会把它去掉。
- 原文没写的内容用 `X` 行记录并写明查过哪里，不要猜；同一篇内或两篇之间说法不一致的地方用 `C` 行记录，引用互相不一致的那两句，两边都保留。
- 根 DOI、标题、作者只属于第一篇论文；同一篇的多种文件格式只算一篇；段落号是材料自带的编号，不是 PDF 页码。
- 查询的问题和回答用中文写（任务和评审都用中文）；实体名、数字和单位照原文写，引用号照常写在括号里。X 行和 C 行的说明也用中文。
- 查询要对应任务要求；任务没有列出问题时，自己设计至少 3 个：各篇关键结果及条件、跨篇共享与不得合并的概念、比较或因果关系。回答只说所引句子说了的内容：每个数字都要在所引的句子里（或由其中两个数算得）；找不到出处的句子脚本会从回答中删去并记录。跨篇并列数值时写明不可直接比较。
- 覆盖每篇的关键结果、比较、所用方法、仪器、数据集（含登记号）和条件（每篇约 15–35 条关系），让每个重要实体至少连着一条边。主名称用论文对该对象的具体称呼，不用 the individual、the sample 这类泛称。查询回答里说两篇“共享”的概念，图中必须有对应的合并记录。表格行里的关键数值也写成 result（一个样品、一个指标一条），连到对应的样品。原句说差异不显著（如 P>0.05、no significant difference）时，不要写成 improves、reduces 或 outperforms；用 compared_with，或在 X 行里记为未见显著差异。

## next 和 build 做的核对

每条短引是所引段落的逐字子串（整句）；节点和边都带 source_id、paragraph_id、短引；边只引自己那篇；没有悬空或自环的边；实例不跨篇合并；result 名称、适用条件、冲突描述和查询回答中的数字都在所引句子里；每个合并有依据和两篇各一条短引；至少 3 个查询返回证据，回答所引的句子逐条列在 `answer_evidence`；contract 字段齐全。结果写在 `result.json` 的 `verification`，状态由这些核对决定。

## 异常处理

| 情况 | 处理 |
| --- | --- |
| start 报告 `NO PAPER TEXT` 或输入缺失 | 自己读输入目录确认；确实没有正文就结束，`result.json` 已是 failed 并写明原因 |
| `LEFT OUT`（行被舍弃） | 原文不支持这一行，它不进入图谱，连同原因记在 `refused_lines.json`；不用重写，后面的行按所引句子的写法命名 |
| `QUERY CHECK` | 只改一次：引用含有该数字的句子，删去论文没说的内容，或把状态改为 partial、not_reported |
| `UNMAPPED` 的 contract 字段 | 把值写进 `/app/work/extra.json`：`{"字段名": 值}`，再运行 next |
| 查询 `no_result` | 表示图中没有证据，不是否定结论；补上相应的 E 行，或把问题记为 not_reported |
| 时间或请求将尽 | `next` 会跳过剩余分段并提示收尾；未完成的部分已写入 status 和 uncertainty |
| 无法运行 Python | 按 `references/manual.md` 手写 `result.json`，证据要求相同 |

## 输出

`/app/output/result.json`（case_id、status、contract 全部字段、sources、节点与边、alignment、conflicts、queries、uncertainty、change_log、verification）、`report.md`、`graph/`（graph.json、nodes.csv、edges.csv、graph.graphml、graph.mmd、graph.svg、graph.png）。字段说明见 `references/result-fields.md`，完整示例见 `examples/`。
