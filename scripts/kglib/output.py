"""Turn the built graph into deliverables: result.json with every output_contract field, CSV, GraphML,
Mermaid and a readable report. Field names of an unknown contract are routed by meaning, never guessed silently:
the mapping is written into result.json and unmapped fields are reported for the agent to fill."""
import csv
import json
import os
import re
from xml.sax.saxutils import escape

from .build import has_number, numbers

LOCATOR_NOTE = ("locators are the paragraph ids supplied with the input material (organizer paragraph ids); they "
                "are not PDF page numbers and no page number is claimed")
STATUS_WORDS = {
    "success": ("success", "succeeded", "ok", "complete", "completed", "done", "成功", "完成"),
    "partial": ("partial", "partial_success", "partially_complete", "incomplete", "部分完成", "部分成功"),
    "failed": ("failed", "unable_to_determine", "unable", "insufficient_evidence", "input_error", "error",
               "refused", "无法判断", "失败", "拒答"),
}


def contract_fields(case):
    """[{name, note, enum}] from output_contract given as dict, list, JSON schema or markdown text."""
    oc = None
    if isinstance(case, dict):
        for k in ("output_contract", "outputContract", "output_schema", "required_outputs", "output_fields",
                  "result_schema", "contract"):
            if case.get(k) is not None:
                oc = case[k]
                break
    out = []

    def add(name, note="", enum=None):
        name = str(name).strip().strip("`*")
        if name and not any(f["name"] == name for f in out):
            out.append({"name": name, "note": note if isinstance(note, str) else json.dumps(note, ensure_ascii=False),
                        "enum": enum})
    if isinstance(oc, dict):
        props = oc.get("properties") if isinstance(oc.get("properties"), dict) else None
        if props is not None or isinstance(oc.get("required"), list):
            for name in list(oc.get("required") or []) + list(props or {}):
                spec = (props or {}).get(name) or {}
                add(name, spec.get("description", "") if isinstance(spec, dict) else "",
                    spec.get("enum") if isinstance(spec, dict) else None)
        elif isinstance(oc.get("fields"), (list, dict)):
            return contract_fields({"output_contract": oc["fields"]})
        else:
            for name, spec in oc.items():
                if isinstance(spec, dict):
                    add(name, spec.get("description") or spec.get("desc") or "", spec.get("enum"))
                else:
                    add(name, spec if isinstance(spec, str) else "")
    elif isinstance(oc, list):
        for x in oc:
            if isinstance(x, str):
                add(x)
            elif isinstance(x, dict):
                add(x.get("name") or x.get("field") or x.get("key") or "", x.get("description") or "", x.get("enum"))
    elif isinstance(oc, str):
        for m in re.finditer(r"`([A-Za-z_][\w.]*)`|^\s*[-*|]\s*([A-Za-z_][\w]*)\s*[:：|]", oc, re.M):
            add(m.group(1) or m.group(2))
    return out


def route(name):
    """The section of the skill's result that a contract field name asks for, or None."""
    k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()).strip("_")
    words = k.split("_")

    def has(*ws):
        # a cue matches the start of a word of the field name ("edge" fits "edges", not "knowledge_graph");
        # cues of several words and Chinese cues are looked for anywhere in the name
        return any((w in k) if ("_" in w or not w.isascii()) else any(t.startswith(w) for t in words) for w in ws)
    if k in ("case_id", "caseid", "id", "case", "case_identifier"):
        return "case_id"
    if has("run_status", "execution_status", "exec_status") or k in ("state", "run_state"):
        return "run_status"
    if has("status"):
        return "status"
    if has("non_merge", "nonmerge", "not_merge", "kept", "separate", "distinct", "do_not_merge", "keep_apart",
           "不合并"):
        return "kept_separate"
    if has("align", "decision", "对齐"):
        return "alignment"
    if has("merge", "合并"):
        return "merged"
    if has("conflict", "冲突"):
        return "conflicts"
    if has("quer", "question", "answer", "查询"):
        return "queries"
    if has("boundar", "uncertain", "unreport", "not_report", "unknown", "undetermin", "不确定", "未报告"):
        return "uncertainty"
    if has("evidence", "citation", "quote", "provenance", "证据"):
        return "evidence"
    if has("source", "paper", "document", "corpus", "来源"):
        return "sources"
    if has("node", "entit", "节点", "实体"):
        return "nodes"
    if has("edge", "relation", "triple", "关系", "边"):
        return "edges"
    if has("graph") or k == "kg":
        return "knowledge_graph"
    if has("change", "increment", "update", "history", "变更", "增量"):
        return "change_log"
    if has("limit", "限制"):
        return "limits"
    if has("verif", "valid", "check", "核验", "自查"):
        return "verification"
    if has("artifact", "export", "file", "output", "产物"):
        return "artifacts"
    if has("method", "workflow", "pipeline", "approach", "方法"):
        return "method"
    if has("summary", "overview", "report", "摘要"):
        return "summary"
    if has("error", "warning", "degrad", "pending", "human", "takeover"):
        return "issues"
    if has("runtime", "budget", "timing"):
        return "runtime"
    if has("log"):
        return "change_log"
    return None


