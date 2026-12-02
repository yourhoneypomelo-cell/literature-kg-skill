"""Write result.json, the report and the graph files.

output:
    Turn the built graph into deliverables: result.json with every output_contract field, CSV, GraphML,
    Mermaid and a readable report. Field names of an unknown contract are routed by meaning, never guessed silently:
    the mapping is written into result.json and unmapped fields are reported for the agent to fill.

draw:
    Graph preview: an editable SVG and a PNG of the same layout.

    Layout: one lane per paper with its samples, results and conditions on the outside and its concepts on the
    inside, and the concepts shared by papers in the middle. Edges are curves between boxes with an arrowhead and
    the relation name; hedged or cited edges are dashed. The PNG is rendered by an SVG converter when one is
    installed (cairosvg, rsvg-convert, inkscape, ImageMagick), otherwise drawn here in pure Python.
"""

from xml.sax.saxutils import escape
import csv
import json
import os
import re
import shutil
import struct
import subprocess
import zlib

from kg_graph import has_number, numbers


# ==== output ======================================================================================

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
        "nodes_in_several_papers": sum(1 for n in graph["nodes"] if len(n["papers"]) > 1),
        "count_note": "a merged concept node is counted once in nodes and once in each of its papers, so the "
                      "per-paper node counts add up to more than nodes; every edge belongs to one paper",
        "shared_concepts": len(graph["merged"]), "kept_separate": len(graph["kept_separate"]),
        "conflicts": len(graph["conflicts"]), "queries": len(queries)}
    sources = []
    for p in builder.papers:
        m = dict(p.meta)
        m.update({"label": p.label, "paragraph_ids_in_material": len(p.pids), "locator_type": p.locator_type,
                  "metadata_from": "corpus manifest and the material file of this paper (not from the paper "
                                   "text); root DOI, title and authors of case.json belong to the first paper only",
                  "locator_note": LOCATOR_NOTE if p.locator_type != "pdf_page" else "page.block locators from the "
                                                                                    "PDF text layer"})
        if m.get("publisher_xml"):
            m["formats_note"] = "%s is the publisher XML of this same paper, used only to check linearized " \
                                "formulas; it is one source, not a second paper and not cross-paper evidence" \
                                % m["publisher_xml"]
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


def overview(sec, graph, queries, status, builder, state):
    """A short reading of the whole result, placed right after the status; every figure is counted here."""
    per = sec["summary"]["per_paper"]
    runtime = state.get("runtime") or {}
    return {
        "note": "summary of this file; the full graph, every quote and every check follow below",
        "papers": [{"source_id": p.sid, "label": p.label, "title": (p.meta.get("title") or "")[:140],
                    "nodes": per[p.sid]["nodes"], "edges": per[p.sid]["edges"]} for p in builder.papers],
        "graph": {"nodes": len(graph["nodes"]), "edges": len(graph["edges"]),
                  "relation_types": sec["summary"]["relation_types"]},
        "evidence": {"quotes": len(sec["evidence"]),
                     "quote_rule": "each quote is a whole sentence of the cited paragraph, taken from the paper by "
                                   "the script, so it is verbatim by construction",
                     "lines_refused_by_the_script": len(graph["rejected"])},
        "alignment": {
            "merged": ["%s (%s): %s" % (" = ".join(m["names"]), ", ".join(m["papers"]), (m["basis"] or [""])[0][:120])
                       for m in graph["merged"]][:8],
            "kept_apart": ["%s / %s: %s" % (k["a"], k["b"], k["reason"][:120]) for k in graph["kept_separate"]][:8],
            "counts": {"merged": len(graph["merged"]), "kept_apart": len(graph["kept_separate"])}},
        "conflicts": len(graph["conflicts"]), "not_reported": len(graph["not_reported"]),
        "queries": [{"id": q["id"], "question": q.get("question"), "status": q.get("status"),
                     "answer": (q.get("answer") or "")[:300]} for q in queries],
        "effort": {"seconds_since_start": runtime.get("elapsed_s"), "builds": runtime.get("builds")},
        "limits": (status.get("limits") or [])[:6]}


