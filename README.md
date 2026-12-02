# literature-kg-lean：精简版文献知识图谱 Skill

版本 3.0.0。面向“阅读15｜文献知识图谱构建”。Agent 按固定流程从两篇或多篇论文中抽取节点和关系，写成小的 JSON 分片；一个脚本 `scripts/kgcheck.py` 做模型做不可靠的事：核对输入哈希、逐字核对短引、合并分片、检查方向和对齐、按 output_contract 写出结果。

## 流程

1. `kgcheck.py inventory --input /input --work /app/work --out /app/output`：核对 sha256，写出每篇论文的段落文本 `papers/<source_id>.txt`，说明出版社 XML 与汇总索引，列出 contract 字段，先写一份 partial `result.json`。
2. Agent 写 `parts/<paper>-<n>.json`（节点、边）、`parts/alignment.json`（合并与不合并）、`parts/findings.json`（冲突、未报告、至少 3 个查询、`extra`）。
3. `kgcheck.py build --work /app/work --out /app/output`：写出 `result.json`、`graph.json`、`nodes.csv`、`edges.csv`、`report.md`，打印编号的缺陷清单；改一次后再 build。

## 类型

节点类型：material、method、metric、task、instrument、concept（概念，可跨篇合并，需写依据）；sample、result、dataset、condition、conclusion、cohort、group、device（实例，只属于一篇）。关系用 snake_case，如 uses、applied_to、has_result、value_of、outperforms、compared_with、improves、reduces、characterized_by、higher_in、*_than。记录格式见 `references/schema.md`。

## 核对

| 检查 | 不满足时 |
| --- | --- |
| 短引是所引段落的逐字子串 | 缺陷，附最接近的原句；只差空白、大小写、破折号、引号或段落号时自动改为原文并记录 |
| 边、合并、查询引用的节点存在且属于该篇 | 缺陷 |
| result 名称和查询回答中的数字在所引句子里 | 缺陷 |
| `*_in` 关系的宾语不在 than 之后；`outperforms`、`*_than` 的主语不在 than 之后 | 缺陷 |
| 同一篇的对照组与处理组（或比较句的两侧）不互为别名、不合并 | 缺陷 |
| 实例类型不跨篇合并；合并有 basis，不合并有 reason；冲突有两侧原文 | 缺陷 |
| contract 字段都有内容；至少 3 个查询 | 缺陷 |

没有缺陷时 status 为 success，否则为 partial，并在 `status_reason`、`run_status`、`uncertainty` 中写明原因与限制。contract 字段名按含义对应到结果的各部分（字典、列表、JSON Schema 三种写法都支持），对应关系写在 `contract_mapping`。

## 依赖

Python 3.8 及以上的标准库，不需要安装任何包，不联网。

## 局限

- 只读 JSON 段落文件；出版社 XML 只读取 DOI、标题、作者；PDF、Markdown 等格式会被列出但不解析。
- 位置是组织方段落 ID，不是 PDF 页码；图像像素、补充材料、原始数据不在范围内。
- 脚本核对原文、编号、数字、than 方向和组别，不能判断每条关系的语义是否被正确理解。
- 查询的结果子图是 Agent 列出的节点和边以及它们之间的边，不是自动推理。

## 维护

源码与历史版本在 `GITHUB_URL.txt` 指向的公开仓库（提交时添加）；问题请在该仓库提 issue。许可：MIT，见 `LICENSE.txt`。