def status_word(state, field):
    """Our state in the vocabulary the contract lists for its status field, when it lists one."""
    vocab = list(field.get("enum") or []) if field else []
    if not vocab and field:
        vocab = re.findall(r"[A-Za-z_]{2,}|[\u4e00-\u9fff]{2,}", (field.get("note") or "").split("，")[0])
    for cand in vocab:
        if str(cand).lower() in STATUS_WORDS[state]:
            return cand
    return state


def refusal_class(reason):
    """The kind of check a refused line failed, for the summary in result.json."""
    r = reason.lower()
    if "is not named in" in r or "names it" in r or "is not a node" in r:
        return "a name is not written in the cited paragraph or paper"
    if r.startswith("paragraph ") or "names no paper" in r or "does not name a paragraph" in r:
        return "the cited paragraph id is not in the paper"
    if "number" in r:
        return "a number is not in the cited sentence"
    if "quote" in r:
        return "the quote is not in the cited paper"
    if "same node" in r or "same sentence" in r:
        return "both ends or both references are the same"
    if "speaks of" in r:
        return "the cited sentence states the opposite direction"
    if "basis" in r:
        return "a merge without a stated basis"
    return "other"


def verify(graph, builder, queries, fields, result):
    """The checks the skill runs on its own result, each with pass or fail and a count."""
    text = {(p.sid, pid): p.text[pid] for p in builder.papers for pid in p.pids}
    total = bad = 0
    holders = graph["nodes"] + graph["edges"] + graph["merged"] + graph["kept_separate"] + graph["conflicts"] + \
        graph.get("same_paper_merges", []) + graph["not_reported"] + \
        [{"evidence": q.get("answer_evidence") or []} for q in queries]
    for holder in holders:
        for v in holder.get("evidence") or []:
            total += 1
            if v["quote"] not in text.get((v["source_id"], v["paragraph_id"]), ""):
                bad += 1
    by_id = {n["id"]: n for n in graph["nodes"]}
    foreign = [e["id"] for e in graph["edges"] if any(v["source_id"] != e["source_id"] for v in e["evidence"])]
    inst = [n["id"] for n in graph["nodes"] if n["scope"] == "instance" and len(n["papers"]) > 1]
    nums = [n["id"] for n in graph["nodes"] if n["type"] == "result" and not all(
        any(has_number(v["quote"], x) for v in n["evidence"]) for x in numbers(n["name"]))]
    thin = [m.get("node_id") for m in graph["merged"] if not m["basis"] or len({v["source_id"]
                                                                                 for v in m["evidence"]}) < 2]
    dangling = [e["id"] for e in graph["edges"] if e["subject"] not in by_id or e["object"] not in by_id]
    answered = [q for q in queries if q["status"] in ("answered", "partial", "conflicting", "not_reported")]
    missing = [f["name"] for f in fields if f["name"] not in result]
    checks = [
        ("every stored quote is an exact substring of the paragraph it cites", bad == 0,
         "%d of %d quotes checked verbatim" % (total - bad, total)),
        ("every node and every edge carries source_id, paragraph_id and a quote",
         all(n["evidence"] for n in graph["nodes"]) and all(e["evidence"] for e in graph["edges"]),
         "%d nodes, %d edges" % (len(graph["nodes"]), len(graph["edges"]))),
        ("an edge cites only its own paper", not foreign, "%d edges cite another paper" % len(foreign)),
        ("no edge points to a missing node", not dangling, "%d dangling edges" % len(dangling)),
        ("samples, results, datasets and conditions are not merged across papers", not inst,
         "%d instance-level nodes span papers" % len(inst)),
        ("every number in a result name occurs in its quote", not nums, "%d results fail" % len(nums)),
        ("every cross-paper merge has a basis and a quote from each paper", not thin,
         "%d merges, %d without full basis" % (len(graph["merged"]), len(thin))),
        ("at least 3 queries were executed and returned evidence", len(answered) >= 3,
         "%d of %d queries returned a result" % (len(answered), len(queries))),
        ("every output_contract field is present in result.json", not missing,
         "missing: %s" % ", ".join(missing) if missing else "%d fields present" % len(fields)),
    ]
    return {"checks": [{"check": c, "passed": bool(ok), "detail": d} for c, ok, d in checks],
            "quotes_checked": total, "quotes_verbatim": total - bad,
            "citations_re_anchored_by_script": graph["repairs"][:40],
            "lines_refused": len(graph["rejected"]),
            "all_passed": all(ok for _, ok, _ in checks)}