def exception_checks(state, graph, queries, status, builder):
    """The situations the challenge names under exception handling: what was checked and what was found."""
    errors = state.get("input_errors") or []
    skipped = state.get("skipped_files") or []
    empty = [p.sid for p in builder.papers if not p.pids]
    by_rule = [k for k in graph["kept_separate"] if k.get("decided_by") == "rule"]
    open_q = [q["id"] for q in queries if q.get("status") in ("no_result", "undetermined", "not_reported")]
    budget = [x for x in (status.get("limits") or []) if re.search(r"time|request|budget|skipp", str(x), re.I)]
    row = lambda what, found, handling, **more: dict({"situation": what, "found": found,  # noqa: E731
                                                       "handling": handling}, **more)
    return [
        row("input file missing or unreadable", bool(errors),
            "named in run_status and limits; the result stays partial or failed" if errors
            else "every input file named by the case was read", details=errors[:5], files_not_used=skipped[:10]),
        row("input file differs from the hash in the corpus manifest",
            any("differs" in str(p.meta.get("hash_check") or "") for p in builder.papers),
            "; ".join(str(p.meta.get("hash_check")) for p in builder.papers if p.meta.get("hash_check")) or
            "the manifest lists no file hash"),
        row("paper text not extractable (for example a PDF without a text layer)", bool(empty),
            "that paper is reported without graph content" if empty else
            "every paper gave paragraph text (%s)" % ", ".join("%s: %d paragraphs" % (p.sid, len(p.pids))
                                                                 for p in builder.papers), papers=empty),
        row("same or similar name for different objects across papers", bool(by_rule),
            "kept apart with the reason and a quote from each paper (alignment kept_separate)", count=len(by_rule)),
        row("conflicting evidence inside or between papers", bool(graph["conflicts"]),
            "both statements kept with their quotes; nothing is pooled into one value (conflicts)",
            count=len(graph["conflicts"])),
        row("query without result in the graph", bool(open_q),
            "status no_result, undetermined or not_reported; no answer from memory", queries=open_q),
        row("line without support in the paper text", bool(graph["rejected"]),
            "refused, not in the graph; listed with its reason in refused_lines.json", count=len(graph["rejected"])),
        row("time or request budget", bool(budget),
            "remaining parts skipped and named; the saved result says what is missing" if budget
            else "finished inside the budget", limits=budget[:3]),
    ]


def assemble(state, graph, queries, status, builder, artifacts, method, extra):
    """result.json: case_id, status, every contract field in contract order, then the skill's own sections that
    no contract field already holds."""
    sec = sections(state, graph, queries, status, builder)
    sec["artifacts"], sec["method"] = artifacts, method
    fields = state.get("contract_fields") or []
    status_field = next((f for f in fields if route(f["name"]) == "status"), None)
    sec["status"] = status_word(status["state"], status_field)
    result = {"case_id": sec["case_id"], "status": sec["status"],
              "status_reason": "; ".join(status["reasons"]) or status.get("summary") or "all checks passed",
              "overview": overview(sec, graph, queries, status, builder, state)}
    sec["exception_checks"] = exception_checks(state, graph, queries, status, builder)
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
                "exception_checks", "change_log", "artifacts", "method"):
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
    checks = result["verification"].get("checks") or []
    result["overview"]["verification"] = {
        "all_passed": result["verification"].get("all_passed"),
        "checks_passed": "%d of %d" % (sum(1 for c in checks if c.get("passed")), len(checks)),
        "failed": [c.get("check") for c in checks if not c.get("passed")],
        "where": "verification at the end of this file lists every check with its figures"}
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


# ==== draw ========================================================================================

TYPE_RGB = {"material": (76, 120, 168), "method": (245, 133, 24), "task": (84, 162, 75), "metric": (178, 121, 162),
            "result": (228, 87, 86), "conclusion": (114, 183, 178), "sample": (200, 160, 20),
            "dataset": (157, 117, 93), "researcher": (120, 120, 160), "condition": (230, 120, 140),
            "instrument": (121, 112, 110), "concept": (130, 130, 130)}
PAPER_RGB = [(31, 119, 180), (214, 39, 40), (44, 160, 44), (148, 103, 189)]
BW, BH, ROW, COLW, TOP = 200, 20, 27, 268, 70
FONT = {  # 3x5 glyphs, rows top to bottom, 3 bits each
    "0": "75557", "A": "25755", "B": "65656", "C": "34443", "D": "65556", "E": "74647", "F": "74644", "G": "34553",
    "H": "55755", "I": "72227", "J": "11152", "K": "55655", "L": "44447", "M": "57755", "N": "65555", "O": "25552",
    "P": "65644", "Q": "25563", "R": "65655", "S": "34216", "T": "72222", "U": "55557", "V": "55552", "W": "55775",
    "X": "55255", "Y": "55222", "Z": "71247", "1": "26227", "2": "61247", "3": "61216", "4": "55711", "5": "74616",
    "6": "34656", "7": "71122", "8": "25252", "9": "25311", "-": "00700", ".": "00002", "%": "51245", "(": "12221",
    ")": "42224", "/": "11244", ":": "02020", " ": "00000", "+": "02720", "=": "07070", "_": "00007", ",": "00012",
}


