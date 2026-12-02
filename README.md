# literature-kg-evidence：证据绑定的文献知识图谱

面向“阅读15｜文献知识图谱构建”。Agent 负责读论文、判断哪句话说了什么；脚本负责取证、核对、对齐、查询和写出结果。图谱里的每个节点、每条边、每个合并决策、每条查询回答，都能回到某篇论文某一段里的一句原话。

## 要解决的问题

本地试验（不带 Skill 的 Agent，以及本 Skill 的早期版本）中观察到三类问题：

1. 一次写出整份 `result.json` 时输出超过单次回复上限，回复被截断，工具调用丢失，没有任何结果文件；
2. 短引由模型凭记忆写出，被省略号截断或与原文不一致，无法逐字核对；
3. 查询回答里出现原文没有的数值，或回答与图谱记录的合并决策不一致。

本 Skill 把“写什么”留给模型，把“引的是不是原话、数字在不在原句里、能不能合并”交给脚本逐条核对，并把大任务拆成每次只写十来行的小步骤。

## 工作方式

```
kg.py start   读入 case 和论文 → 每句一行、行首带引用号的分段原文 → 先存一份诚实的 partial 结果
   ↓
写片段文件（≤12 行，如 E sample: X | has_result | result: PCE 16.85% (X) | A:abs-p1.6）
   ↓
kg.py next    核对已写的行 → 给出下一个分段，或下一步（对齐/冲突/查询 → 查询核对 → 关系复查）
   ↓  循环，直到 DONE
result.json、report.md、graph/、refused_lines.json
```

- **按句引用**：原文每句前有引用号 `[A:s3-p10.2]`。模型只写引用号，不抄原文；脚本取出那一句作为短引，所以短引必然是所引段落的逐字子串。模型自己写了短引时，脚本在原文中定位它，找不到就改引“同段中说到该实体的那一句”，仍找不到就拒收。
- **分段阅读、逐步保存**：论文按约 13 KB 切段，两篇轮流发放；每次 `next` 都重建并保存 `result.json`，任何时候中断，磁盘上都有一份状态如实的结果。
- **时间感知**：`next` 按已用时间和每段耗时决定是否继续发放分段；来不及读的分段记为限制，并留出写查询的时间。
- **步骤有界**：查询核对、关系复查、补充项各只出现一次，之后给出 `DONE`，不会陷入反复修补。

## 实体与关系

| 类型 | 含义 | 是否跨篇合并 |
| --- | --- | --- |
| material、method、metric、task、instrument、concept | 概念 | 可以，需同名（多词）或写明依据 |
| sample、dataset、result、condition、conclusion、researcher | 只属于一篇论文的实例 | 永不 |

关系：`uses`、`applied_to`、`measured_by`、`has_result`、`outperforms`、`compared_with`、`improves`、`reduces`、`causes`、`supports`、`contradicts`、`part_of`、`characterized_by`、`has_condition`；其他关系按原意保留为 snake_case；脚本为“以某指标命名的数值结果”补上 `value_of` 边（结果 → 指标）。每条边带 `conditions`、`attribution`（author / cited / background）、`hedged`、`negated`、`evidence_strength`（explicit / contextual / hedged / weak）；引言里的背景陈述和作者说明的设计意图另有 `statement_type` 标注，以免被读成本文的实测结果。

## 脚本做的核对

| 对象 | 规则 | 不满足时 |
| --- | --- | --- |
| 短引 | 是所引段落的逐字子串，尽量为整句 | 改引或拒收 |
| 实体 | 名称或别名出现在所引句子中；result 名称里的数字都在该句；别名必须是本篇写过的 | 改引到说出它的句子，去掉原文没有的别名，或拒收 |
| 关系 | 两端都在所引段落（或上一段）中被提到；指代已定义对象时并引定义句，强度记为 contextual | 拒收 |
| 方向 | `improves` 的句子不能只有下降的措辞，反之亦然；`outperforms` 的句子要有比较措辞 | 拒收，或降为 `compared_with` |
| 条件 | 条件中的数字和多数词语在本篇原文中 | 并引说明条件的句子，或去掉条件 |
| 引他人工作、引言背景、推测、设计意图 | 由句子措辞和所在章节识别 | 标 weak / hedged，或加 `statement_type` |
| 冲突 | 描述中的数字在所引句子里；两条引用不能是同一句 | 改引、补引或拒收；重复的只记一次 |
| 未报告项 | 说明中的数字在所指段落里 | 去掉该句说明 |
| 查询回答 | 每句中的数字在所引句子里，或可由其中两个数算得 | 该句不进入回答，并记录 |

未被接受的行不进入图谱，数量和原因分类写在 `uncertainty.refused_lines`，逐行清单在 `refused_lines.json`。

## 跨篇对齐

