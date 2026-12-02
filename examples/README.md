# 示例（仅为演示，不是正式案例结果）

最小调用流程，输入可用任意符合题目格式的目录（含 case.json、corpus-manifest.json 和每篇论文的 JSON 段落文件）：

```
python3 scripts/kgcheck.py inventory --input <输入目录> --work /tmp/kg-work --out /tmp/kg-out
# 写 /tmp/kg-work/parts/paper-A-1.json，例如：
# {"nodes": [{"id": "A-n1", "type": "material", "name": "potassium chloride", "aliases": ["KCl"],
#             "paper": "paper-A", "paragraph_id": "abs-p1", "quote": "<该段中的一句原文>"}],
#  "edges": []}
python3 scripts/kgcheck.py build --work /tmp/kg-work --out /tmp/kg-out
```

示意输出（示例）：

```
kgcheck build 1 for <case_id>: 2 papers, 1 nodes, 0 edges, 0 merged, 0 kept apart, 0 conflicts, 0 queries
quotes: 1 of 1 verbatim; repairs: 0
DEFECTS (1) - fix each one in the part file named, then run build again:
  1. [queries] findings.json: 0 queries; write at least 3 ... (expected until findings.json is written)
```

`/tmp/kg-out/result.json` 此时为 partial，`status_reason` 写明缺少的部分。记录格式见 `../references/schema.md`。