def layout(graph, sids, max_nodes=72):
    """Positions {node_id: (x, y)} and the column titles. Returns (pos, columns, shown, total)."""
    nodes = sorted(graph["nodes"], key=lambda n: (-(len(n["papers"]) > 1), -n.get("degree", 0)))
    shown = nodes[:max_nodes]

    def col_of(n):
        if len(n["papers"]) > 1:
            return "shared"
        return "%s|%s" % (n["papers"][0], "inst" if n["scope"] == "instance" else "conc")
    if len(sids) == 2:
        order = ["%s|inst" % sids[0], "%s|conc" % sids[0], "shared", "%s|conc" % sids[1], "%s|inst" % sids[1]]
    else:
        order = ["shared"] + [c for s in sids for c in ("%s|conc" % s, "%s|inst" % s)]
    cols = {c: [] for c in order}
    for n in shown:
        cols.setdefault(col_of(n), []).append(n)
    order = [c for c in order if cols.get(c)]
    pos, titles = {}, []
    for ci, c in enumerate(order):
        x = 20 + ci * COLW
        items = sorted(cols[c], key=lambda n: (n["type"], -n.get("degree", 0), n["name"].lower()))
        sid, _, kind = c.partition("|")
        titles.append((x, "shared concepts" if c == "shared" else "%s %s" % (
            sid[:14], "samples+results" if kind == "inst" else "concepts"), len(items)))
        for ri, n in enumerate(items):
            pos[n["id"]] = (x, TOP + ri * ROW)
    rows = max([len(v) for v in cols.values()] or [1])
    return pos, titles, len(shown), len(nodes), (20 + len(order) * COLW, TOP + rows * ROW + 70)


def _anchor(pos, a, b):
    (xa, ya), (xb, yb) = pos[a], pos[b]
    if xb > xa:
        return (xa + BW, ya + BH / 2), (xb, yb + BH / 2), 60
    if xb < xa:
        return (xa, ya + BH / 2), (xb + BW, yb + BH / 2), -60
    return (xa + BW, ya + BH / 2), (xb + BW, yb + BH / 2), 0