- 多词同名或同缩写的概念按规则合并，记录依据和两篇各一条短引；
- 单个常见词同名（如 crystallinity）不自动合并，列为待定，由 Agent 用 `M same` / `M different` 给出依据；
- 同一缩写在两篇中全称不同、同词不同类型、宽窄不同的术语，记录为“不合并”及原因；
- `M` 行里的名称若还不是节点，脚本到原文中找到说出它的句子作为依据；找不到则拒收这条决策；
- 同一篇里的两个名称指同一对象时，`M same` 把它们并成一个节点并保留别名；
- 合并只表示“概念相同”，样品、条件和数值始终留在各自论文名下。

## 查询

`neighbors`、`relation`、`compare`、`path`、`type`、`shared`、`conflicts`、`search` 八种查询在图上真实执行，返回结果子图（节点、边及其短引）、各篇边数、无法判断的部分和状态（answered / partial / not_reported / undetermined / conflicting / no_result）。Agent 写的回答逐句核对；回答引用的每个位置在 `answer_evidence` 中给出原句；回答所引句子上的关系会并入结果子图。跨篇比较的回答会注明数值不可直接合并。不足 3 个查询时由默认查询补足，此时状态为 partial 并说明原因。

## 输出

`result.json` 先放 `case_id`、`status`、`status_reason`，再按 `output_contract` 的顺序放它要求的每个字段（支持字典、列表、JSON Schema 三种写法，按字段名含义对应到图谱内容；对应不上的字段提示 Agent 写入 `extra.json`），最后是 `verification` 和 `contract_mapping`。另有 `report.md`、`graph/`（graph.json、nodes.csv、edges.csv、graph.graphml、graph.mmd、graph.svg、graph.png）和 `refused_lines.json`。字段说明见 `references/result-fields.md`。

节点和边的编号在多次构建之间保持不变；新增论文或新增片段只追加编号，`change_log` 记录每次构建新增和退役的节点。

## 目录

```
SKILL.md                 Agent 读的说明
scripts/kg.py            start / next / build / check 四个命令（仅用 Python 标准库）
scripts/kg_corpus.py     读入 case 与论文；解析片段行
scripts/kg_graph.py      逐行核对、修复或拒收，跨篇对齐，执行查询
scripts/kg_output.py     写 result.json、report.md 和 graph/
scripts/kg_text.py       文本规范化与措辞线索（推测、引用、否定、升降）
references/manual.md     无法运行 Python 时的手工流程
references/result-fields.md   result.json 各字段说明
references/schema.json   节点、边、合并、不合并、冲突、查询记录的 JSON Schema（graph/graph.json 可直接校验）
references/query-templates.md 查询语法与常用科研问题的查询模板
references/annotation-notes.md 标注经验：实体、关系、跨篇对齐和证据的常见错误与判断方法
references/evaluation.md 同输入对照：基础 Agent 与本 Skill 的客观结果、评审发现和边界
examples/                一个可运行的两篇论文示例及输出节选
```

## 自检

```
python3 scripts/kg.py start --input examples/input --work /tmp/kg-work --out /tmp/kg-out
cp examples/kg/*.txt /tmp/kg-work/kg/
python3 scripts/kg.py build --work /tmp/kg-work
python3 scripts/kg.py check --work /tmp/kg-work --strict
```

`check` 独立于 `build` 重新读取 `result.json`，逐条确认其中的短引是所引段落的子串，并确认 contract 字段齐全。

## 局限

- 只使用输入中提供的文本；图像像素、补充材料和原始数据不在范围内，结果中如实写明。
- 段落号是材料自带的编号，不是 PDF 页码。
- 脚本能确认“这句话在原文里、名称和数字在这句话里”，不能确认关系的语义是否被正确理解；为此留了一次由 Agent 对照短引复查关系的步骤。
- 措辞线索（推测、引他人工作、升降方向）以英文和中文的常见表达为主。
- 常见单词同名的概念是否合并，取决于 Agent 是否给出依据；未给出时保持分开并写明原因。

## 依赖、版本与维护

- 版本 2.5.0（`scripts/kg.py` 中的 `VERSION`，也写入每份 `result.json` 的 `method.version`）。
- 运行只需 Python 3.8 及以上的标准库，无需安装任何包，不联网。
- 可选：有 `pdftotext` 时用它读 PDF 文本层；有 cairosvg、`rsvg-convert`、inkscape 或 ImageMagick 时用它们把 graph.svg 转成 PNG，否则用内置的纯 Python 渲染。缺少它们不影响图谱和 `result.json`。
- 2.3.0 把脚本整理为 5 个平铺文件（行为与 2.2.0 相同），并把两篇中措辞相同的样品、数据集、条件记为“不合并”。2.2.0 起，Agent 写的跨篇合并若是宽窄不同的词（如 enhanced crystallinity 与 crystallinity），或与本篇已有的同名节点矛盾，脚本会拒绝合并并记录原因。
- 维护：源码与历史版本在 `GITHUB_URL.txt` 指向的公开仓库，每个提交版本有对应的 git 标签；问题和改进请在该仓库提 issue。

## 许可

MIT，见 `LICENSE.txt`。`examples/input` 中两篇论文的段落文本来自开放获取文章，DOI 和许可声明记录在 `examples/input/corpus-manifest.json`；示例只用于演示，不是官方案例。