def sections(state, graph, queries, status, builder):
    sids = [p.sid for p in builder.papers]
    count = lambda key, items: {k: sum(1 for x in items if x[key] == k) for k in sorted({x[key] for x in items})}  # noqa: E731
    summary = {
        "papers": len(sids), "nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
        "node_types": count("type", graph["nodes"]), "relation_types": count("predicate", graph["edges"]),
        "evidence_strength": count("evidence_strength", graph["edges"]),
        "per_paper": {s: {"nodes": sum(1 for n in graph["nodes"] if s in n["papers"]),
                          "edges": sum(1 for e in graph["edges"] if e["source_id"] == s)} for s in sids},
        "shared_concepts": len(graph["merged"]), "kept_separate": len(graph["kept_separate"]),
        "conflicts": len(graph["conflicts"]), "queries": len(queries)}
    sources = []
    for p in builder.papers:
        m = dict(p.meta)
        m.update({"label": p.label, "paragraphs_loaded_by_the_skill": len(p.pids), "locator_type": p.locator_type,
                  "metadata_from": "corpus manifest and the material file of this paper (not from the paper "
                                   "text); root DOI, title and authors of case.json belong to the first paper only",
                  "locator_note": LOCATOR_NOTE if p.locator_type != "pdf_page" else "page.block locators from the "
                                                                                    "PDF text layer"})
        sources.append({k: v for k, v in m.items() if v not in (None, [], "")})
    weak = [{"edge": e["id"], "evidence_strength": e["evidence_strength"], "attribution": e["attribution"],
             "why": "the sentence reports another work, not the authors' own finding" if e["attribution"] == "cited"
             else "the sentence stands in the introduction as background or motivation"
             if e["attribution"] == "background"
             else "the authors hedge the statement" if e["hedged"]
             else "the cited sentence refers to one end in other words; the sentence that introduces that entity "
                  "is quoted as context" if any("introduced here" in (v.get("role") or "") for v in e["evidence"])
             else "one end is named in another sentence of the paragraph; both sentences are quoted"}
            for e in graph["edges"] if e["evidence_strength"] != "explicit"]
    conflicts = graph["conflicts"] or [{
        "kind": "none found", "edges": [], "evidence": [], "papers": sids,
        "description": "no opposite, asserted-versus-negated or reversed-ranking statements among the %d "
                       "extracted relations, and none stated by the agent; this is not proof that the papers "
                       "agree" % len(graph["edges"])}]
    undetermined = [dict(u, query=q["id"]) for q in queries for u in q["undetermined"]] + \
        [{"query": q["id"], "reason": "; ".join(q["checks"]) or "status %s" % q["status"]}
         for q in queries if q["status"] in ("undetermined", "no_result")]
    evidence = [{"of": n["id"], "kind": "node", "name": n["name"], "source_id": v["source_id"],
                 "paragraph_id": v["paragraph_id"], "quote": v["quote"]} for n in graph["nodes"]
                for v in n["evidence"]] + \
               [{"of": e["id"], "kind": "edge", "name": "%s %s %s" % (e["subject_name"], e["predicate"],
                                                                      e["object_name"]),
                 "source_id": v["source_id"], "paragraph_id": v["paragraph_id"], "quote": v["quote"]}
                for e in graph["edges"] for v in e["evidence"]]
    alignment = {
        "policy": "concepts (material, method, metric, task, instrument, concept) merge across papers only on a "
                  "shared normalized name or a stated basis; samples, results, datasets, conditions and "
                  "conclusions stay per paper; a merge says the concept is the same, never that samples, "
                  "conditions or values are",
        "merged": graph["merged"], "kept_separate": graph["kept_separate"]}
    if graph.get("same_paper_merges"):
        alignment["names_joined_inside_one_paper"] = graph["same_paper_merges"]
    by_reason = {}
    for r in graph["rejected"]:
        key = refusal_class(r["reason"])
        by_reason[key] = by_reason.get(key, 0) + 1
    uncertainty = {"locator": LOCATOR_NOTE, "not_reported": graph["not_reported"], "undetermined": undetermined,
                   "weaker_evidence": weak, "conflicts": [c["description"] for c in graph["conflicts"]],
                   "refused_lines": {
                       "note": "candidate lines that the script checked against the paper text and did not "
                               "accept; none of them is in the graph. Each line and its reason is listed in "
                               "refused_lines.json",
                       "count": len(graph["rejected"]), "by_reason": by_reason},
                   "not_available": ["figure and image pixels", "supplementary files", "underlying raw data"]}
    return {"case_id": state.get("case_id"), "status": status["state"], "run_status": status, "sources": sources,
            "nodes": graph["nodes"], "edges": graph["edges"],
            "knowledge_graph": {"summary": summary, "nodes": graph["nodes"], "edges": graph["edges"]},
            "alignment": alignment, "merged": graph["merged"], "kept_separate": graph["kept_separate"],
            "conflicts": conflicts, "queries": queries, "uncertainty": uncertainty, "evidence": evidence,
            "change_log": state.get("change_log") or [], "limits": status["limits"],
            "summary": summary, "issues": {"input_errors": state.get("input_errors") or [],
                                           "rejected": graph["rejected"], "repaired": graph["repairs"],
                                           "manual_takeover": status["manual_takeover"]},
            "runtime": state.get("runtime") or {}}