def write_svg(graph, sids, path):
    pos, titles, shown, total, (W, H) = layout(graph, sids)
    hexc = lambda rgb: "#%02x%02x%02x" % rgb  # noqa: E731
    out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
           'font-family="Arial, Helvetica, sans-serif">' % (W, H, W, H),
           '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
           'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#555"/></marker></defs>',
           '<rect width="100%" height="100%" fill="white"/>',
           '<text x="20" y="24" font-size="15" font-weight="bold">Evidence-bound knowledge graph: %d of %d nodes, '
           '%d edges</text>' % (shown, total, len(graph["edges"]))]
    for x, title, n in titles:
        out.append('<text x="%d" y="52" font-size="12" font-weight="bold" fill="#333">%s (%d)</text>' % (
            x, escape(title), n))
    label_edges = len(graph["edges"]) <= 70
    for e in graph["edges"]:
        if e["subject"] not in pos or e["object"] not in pos:
            continue
        (x1, y1), (x2, y2), bend = _anchor(pos, e["subject"], e["object"])
        color = hexc(PAPER_RGB[sids.index(e["source_id"]) % 4]) if e["source_id"] in sids else "#777"
        if bend == 0:  # same column: bow out to the right so the edge can be followed
            d = abs(y2 - y1)
            off = 26 + min(60, d / 6.0)
            path_d = "M%.0f,%.0f C%.0f,%.0f %.0f,%.0f %.0f,%.0f" % (x1, y1, x1 + off, y1, x2 + off, y2, x2, y2)
            mx, my = x1 + off * 0.75, (y1 + y2) / 2
        else:
            path_d = "M%.0f,%.0f C%.0f,%.0f %.0f,%.0f %.0f,%.0f" % (x1, y1, x1 + bend, y1, x2 - bend, y2, x2, y2)
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
        dash = ' stroke-dasharray="5,4"' if e["evidence_strength"] in ("weak", "hedged") else ""
        out.append('<path d="%s" fill="none" stroke="%s" stroke-width="1.2" opacity="0.75"%s marker-end="url(#arr)">'
                   '<title>%s: %s %s %s [%s %s] %s</title></path>' % (
                       path_d, color, dash, e["id"], escape(e["subject_name"]), escape(e["predicate"]),
                       escape(e["object_name"]), escape(e["source_id"]), escape(e["evidence"][0]["paragraph_id"]),
                       escape(e["evidence"][0]["quote"][:160])))
        if label_edges:
            out.append('<text x="%.0f" y="%.0f" font-size="9" fill="%s" text-anchor="middle">%s%s</text>' % (
                mx, my - 2, color, "NOT " if e["negated"] else "", escape(e["predicate"])))
    for n in graph["nodes"]:
        if n["id"] not in pos:
            continue
        x, y = pos[n["id"]]
        fill = hexc(TYPE_RGB.get(n["type"], (130, 130, 130)))
        label = "%s %s" % (n["id"], n["name"])
        out.append('<g><title>%s (%s; %s): %s</title><rect x="%d" y="%d" width="%d" height="%d" rx="4" fill="%s" '
                   'fill-opacity="0.18" stroke="%s" stroke-width="%s"/><text x="%d" y="%d" font-size="10.5">%s</text>'
                   '</g>' % (escape(n["name"]), n["type"], escape(", ".join(n["papers"])),
                             escape(n["evidence"][0]["quote"][:160]), x, y, BW, BH, fill, fill,
                             "2.2" if len(n["papers"]) > 1 else "1", x + 5, y + 14,
                             escape(label if len(label) <= 36 else label[:35] + "…")))
    ly = H - 34
    for i, (t, rgb) in enumerate(TYPE_RGB.items()):
        out.append('<rect x="%d" y="%d" width="10" height="10" fill="%s"/><text x="%d" y="%d" font-size="10">%s'
                   '</text>' % (20 + i * 92, ly, hexc(rgb), 34 + i * 92, ly + 9, t))
    for i, s in enumerate(sids[:4]):
        out.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s" stroke-width="2"/><text x="%d" y="%d" '
                   'font-size="10">edges of %s</text>' % (20 + i * 240, ly + 22, 50 + i * 240, ly + 22,
                                                          hexc(PAPER_RGB[i % 4]), 56 + i * 240, ly + 25, escape(s)))
    out.append('<text x="%d" y="%d" font-size="10" fill="#555">dashed = hedged or cited; thick border = concept '
               'shared by papers</text>' % (20 + min(len(sids), 4) * 240, ly + 25))
    out.append("</svg>")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    return path


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.px = bytearray([255]) * (w * h * 3)

    def dot(self, x, y, rgb, alpha=1.0):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            for k in range(3):
                self.px[i + k] = int(self.px[i + k] * (1 - alpha) + rgb[k] * alpha)

    def line(self, x1, y1, x2, y2, rgb, alpha=0.7, dashed=False):
        n = int(max(abs(x2 - x1), abs(y2 - y1))) + 1
        for i in range(n):
            if dashed and (i // 5) % 2:
                continue
            t = i / float(n)
            self.dot(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, rgb, alpha)

    def curve(self, p0, p1, p2, p3, rgb, dashed=False):
        prev = p0
        for i in range(1, 25):
            t = i / 24.0
            a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
            cur = (a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1])
            if not (dashed and i % 2):
                self.line(prev[0], prev[1], cur[0], cur[1], rgb)
            prev = cur

    def rect(self, x, y, w, h, rgb, fill_alpha=0.18, thick=1):
        for yy in range(int(y), int(y + h)):
            for xx in range(int(x), int(x + w)):
                self.dot(xx, yy, rgb, fill_alpha)
        for k in range(thick):
            self.line(x, y + k, x + w, y + k, rgb, 1)
            self.line(x, y + h - k, x + w, y + h - k, rgb, 1)
            self.line(x + k, y, x + k, y + h, rgb, 1)
            self.line(x + w - k, y, x + w - k, y + h, rgb, 1)

    def text(self, x, y, s, rgb=(30, 30, 30), scale=2):
        cx = x
        for ch in s.upper():
            g = FONT.get(ch, FONT["-"] if not ch.isascii() or ch in "–—" else FONT[" "])
            for row, bits in enumerate(g):
                v = int(bits)
                for col in range(3):
                    if v & (4 >> col):
                        for sy in range(scale):
                            for sx in range(scale):
                                self.dot(cx + col * scale + sx, y + row * scale + sy, rgb)
            cx += 4 * scale

    def png(self):
        raw = b"".join(b"\x00" + bytes(self.px[y * self.w * 3:(y + 1) * self.w * 3]) for y in range(self.h))

        def chunk(t, d):
            return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def draw_png(graph, sids, path):
    pos, titles, shown, total, (W, H) = layout(graph, sids)
    c = Canvas(W, H)
    c.text(20, 12, "EVIDENCE-BOUND KNOWLEDGE GRAPH: %d OF %d NODES, %d EDGES" % (shown, total, len(graph["edges"])),
           scale=3)
    for x, title, n in titles:
        c.text(x, 46, "%s (%d)" % (title, n), (50, 50, 50), 2)
    for e in graph["edges"]:
        if e["subject"] not in pos or e["object"] not in pos:
            continue
        (x1, y1), (x2, y2), bend = _anchor(pos, e["subject"], e["object"])
        rgb = PAPER_RGB[sids.index(e["source_id"]) % 4] if e["source_id"] in sids else (120, 120, 120)
        dashed = e["evidence_strength"] in ("weak", "hedged")
        if bend == 0:
            off = 26 + min(60, abs(y2 - y1) / 6.0)
            c.curve((x1, y1), (x1 + off, y1), (x2 + off, y2), (x2, y2), rgb, dashed)
            tip = 1
        else:
            c.curve((x1, y1), (x1 + bend, y1), (x2 - bend, y2), (x2, y2), rgb, dashed)
            tip = -1 if bend > 0 else 1
        for k in range(1, 6):  # arrowhead at the object end
            c.line(x2 + tip * k, y2 - k * 0.6, x2 + tip * k, y2 + k * 0.6, rgb, 1)
    for n in graph["nodes"]:
        if n["id"] not in pos:
            continue
        x, y = pos[n["id"]]
        rgb = TYPE_RGB.get(n["type"], (130, 130, 130))
        c.rect(x, y, BW, BH, rgb, 0.18, 2 if len(n["papers"]) > 1 else 1)
        c.text(x + 5, y + 5, ("%s %s" % (n["id"], n["name"]))[:23], (20, 20, 20), 2)
    ly = H - 34
    for i, (t, rgb) in enumerate(TYPE_RGB.items()):
        c.rect(20 + i * 92, ly, 10, 10, rgb, 1.0)
        c.text(34 + i * 92, ly + 1, t[:9], (40, 40, 40), 2)
    for i, s in enumerate(sids[:4]):
        c.line(20 + i * 240, ly + 22, 50 + i * 240, ly + 22, PAPER_RGB[i % 4], 1)
        c.text(56 + i * 240, ly + 18, ("EDGES OF " + s)[:26], (40, 40, 40), 2)
    with open(path, "wb") as f:
        f.write(c.png())
    return path


