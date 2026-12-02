# 示例

本目录是一个可以直接运行的小例子，只用于演示，不是官方案例，也不是参考答案。

| 路径 | 内容 |
| --- | --- |
| `input/` | 一个案例的输入：`task.md`、`case.json`、`corpus-manifest.json` 和两篇开放获取论文的段落文本（带段落号） |
| `kg/A-1.txt`、`kg/B-1.txt` | Agent 读完论文后写的片段行（实体和关系）。其中有两行是故意写错的，用来演示脚本拒收：一个原文没有的材料，一个不在所引句子里的数值 |
| `kg/queries.txt` | 对齐（M）、冲突（C）、未报告（X）和查询（Q）行 |
| `expected-result-excerpt.json` | 用上述文件构建出的 `result.json` 的节选（每个部分只留一项） |

运行：

```
python3 scripts/kg.py start --input examples/input --work /tmp/kg-work --out /tmp/kg-out
cp examples/kg/*.txt /tmp/kg-work/kg/
python3 scripts/kg.py build --work /tmp/kg-work
python3 scripts/kg.py check --work /tmp/kg-work --strict
```

预期：`BUILD` 行显示 status success、37 个节点、30 条边、4 个查询；`LINES` 行显示 2 行被拒收；`SELF-CHECK 9 of 9 passed`；`check` 输出 `CHECK passed`。`/tmp/kg-out` 下有 `result.json`、`report.md`、`refused_lines.json` 和 `graph/`。

正式运行时不需要复制片段文件：按 `SKILL.md` 的流程，由 `kg.py next` 逐段给出原文，Agent 逐段写片段。