def assemble(state, graph, queries, status, builder, artifacts, method, extra):
    """result.json: case_id, status, every contract field in contract order, then the skill's own sections that
    no contract field already holds."""
    sec = sections(state, graph, queries, status, builder)
    sec["artifacts"], sec["method"] = artifacts, method
    fields = state.get("contract_fields") or []
    status_field = next((f for f in fields if route(f["name"]) == "status"), None)
    sec["status"] = status_word(status["state"], status_field)
    result = {"case_id": sec["case_id"], "status": sec["status"],
              "status_reason": "; ".join(status["reasons"]) or status.get("summary") or "all checks passed"}
    mapping, unmapped, refused = {}, [], []
    extra = dict(extra or {})
    for f in fields:
        target = route(f["name"])
        if target and target in sec:
            result[f["name"]] = sec[target]
            mapping[f["name"]] = target
        elif f["name"] in extra:
            result[f["name"]] = extra.pop(f["name"])
            mapping[f["name"]] = "written by the agent (extra.json)"
        else:
            result[f["name"]] = {"value": None, "status": "not_determined",
                                 "reason": "the skill has no section for this field name; fill it in extra.json"}
            mapping[f["name"]] = "unmapped"
            unmapped.append(f["name"])
    for k, v in extra.items():
        if route(k) in ("nodes", "edges", "knowledge_graph", "alignment", "merged", "kept_separate", "evidence",
                        "queries"):
            refused.append(k)  # graph content must go through fragments so that its evidence is checked
        elif k not in result:
            result[k] = v
    held = set(mapping.values())
    for key in ("run_status", "sources", "knowledge_graph", "alignment", "conflicts", "queries", "uncertainty",
                "change_log", "artifacts", "method"):
        covered = key in held or (key == "knowledge_graph" and {"nodes", "edges"} <= held) or \
            (key == "alignment" and {"merged", "kept_separate"} <= held)
        if key not in result and not covered:
            result[key] = sec[key]
    for part in ("nodes", "edges"):
        # whatever the contract calls its fields, the node list and the edge list themselves must be in the file
        inside = any(v is sec[part] or (isinstance(v, dict) and v.get(part) is sec[part]) for v in result.values())
        if not inside:
            result[part if part not in result else "graph_" + part] = sec[part]
    result["verification"] = verify(graph, builder, queries, fields, result)
    result["contract_mapping"] = mapping
    return result, unmapped, refused


