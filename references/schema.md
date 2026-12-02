# 分片记录格式（kgcheck.py build 读取）

`/app/work/parts/` 下的每个 `.json` 文件是一个对象，可以含下列任意键；文件按名称顺序读取。`paper` 可写 source_id（如 `paper-A`）或标签（`A`）。`paragraph_id` 写论文文本里方括号中的编号。

## 节点 `nodes`

```json
{"id": "A-n3", "type": "material", "name": "potassium thiocyanate", "aliases": ["KSCN"],
 "paper": "paper-A", "paragraph_id": "abs-p1", "quote": "一句原文，逐字复制"}
```

同一篇中类型和名称相同的节点会并成一个；同一个 id 用在两篇论文或两个名称上是缺陷。

## 边 `edges`

```json
{"id": "A-e1", "subject": "A-n4", "predicate": "outperforms", "object": "A-n5",
 "paper": "paper-A", "paragraph_id": "s3.3-p7", "quote": "一句原文",
 "conditions": "论文写明的条件", "attribution": "author | cited | background",
 "certainty": "stated | hedged | negated"}
```

`subject`、`object` 写节点 id（也可写本篇唯一的节点名称）。未写 `attribution` 时，句中有 `[12]`、et al. 记为 cited，引言段落记为 background。证据强度：cited 或 background 为 weak，hedged 为 moderate，其余为 strong。

## 对齐 `alignment.json`

```json
{"merges": [{"nodes": ["A-n8", "B-n7"], "basis": "两篇指同一个指标的理由"}],
 "kept_apart": [{"nodes": ["A-n13", "B-n12"], "kind": "broader term", "reason": "不合并的理由"}]}
```

`merges` 只用于概念；保留第一个 id，结果中给出两篇各一条短引。可加 `quotes`（与节点相同的 paper、paragraph_id、quote）作为额外依据。`kept_apart` 的 `nodes` 也可以写名称。

## 发现 `findings.json`

```json
{"conflicts": [{"id": "C1", "description": "哪里不一致",
                "sides": [{"paper": "paper-B", "paragraph_id": "abs-p1", "quote": "..."},
                          {"paper": "paper-B", "paragraph_id": "s3-p11", "quote": "..."}]}],
 "not_reported": [{"paper": "paper-B", "item": "未报告的内容", "where_looked": "查过的段落"}],
 "queries": [{"id": "Q1", "question": "...", "answer": "...", "nodes": ["A-n6"], "edges": ["A-e3"],
              "status": "answered | partial | not_reported | undetermined | conflicting",
              "undetermined": "无法确定的部分", "evidence": []}],
 "extra": {"某个 contract 字段": "脚本对应不上时由 Agent 填写的值"}}
```

查询的结果子图由脚本生成：所列节点、所列边的两端，以及这些节点之间的全部边。回答中的数字（论文 id、段落号、图表号和一位整数除外）必须出现在这些节点和边所引的句子里。

## 输出

`result.json` 依次为 `case_id`、`status`、`status_reason`、`overview`、output_contract 的每个字段，再补上 contract 没有覆盖的 `run_status`、`sources`、`knowledge_graph`、`alignment`、`conflicts`、`queries`、`uncertainty`、`change_log`、`verification`，最后是 `contract_mapping`。同目录另有 `graph.json`、`nodes.csv`、`edges.csv`、`report.md`。
