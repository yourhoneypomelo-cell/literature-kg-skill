# 查询模板

在 `queries.txt` 里每行写一条 `Q 问题 | 查询 | 回答 | 状态`。查询部分由脚本在图上执行，返回结果子图（节点、边及每条边的原文短引）；回答由 Agent 写、脚本逐句核对数字和引用号。下表的模板可直接替换实体名后使用，也可用于其他论文批次。

## 查询语法

| 查询 | 返回 | 例 |
| --- | --- | --- |
| `neighbors 实体` | 与该实体直接相连的边，按论文分组 | `neighbors SnO2/phosphorene` |
| `relation 关系[,关系] [of 实体]` | 指定关系类型的边，可限定一端 | `relation improves,reduces of KSCN/KCl` |
| `compare 实体或指标` | 各篇中该指标或实体的结果与比较边，按论文分开 | `compare power conversion efficiency` |
| `path a -> b` | 两个实体之间的最短关系路径 | `path phosphorene -> PCE` |
| `type 类型` | 某类型的全部节点 | `type method` |
| `shared` | 跨篇合并的概念及不合并的候选对 | `shared` |
| `conflicts` | 篇内或篇间不一致的陈述，双方原句 | `conflicts` |
| `search 词` | 名称、别名或短引中含该词的节点与边 | `search hysteresis` |

## 常用科研问题

| 问题 | 查询 | 回答要点 |
| --- | --- | --- |
| 每篇的关键结果及其条件是什么？ | `relation has_result` | 每篇分开写，数值带对象和条件；跨篇并列时注明不可直接比较 |
| 处理组相对对照组改善了哪些指标？ | `relation improves,reduces,outperforms` | 方向以原句为准；原句说不显著的不写成改善 |
| 两篇共用哪些概念，哪些同名但不能合并？ | `shared` | 合并写依据；同名样品、条件、数据集写明为何不同 |
| 某材料或方法在各篇中起什么作用？ | `neighbors 实体` | 分篇列出关系和短引 |
| 某指标在两篇中的数值？ | `compare 指标` | 只列原文数值；样品、条件不同时不合成一个结论 |
| 有哪些相互矛盾或不一致的陈述？ | `conflicts` | 保留两边原句，不替作者判断对错 |
| 用了哪些表征或统计方法？ | `type method` 或 `type instrument` | 名称用论文原写法 |
| 某结论有没有直接证据？ | `search 关键词` | 找不到时状态写 not_reported，不凭常识回答 |

## 状态

`answered`（证据完整）、`partial`（只有部分证据或回答中有句子被脚本删去）、`not_reported`（原文没有报告）、`undetermined`（图中证据不足以判断）、`conflicting`（证据相互矛盾）、`no_result`（图中没有匹配项，不等于否定结论）。