def write_exports(graph, out_dir):
    gdir = os.path.join(out_dir, "graph")
    os.makedirs(gdir, exist_ok=True)
    made = []
    with open(os.path.join(gdir, "graph.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({k: graph[k] for k in ("nodes", "edges", "merged", "kept_separate", "conflicts", "not_reported")},
                  f, ensure_ascii=False, indent=1)
    made.append("graph/graph.json")
    with open(os.path.join(gdir, "nodes.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "type", "name", "aliases", "scope", "papers", "source_id", "paragraph_id", "quote"])
        for n in graph["nodes"]:
            v = n["evidence"][0]
            w.writerow([n["id"], n["type"], n["name"], "; ".join(n["aliases"]), n["scope"], "; ".join(n["papers"]),
                        v["source_id"], v["paragraph_id"], v["quote"]])
    made.append("graph/nodes.csv")
    with open(os.path.join(gdir, "edges.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "subject_id", "subject", "predicate", "object_id", "object", "source_id", "paragraph_id",
                    "conditions", "attribution", "negated", "evidence_strength", "quote"])
        for e in graph["edges"]:
            v = e["evidence"][0]
            w.writerow([e["id"], e["subject"], e["subject_name"], e["predicate"], e["object"], e["object_name"],
                        e["source_id"], v["paragraph_id"], e["conditions"], e["attribution"], e["negated"],
                        e["evidence_strength"], v["quote"]])
    made.append("graph/edges.csv")
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">']
    keys = [("label", "node"), ("type", "node"), ("papers", "node"), ("quote", "node"), ("predicate", "edge"),
            ("source_id", "edge"), ("paragraph_id", "edge"), ("conditions", "edge"), ("strength", "edge"),
            ("equote", "edge")]
    for k, dom in keys:
        xml.append('<key id="%s" for="%s" attr.name="%s" attr.type="string"/>' % (k, dom, k.replace("equote", "quote")))
    xml.append('<graph id="G" edgedefault="directed">')
    for n in graph["nodes"]:
        xml.append('<node id="%s"><data key="label">%s</data><data key="type">%s</data><data key="papers">%s</data>'
                   '<data key="quote">%s</data></node>' % (n["id"], escape(n["name"]), n["type"],
                                                           escape("; ".join(n["papers"])),
                                                           escape(n["evidence"][0]["quote"])))
    for e in graph["edges"]:
        v = e["evidence"][0]
        xml.append('<edge id="%s" source="%s" target="%s"><data key="predicate">%s</data><data key="source_id">%s'
                   '</data><data key="paragraph_id">%s</data><data key="conditions">%s</data><data key="strength">%s'
                   '</data><data key="equote">%s</data></edge>' % (
                       e["id"], e["subject"], e["object"], escape(e["predicate"]), escape(e["source_id"]),
                       escape(v["paragraph_id"]), escape(e["conditions"]), e["evidence_strength"],
                       escape(v["quote"])))
    xml += ["</graph>", "</graphml>"]
    with open(os.path.join(gdir, "graph.graphml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(xml) + "\n")
    made.append("graph/graph.graphml")
    mm = ["flowchart LR"]
    lab = lambda s: re.sub(r'["\[\]{}|<>]', " ", s)[:48]  # noqa: E731
    for n in graph["nodes"]:
        mm.append('  %s["%s<br/>%s"]' % (n["id"], lab(n["name"]), n["type"]))
    for e in graph["edges"]:
        arrow = "-.->" if e["evidence_strength"] in ("weak", "hedged") else "-->"
        mm.append('  %s %s|"%s%s [%s]"| %s' % (e["subject"], arrow, "NOT " if e["negated"] else "",
                                              lab(e["predicate"]), lab(e["evidence"][0]["paragraph_id"]),
                                              e["object"]))
    with open(os.path.join(gdir, "graph.mmd"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(mm) + "\n")
    made.append("graph/graph.mmd")
    with open(os.path.join(out_dir, "refused_lines.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"note": "candidate lines the script checked against the paper text and did not accept; none "
                           "of them is in the graph", "count": len(graph["rejected"]),
                   "items": graph["rejected"], "citations_corrected": graph["repairs"]}, f, ensure_ascii=False,
                  indent=1)
    made.append("refused_lines.json")
    return made


def write_report(result, graph, queries, status, builder, out_dir):
    L = ["# Knowledge graph report", "",
         "Case `%s`. Status: **%s**%s." % (result["case_id"], result["status"],
                                           " (%s)" % "; ".join(status["reasons"]) if status["reasons"] else ""),
         "", "Locators: %s." % LOCATOR_NOTE, "",
         "| paper | source_id | DOI | title | paragraphs | nodes | edges |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for p in builder.papers:
        L.append("| %s | %s | %s | %s | %d | %d | %d |" % (
            p.label, p.sid, p.meta.get("doi") or "-", (p.meta.get("title") or "-")[:70], len(p.pids),
            sum(1 for n in graph["nodes"] if p.sid in n["papers"]),
            sum(1 for e in graph["edges"] if e["source_id"] == p.sid)))
    L += ["", "## Queries", ""]
    for q in queries:
        L += ["### %s %s" % (q["id"], q["question"]), "",
              "Query: `%s %s`. Status: **%s**. %d nodes, %d edges." % (q["kind"], q["params"], q["status"],
                                                                      len(q["result"]["nodes"]),
                                                                      len(q["result"]["edges"])), "",
              q["answer"], ""]
        for e in q["result"]["edges"][:12]:
            v = e["evidence"][0]
            L.append("- %s `%s` %s%s `%s` [%s %s, %s]: \"%s\"" % (
                e["id"], e["subject_name"], "NOT " if e["negated"] else "", e["predicate"], e["object_name"],
                v["source_id"], v["paragraph_id"], e["evidence_strength"], v["quote"][:200]))
        for u in q["undetermined"]:
            L.append("- Undetermined: %s" % u.get("reason"))
        for c in q["checks"]:
            L.append("- Check: %s" % c)
        L.append("")
    L += ["## Cross-paper alignment", ""]
    for m in graph["merged"]:
        L.append("- Merged %s: %s (%s). Basis: %s" % (m.get("node_id"), " = ".join(m["names"]),
                                                     ", ".join(m["papers"]), "; ".join(m["basis"])[:240]))
    for k in graph["kept_separate"]:
        L.append("- Kept apart: `%s` / `%s`. %s" % (k["a"], k["b"], k["reason"][:240]))
    if not graph["merged"] and not graph["kept_separate"]:
        L.append("- No alignment decision was recorded.")
    L += ["", "## Conflicts", ""]
    for c in graph["conflicts"]:
        L.append("- %s (%s): %s" % (c["kind"], ", ".join(c["papers"]), c["description"][:240]))
    if not graph["conflicts"]:
        L.append("- None found among the extracted edges.")
    L += ["", "## Not reported or not determinable", ""]
    for x in graph["not_reported"]:
        L.append("- %s: %s%s" % (x["scope"], x["item"], " (%s)" % x["checked"] if x["checked"] else ""))
    if not graph["not_reported"]:
        L.append("- Nothing was recorded.")
    L += ["", "## Self-check", ""]
    for c in result["verification"]["checks"]:
        L.append("- [%s] %s: %s" % ("pass" if c["passed"] else "FAIL", c["check"], c["detail"]))
    L += ["", "## Rejected and repaired items", "",
          "%d fragment items were refused because their evidence did not check out; %d were repaired." % (
              len(graph["rejected"]), len(graph["repairs"])), ""]
    for r in graph["rejected"][:25]:
        L.append("- %s `%s`: %s" % (r.get("at") or "", r["item"], r["reason"]))
    path = os.path.join(out_dir, "report.md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L) + "\n")
    return "report.md"
