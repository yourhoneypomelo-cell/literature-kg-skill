# result.json 字段说明

`result.json` 先放 `case_id`、`status`、`status_reason` 和 `output_contract` 的每个字段（按契约顺序、用原字段名），
再放契约没有覆盖的标准部分。契约字段名按含义映射到下表的部分，映射关系写在 `contract_mapping`；
映射不了的字段值为 `{"value": null, "status": "not_determined"}`，由 Agent 写进 `extra.json` 后再 build。

| 部分 | 内容 |
| --- | --- |
| `status` | success、partial 或 failed；契约列出了自己的状态词时用契约的词 |
| `run_status` | `state`、`reasons`（为什么不是 success）、`limits`、`manual_takeover`（人工接管位置） |
| `sources` | 每篇：`source_id`、`label`、DOI、标题、作者、许可证、文件、哈希（来自 manifest 和材料文件）、`paragraph_ids_in_material`（材料文件里这篇的段落 ID 数，含表格行和图注）、`locator_type` 与说明 |
| `nodes` | `id`（N0001…，不重排）、`type`、`name`、`aliases`、`scope`（concept 或 instance）、`papers`、`degree`、`evidence[]` |
| `edges` | `id`（E0001…）、`subject`、`predicate`、`object` 及名称、`source_id`、`conditions`、`attribution`（author、cited 或 background）、`hedged`、`negated`、`evidence_strength`、`evidence[]`；可能有 `value`（关系涉及的数值结果）、`statement_type`（引言背景或设计意图）、`derived`（脚本按规则补的 `value_of` 边） |
| `alignment` | `policy`、`merged[]`（`node_id`、`names`、`papers`、`basis[]`、`decided_by`、每篇一条证据）、`kept_separate[]`（`a`、`b`、`reason`、`decided_by`、两边的证据、互查词频）、`names_joined_inside_one_paper[]`（同一篇里并成一个节点的两个名称及依据） |
| `conflicts` | 类型、描述、证据（互相不一致的句子）、是否同篇、处置方式（两边都保留） |
| `queries` | `id`、`question`、`kind`、`params`、`status`、`answer`、`answer_source`、`cited_paragraphs`、`answer_evidence[]`（回答所引的每个句子）、`checks`、`result.nodes`、`result.edges`（每条边带第一条短引；全部短引在图谱的边里，`more_quotes_in_graph` 给出其余条数）、`edges_per_paper`、`undetermined`、`notes`；有句子因数字无出处被舍弃时另有 `answer_edits` |
| `uncertainty` | 定位方式说明、`not_reported`（含查过的位置和原句）、`undetermined`、`weaker_evidence`、`conflicts`、`refused_lines`（脚本未接受的候选行的数量和原因分类，均不在图中；逐行清单在 `refused_lines.json`）、`not_available` |
| `change_log` | 每次 build：新增节点的编号范围、退役节点及去向、增删的边数、新加入的论文、构建后的总数；已有 id 不变 |
| `verification` | build 的 9 项核对，每项 `passed` 与计数；`quotes_checked`、`quotes_verbatim`；`citations_re_anchored_by_script` |
| `artifacts` | 输出目录下的文件清单 |
| `method` | Skill 名称与版本、步骤、每篇的抽取来源、未能解析的行 |

`evidence_strength`：`explicit`（作者自述，两端都在同一条连续短引里）、`contextual`（一端或适用条件在另一句里，
两句都作为证据给出；包括用别的说法指代已定义对象的情况）、`hedged`（推测性措辞）、`weak`（转述他人工作，或引言中的背景陈述）。

每条 `evidence` 都是 `{source_id, paragraph_id, quote}`，`quote` 是该段落的逐字子串（通常是整句），可用
`python3 scripts/kg.py check --work /app/work` 独立复核。`verification.citations_re_anchored_by_script` 列出脚本
改正过的条目（引用位置、去掉的别名或条件）；`conflicts` 没有发现冲突时含一条 `kind: "none found"` 的说明，而不是空表。