def render(graph, sids, out_dir):
    """Write graph/graph.svg and graph/graph.png; returns (artifact names, note about how the PNG was made)."""
    gdir = os.path.join(out_dir, "graph")
    os.makedirs(gdir, exist_ok=True)
    svg, png = os.path.join(gdir, "graph.svg"), os.path.join(gdir, "graph.png")
    write_svg(graph, sids, svg)
    how = None
    try:
        import cairosvg  # noqa: F401 - optional, used only when the image already has it
        cairosvg.svg2png(url=svg, write_to=png)
        how = "cairosvg"
    except Exception:  # noqa: BLE001 - any failure falls through to the next renderer
        for tool, args in (("rsvg-convert", ["-o", png, svg]), ("inkscape", [svg, "--export-filename=" + png]),
                           ("magick", [svg, png])):
            exe = shutil.which(tool)
            if not exe:
                continue
            try:
                subprocess.run([exe] + args, capture_output=True, timeout=40, check=True)
                if os.path.isfile(png) and os.path.getsize(png) > 500:
                    how = tool
                    break
            except Exception:  # noqa: BLE001
                continue
    if not how:
        draw_png(graph, sids, png)
        how = "pure-Python raster of the same layout (no SVG converter installed; labels are upper-case ASCII)"
    return ["graph/graph.svg", "graph/graph.png"], how
