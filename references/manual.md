# 手工路径：脚本无法运行时

只有在 `python3` 和 `python` 都不可用时才走这条路。证据要求与脚本路径完全相同。

1. 读 `/input/case.json`，记下 `case_id` 和 `output_contract` 的每个字段名；读 `/input/task.md`。
2. 读每篇论文的正文文件。段落定位用材料自带的 `paragraph_id`，不是 PDF 页码。根 DOI、标题、作者只属于第一篇。
3. 先写一份 partial 的 `/app/output/result.json`（`case_id`、`status: "partial"`、已知的 `sources`），再逐步补充。
4. 分多次写入，每次不超过约 25 个条目：
   - `nodes`：`id`、`type`、`name`、`aliases`、`papers`、`evidence: [{source_id, paragraph_id, quote}]`。
   - `edges`：`id`、`subject`、`predicate`、`object`、`source_id`、`conditions`、`evidence_strength`、`evidence`。
   - `alignment`：`merged`（名称、依据、两篇各一条短引）与 `kept_separate`（两个名称、不合并的原因）。
   - `queries`：至少 3 个，每个含 `question`、`status`、`answer`、结果边的 id 与证据、`undetermined`。
   - `uncertainty`：未报告、无法判断、冲突、限制（无 PDF 页码、无图像与补充材料）。
   - `change_log`：按论文加入顺序记录新增、合并和冲突的处置。
5. `output_contract` 的每个字段都要出现在 `result.json` 顶层；用字段原名，不改名。
6. 结束前自查：每条短引是所引段落的逐字子串；边的两端都在节点里；样品、数值结果、条件没有跨篇合并；
   回答里的数字出现在所引段落里；状态如实（有缺口就写 partial 并说明）。

字段含义见 `result-fields.md`。
