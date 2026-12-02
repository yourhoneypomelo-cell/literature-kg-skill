#!/usr/bin/env python3
"""Evidence-bound literature knowledge graph: two commands.

  python3 kg.py start --input /input --work /app/work --out /app/output
      read the case, write one text file per paper (paragraph ids in front of every line), save a first honest
      result.json, print what to write next
  python3 kg.py build --work /app/work
      read the fragment files in <work>/kg/, check every item against the paper text, repair or refuse it,
      align concepts across papers, run the queries and rewrite result.json, report.md and graph/ in the output
      folder. Safe to run any number of times; node and edge ids stay the same between runs.
  python3 kg.py check --work /app/work
      re-read result.json and confirm every quote in it against the paper text (independent of build)

Standard library only, Python 3.8+. Exit code is 0 unless --strict is given.
"""
import argparse
import json
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # the skill folder may be read-only and must stay as it was installed
sys.path.insert(0, HERE)

import kg_corpus as corpus  # noqa: E402
import kg_corpus as frag  # noqa: E402
import kg_graph as B  # noqa: E402
import kg_graph as query  # noqa: E402
import kg_output as draw  # noqa: E402
import kg_output as output  # noqa: E402
import kg_text as cues  # noqa: E402

VERSION = "2.5.0"
STATE = "state.json"
PRE_START = 45
LABELS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
FORMAT = """  E type: subject | relation | type: object | REF | conditions      (one line states a relation and declares both ends)
  N type | name | aliases | REF                                     (an entity on its own, or one that needs aliases)
  M same|different | name in one paper | name in the other paper | basis
  C what conflicts or does not agree | REF | REF
  X PAPER or * | what the task needs but the paper does not report | where you looked
  Q question | query | answer with (REF) references
  REF = the reference in front of the sentence that states it, e.g. A:abs-p1.3 ; the script quotes that sentence.
  Example:  E sample: champion device | has_result | result: PCE 16.85% (champion device) | A:abs-p1.3 | KSCN 0.5 mol%
            E method: dual additives | improves | metric: grain size | A:s3.1-p1.4
  types: material method metric task result conclusion sample dataset condition instrument researcher concept
  relations: uses applied_to measured_by has_result outperforms compared_with improves reduces causes supports
             contradicts part_of characterized_by has_condition (any other snake_case relation is kept as written)
  query = neighbors <entity> | relation <relation,relation> [of <entity>] | compare <entity or metric>
        | path <a> -> <b> | type <type,type> | shared | conflicts | search <words>"""


WRITE_NOW = ("NOW write %s : at most 14 lines, mostly E lines, for the main things this part states and the task "
             "needs (results with their values, comparisons, effects, methods, instruments, materials, datasets and "
             "accession numbers used, conditions). "
             "A line is worth writing only when (1) the cited sentence itself contains both names, or their "
             "numbers, as written on the line, (2) it states this relation in this direction about these two "
             "things, and (3) it does not call the difference not significant. Fewer sure lines are better than "
             "more doubtful ones. Cite the sentence's reference and do not copy quotes; use one name per object "
             "throughout. Write the file directly, without drafting it in your thinking.")
SKELETON = (" This is the first part of paper %s: start with its study skeleton, one line each where this text "
            "names it: what was studied or made (sample, cohort or dataset), the treatment, exposure or "
            "intervention (material or method), the comparison or control (sample), the main measured outcomes "
            "(metric) and the design or setting (method or condition). Up to 14 lines for this part.")


def write_now(path, part_name):
    text = WRITE_NOW % path
    if part_name.endswith("-1"):
        text += SKELETON % part_name.split("-")[0]
    return text


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def id_ranges(ids):
    """'N0001-N0003, N0007' for ['N0001', 'N0002', 'N0003', 'N0007']: a readable list of consecutive ids."""
    out, run = [], []
    for i in sorted(ids):
        m = re.match(r"^([A-Za-z]+)(\d+)$", i)
        if run and m and run[-1][0] == m.group(1) and int(m.group(2)) == run[-1][1] + 1:
            run.append((m.group(1), int(m.group(2)), i))
            continue
        if run:
            out.append(run[0][2] if len(run) == 1 else "%s-%s" % (run[0][2], run[-1][2]))
        run = [(m.group(1), int(m.group(2)), i)] if m else []
        if not m:
            out.append(i)
    if run:
        out.append(run[0][2] if len(run) == 1 else "%s-%s" % (run[0][2], run[-1][2]))
    return ", ".join(out)


def write_paper_text(paper, label, path, paragraphs=None, title=None):
    """One sentence per line; in front of it the reference to cite: [LABEL:paragraph_id.sentence_number]."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("# %s = %s | DOI %s | %s\n" % (title or label, paper["source_id"], paper.get("doi") or "-",
                                             paper.get("title") or "-"))
        f.write("# One sentence per line. Cite a sentence by the reference in front of it, e.g. %s:%s.1\n" % (
            label, (paragraphs if paragraphs is not None else paper["paragraphs"])[0]["paragraph_id"]
            if (paragraphs if paragraphs is not None else paper["paragraphs"]) else "p1"))
        section = None
        for para in paragraphs if paragraphs is not None else paper["paragraphs"]:
            if para.get("section") and para["section"] != section:
                section = para["section"]
                f.write("## %s\n" % str(section)[:100])
            text = para["text"]
            for k, (s, e) in enumerate(cues.sentences(text), 1):
                f.write("[%s:%s.%d] %s\n" % (label, para["paragraph_id"], k, text[s:e].strip()))


def split_parts(paragraphs, target=13000):
    """Consecutive paragraph groups of about `target` characters, cut at a section change where one is near."""
    total = sum(len(p["text"]) for p in paragraphs)
    n = 1 if total <= target * 1.35 else max(2, int(round(total / float(target))))
    size = total / float(n)
    parts, cur, acc = [], [], 0
    for i, p in enumerate(paragraphs):
        cur.append(p)
        acc += len(p["text"])
        if len(parts) < n - 1 and acc >= size and i < len(paragraphs) - 1:
            if paragraphs[i + 1].get("section") == p.get("section") and acc < size * 1.25:
                continue
            parts.append(cur)
            cur, acc = [], 0
    if cur:
        parts.append(cur)
    return parts


def cmd_start(a):
    a.work, a.out = os.path.abspath(a.work), os.path.abspath(a.out)
    os.makedirs(os.path.join(a.work, "kg"), exist_ok=True)
    os.makedirs(os.path.join(a.work, "papers"), exist_ok=True)
    os.makedirs(a.out, exist_ok=True)
    old = load_json(os.path.join(a.work, STATE), {}) or {}
    tf = corpus.find_task_files(a.input, [os.path.dirname(os.path.abspath(a.input)), os.getcwd()]) \
        if os.path.isdir(a.input) else {}
    errors, notes = [], []
    case = None
    if tf.get("case"):
        case = load_json(tf["case"])
        if case is None:
            errors.append({"file": "case.json", "error": "unreadable or not valid JSON"})
            raw = open(tf["case"], encoding="utf-8", errors="replace").read()
            m = re.search(r'"case_id"\s*:\s*"([^"]+)"', raw)
            case = {"case_id": m.group(1)} if m else {}
    else:
        notes.append("case.json not found; case_id is the input folder name and no output_contract is known")
    if not tf.get("task"):
        notes.append("task.md not found; the task statement comes from case.json only")
    papers, report = ([], {"errors": [], "notes": [], "skipped": []})
    if os.path.isdir(a.input):
        try:
            papers, report = corpus.load_corpus(a.input, case if isinstance(case, dict) else None)
        except Exception as e:  # noqa: BLE001 - the input may be anything; say so instead of failing
            errors.append({"file": a.input, "error": "input could not be read: %r" % e})
    else:
        errors.append({"file": a.input, "error": "input folder does not exist"})
    errors += report.get("errors") or []
    notes += report.get("notes") or []
    n_manifest = len(report.get("manifest_entries") or [])
    if n_manifest and len(papers) < n_manifest:
        errors.append({"file": report.get("manifest"), "error": "the manifest lists %d papers but %d could be "
                                                                "loaded" % (n_manifest, len(papers))})
    cid = corpus.find_key(case or {}, ("case_id", "caseId")) or (case or {}).get("id") or \
        os.path.basename(os.path.abspath(a.input)) or "unknown_case"
    index = []
    for i, p in enumerate(papers):
        label = LABELS[i % len(LABELS)] + ("" if i < len(LABELS) else str(i // len(LABELS)))
        save_json(os.path.join(a.work, "papers", "%s.json" % label), p)
        tpath = os.path.join(a.work, "papers", "%s.txt" % label)
        write_paper_text(p, label, tpath)
        parts = []
        groups = split_parts(p["paragraphs"])
        for k, group in enumerate(groups, 1):
            name = "%s-%d" % (label, k)
            ppath = os.path.join(a.work, "papers", "%s.txt" % name)
            write_paper_text(p, label, ppath, group, "%s (part %d of %d of paper %s)" % (name, k, len(groups), label))
            secs = list(dict.fromkeys(str(x.get("section") or "").split(">")[-1].strip()[:36] for x in group
                                      if x.get("section")))
            body = " ".join(x["text"] for x in group)
            score = len(re.findall(r"\d(?:\.\d+)?\s?(?:%|[A-Za-zµμ°Ω]{1,4}\b)", body)) + 2 * len(re.findall(
                r"\b(?:higher|lower|increas|decreas|improv|reduc|enhanc|compared|than|outperform|significant)", body,
                re.I))
            parts.append({"name": name, "file": ppath, "pids": [x["paragraph_id"] for x in group],
                          "sections": secs[:5], "chars": sum(len(x["text"]) for x in group), "score": score})
        index.append({"label": label, "source_id": p["source_id"], "doi": p.get("doi"), "title": p.get("title"),
                      "role": p.get("role"), "paragraphs": len(p["paragraphs"]),
                      "chars": sum(len(x["text"]) for x in p["paragraphs"]), "text_file": tpath, "parts": parts})
    state = {"version": VERSION, "case_id": str(cid), "input": os.path.abspath(a.input),
             "work": os.path.abspath(a.work), "out": os.path.abspath(a.out), "task_file": tf.get("task"),
             "case_file": tf.get("case"), "contract_fields": output.contract_fields(case or {}), "papers": index,
             "input_errors": errors, "notes": notes, "skipped_files": report.get("skipped") or [],
             "started_at": old.get("started_at") or now(), "started_epoch": old.get("started_epoch") or time.time(),
             "registry": old.get("registry") or {"nodes": {}, "edges": {}, "next_n": 1, "next_e": 1},
             "change_log": old.get("change_log") or [], "last": old.get("last") or {}}
    for k in ("refusals_shown", "query_check_shown", "reviewed", "todo_shown"):
        if k in old:  # a second `start` in the same session does not replay the one-time steps
            state[k] = old[k]
    save_json(os.path.join(a.work, STATE), state)
    summary = run_build(a.work, quiet=True)
    kg_dir = os.path.join(a.work, "kg")
    script = os.path.join(HERE, "kg.py")
    L = ["CASE %s | papers: %d | contract fields: %s" % (cid, len(index), ", ".join(
        f["name"] for f in state["contract_fields"]) or "none found"),
        "PAPERS (cite as LABEL:paragraph_id; root DOI/title/authors in case.json belong to the first paper only)"]
    for p in index:
        L.append("  %s = %s | %s | %d paragraphs, %.0f KB, %d part(s); whole text for searching: %s" % (
            p["label"], p["source_id"], (p["title"] or "-")[:60], p["paragraphs"], p["chars"] / 1000.0,
            len(p["parts"]), p["text_file"]))
        for part in p["parts"]:
            L.append("     %s (%.0f KB; %s): %s" % (part["name"], part["chars"] / 1000.0,
                                                   "; ".join(part["sections"]) or "no section titles", part["file"]))
    for e in errors:
        L.append("INPUT PROBLEM %s: %s" % (e.get("file"), e.get("error")))
    for n in notes[:6]:
        L.append("NOTE %s" % n)
    L.append("SAVED %s (status %s; it is rewritten by every build)" % (os.path.join(a.out, "result.json"),
                                                                    summary.get("status")))
    if not index:
        L.append("NO PAPER TEXT WAS FOUND. Read the input files yourself; if they hold no paper text, finish: the "
                 "saved result.json already reports status failed with the reason.")
    else:
        first = index[0]["parts"][0]
        L += ["LINE FORMAT (fields separated by ' | '):", FORMAT,
              "LOOP: write the fragment file named below, then run",
              "    python3 %s next --work %s" % (script, a.work),
              "  (python if python3 is missing). next checks what you wrote against the text, corrects quotes and "
              "paragraph ids, refuses what has no evidence, and prints the next part or the next action. Follow "
              "it until it prints DONE. Do not read the scripts; everything needed is printed here.",
              "", "FIRST PART %s. Its text:" % first["name"], "-----", part_text(first), "-----",
              write_now(os.path.join(kg_dir, first["name"] + ".txt"), first["name"]) + " Then run next."]
    print("\n".join(L))


def load_papers(work, state):
    papers = []
    for p in state.get("papers") or []:
        data = load_json(os.path.join(work, "papers", "%s.json" % p["label"]))
        if data:
            papers.append(B.Paper(data, p["label"]))
    return papers


def inconsistency_hints(papers, limit=6):
    """Places where one paper may disagree with itself: two large numbers one digit apart, or a name and the same
    name with one or two more characters (C57BL/6 and C57BL/6J). Hints for the agent to check, not conflicts."""
    hints = []
    for p in papers:
        nums, names = {}, {}
        for pid in p.pids:
            text = p.text[pid]
            for m in re.finditer(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,])|(?<![\d.,])\d{5,}(?![\d.,])", text):
                nums.setdefault(m.group(0).replace(",", ""), set()).add(pid)
            for m in re.finditer(r"\b[A-Za-z]+\d[\w/\-]*\b", text):
                names.setdefault(m.group(0), set()).add(pid)
        keys = sorted(nums)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1 and int(a) > 1000:
                    hints.append("%s: %s (%s) vs %s (%s)" % (p.label, a, ", ".join(sorted(nums[a]))[:40], b,
                                                             ", ".join(sorted(nums[b]))[:40]))
        for a in sorted(names):
            for b in names:
                if b != a and b.startswith(a) and 0 < len(b) - len(a) <= 2 and b[len(a):].isalpha() and \
                        not b[len(a):].lower() in ("s", "es"):
                    hints.append("%s: %s (%s) vs %s (%s)" % (p.label, a, ", ".join(sorted(names[a]))[:40], b,
                                                             ", ".join(sorted(names[b]))[:40]))
    return hints[:limit]


def cross_hints(graph, papers, limit=10):
    """Ready-to-copy N lines for concepts that one paper declared and another paper's text also names."""
    hints = []
    for n in sorted(graph["nodes"], key=lambda x: -x.get("degree", 0)):
        if n["scope"] != "concept" or len(n["papers"]) > 1 or n["origin"] == "script":
            continue
        key = B.norm_text(n["name"]).lower()
        if len(key) < 6:
            continue
        if key.endswith("s") and not key.endswith("ss"):
            key = key[:-1]  # "perovskite solar cells" also finds "perovskite solar cell"
        for p in papers:
            if p.sid in n["papers"] or key not in p.all_norm():
                continue
            # the sentence must be the paper's own statement: a sentence that reports other people's work
            # ("Zn-doped SnO2 was reported to ...") does not make the concept one of this paper
            where = None
            for pid in p.pids:
                if key not in p.ntext(pid):
                    continue
                text = p.text[pid]
                for i, (s, e) in enumerate(cues.sentences(text), 1):
                    if key in B.norm_text(text[s:e]).lower() and cues.attribution_of(
                            text[s:e], p.section.get(pid, ""), "") != "cited" and not (
                            cues.INTRO_SECTION.search(p.section.get(pid, "")) and
                            not cues.OWN_WORK.search(text[s:e])):
                        where = (pid, i)
                        break
                if where:
                    break
            if where is None:
                continue
            hints.append("N %s | %s | %s | %s:%s.%d" % (n["type"], n["name"], ";".join(n["aliases"][:2]), p.label,
                                                      where[0], where[1]))
            break
        if len(hints) >= limit:
            break
    return hints


def read_fragments(work):
    kdir = os.path.join(work, "kg")
    items, errors, files = [], [], []
    if os.path.isdir(kdir):
        for name in sorted(os.listdir(kdir)):
            if not name.lower().endswith((".txt", ".md", ".json", ".jsonl", ".kg")):
                continue
            path = os.path.join(kdir, name)
            try:
                text = open(path, encoding="utf-8-sig", errors="replace").read()
            except OSError as e:
                errors.append("%s: %s" % (name, e))
                continue
            got, errs = frag.parse_text(text, name)
            items += got
            errors += errs
            files.append({"file": name, "items": len(got)})
    return items, errors, files


def run_build(work, quiet=False):
    state = load_json(os.path.join(work, STATE))
    if not state:
        print("No state in %s: run  kg.py start --input <input> --work %s --out <output>  first." % (work, work))
        return {}
    out_dir = state["out"]
    os.makedirs(out_dir, exist_ok=True)
    papers = load_papers(work, state)
    items, parse_errors, files = read_fragments(work)
    builder = B.Builder(papers, state.get("registry"))
    agent_papers = set()
    for it in items:
        if it["kind"] in ("N", "E"):
            p, _ = builder.split_ref(it["ref"])
            if p is not None:
                agent_papers.add(p.sid)
    seeded = []
    for p in papers:
        if p.sid not in agent_papers:
            for it in B.seed_items(p):
                builder.add_node(it, origin="script")
            seeded.append(p.sid)
    builder.rejected = []  # refusals of script seeds are not the agent's business
    for it in items:
        if it["kind"] == "N":
            builder.add_node(it)
    for it in items:
        if it["kind"] == "E":
            builder.add_edge(it)
    for it in items:
        if it["kind"] == "C":
            builder.add_conflict(it)
        elif it["kind"] == "X":
            builder.add_not_reported(it)
    builder.link_results()
    builder.align([it for it in items if it["kind"] == "M"])
    graph = builder.finish()
    queries = query.run_queries(graph, [it for it in items if it["kind"] == "Q"], builder)
    notices = {q["id"]: q.pop("_notice") for q in queries if "_notice" in q}  # console only, not for the result
    sids = [p.sid for p in papers]
    per_paper = {s: sum(1 for e in graph["edges"] if e["source_id"] == s) for s in sids}
    reasons, limits = [], [output.LOCATOR_NOTE,
                           "figures, image pixels, supplementary files and underlying data were not supplied and "
                           "nothing is inferred from them"]
    if not papers:
        st = "failed"
        reasons.append("no readable paper text in the input")
    else:
        st = "success"
        for p in papers:
            s, floor = p.sid, min(8, max(3, len(p.pids) // 3))
            if s in seeded:
                st = "partial"
                reasons.append("%s has no extraction yet; only abbreviations defined in its text were collected "
                               "by script" % s)
            elif per_paper[s] < floor:
                st = "partial"
                reasons.append("%s has only %d evidence-bound relations (fewer than %d); its coverage is thin"
                               % (s, per_paper[s], floor))
        if state.get("input_errors"):
            st = "partial"
            reasons += ["input problem: %s: %s" % (e.get("file"), e.get("error")) for e in state["input_errors"]]
    agent_q = sum(1 for q in queries if q["generated_by"] == "agent")
    with_result = sum(1 for q in queries if q["status"] in ("answered", "partial", "conflicting", "not_reported"))
    if papers and with_result < 3:
        st = "partial" if st == "success" else st
        reasons.append("only %d executed queries returned a result" % with_result)
    if agent_q < 3:
        limits.append("%d of the %d queries were generated by the skill's defaults" % (len(queries) - agent_q,
                                                                                    len(queries)))
        if papers and not seeded:
            # the graph is there, but the questions of the task, the alignment decisions and the conflicts
            # have not been worked on yet: default queries alone do not make the case complete
            st = "partial" if st == "success" else st
            reasons.append("the query stage is not done: %d of the 3 queries the task needs were written for "
                           "this case, the others are generic defaults of the skill" % agent_q)
    if graph["rejected"]:
        limits.append("%d candidate lines were not accepted because the paper text did not support them; they "
                      "are not in the graph and are listed with reasons in refused_lines.json"
                      % len(graph["rejected"]))
    by_agent = {(v["source_id"], v["paragraph_id"]) for x in graph["nodes"] + graph["edges"] for v in x["evidence"]
                if x.get("origin") != "script"}
    written = {os.path.splitext(f["file"])[0].lower() for f in files}
    unread = ["%s (%s)" % (part["name"], "; ".join(part["sections"])[:60]) for meta, p in
              zip(state.get("papers") or [], papers) for part in meta.get("parts") or []
              if part["name"].lower() not in written and not any((p.sid, pid) in by_agent for pid in part["pids"])]
    if unread:
        limits.append("parts of the papers the agent did not read in this run (time budget); their paragraphs "
                      "have no extracted relations: %s" % "; ".join(unread))
        if papers and not seeded and st == "success":
            st = "partial"
            reasons.append("%d part(s) of the papers were not read: %s" % (len(unread), ", ".join(
                u.split(" (")[0] for u in unread)))
    status = {"state": st, "reasons": reasons, "limits": limits,
              "summary": "%d papers covered (%s relations); %d nodes and %d edges, each with a verbatim quote; "
                         "%d queries executed, %d with evidence" % (
                             len(papers), ", ".join("%s %d" % (s, per_paper[s]) for s in sids), len(graph["nodes"]),
                             len(graph["edges"]), len(queries), with_result),
              "manual_takeover": "edit the fragment files in the work folder (kg/*.txt) and run kg.py build again; "
                                 "lines the text did not support are listed with reasons in refused_lines.json"}
    last = state.get("last") or {}
    node_ids = {n["id"]: n["name"] for n in graph["nodes"] if not n["id"].startswith("S")}
    edge_ids = [e["id"] for e in graph["edges"]]
    prev_nodes, prev_edges = last.get("node_ids") or {}, set(last.get("edge_ids") or [])
    added, retired = sorted(set(node_ids) - set(prev_nodes)), sorted(set(prev_nodes) - set(node_ids))
    live_names = {}
    for n in graph["nodes"]:
        for name in [n["name"]] + n["aliases"]:
            live_names.setdefault(B.norm_key(name), n)
    gone = []
    for nid in retired:  # say where each retired node went, so that the log adds up
        heir = live_names.get(B.norm_key(prev_nodes[nid]))
        gone.append({"id": nid, "name": prev_nodes[nid],
                     "why": "now part of %s (%s): merged or joined as an alias" % (heir["id"], heir["name"])
                     if heir is not None else "its line was changed, corrected or no longer supported by the text"})
    agent_merged = [m for m in graph["merged"] if not str(m.get("node_id") or "").startswith("S")]
    agent_kept = [k for k in graph["kept_separate"] if not str(k.get("a_id") or "").startswith("S")
                  and not str(k.get("b_id") or "").startswith("S")]
    entry = {"build": len(state.get("change_log") or []) + 1, "time": now(),
             "fragment_files": [f["file"] for f in files],
             "papers_extracted": [s for s in sids if s not in seeded],
             "papers_newly_added": [s for s in sids if s not in seeded and s not in (last.get("papers") or [])],
             "nodes_added": {"count": len(added), "ids": id_ranges(added)},
             "nodes_retired": {"count": len(retired), "items": gone},
             "edges_added": len(set(edge_ids) - prev_edges), "edges_removed": len(prev_edges - set(edge_ids)),
             "ids_kept": sorted(set(node_ids) & set(prev_nodes)) == sorted(k for k in prev_nodes if k in node_ids),
             "totals_after_this_build": {"nodes": len(node_ids), "edges": len(edge_ids),
                                         "merged_concepts": len(agent_merged),
                                         "kept_separate": len(agent_kept),
                                         "conflicts": len(graph["conflicts"]),
                                         "lines_refused": len(graph["rejected"])},
             "note": "existing node and edge ids are never renumbered; the id of a node that is merged into "
                     "another or loses its evidence is retired, not reused"}
    changed = added or retired or entry["edges_added"] or entry["edges_removed"] or not state.get("change_log")
    if changed:
        state.setdefault("change_log", []).append(entry)
        state["change_log"] = state["change_log"][-30:]
    state["last"] = {"node_ids": node_ids, "edge_ids": edge_ids, "papers": [s for s in sids if s not in seeded]}
    state["registry"] = builder.registry
    elapsed = int(time.time() - (state.get("started_epoch") or time.time()))
    state["runtime"] = {"started_at": state.get("started_at"), "elapsed_s": elapsed, "builds": entry["build"],
                        "python": sys.version.split()[0]}
    artifacts = output.write_exports(graph, out_dir)
    try:
        more, how = draw.render(graph, sids, out_dir)
        artifacts += more
        limits.append("graph/graph.png: %s" % how)
    except Exception as e:  # noqa: BLE001 - a preview must never block the result
        limits.append("graph preview not rendered: %r" % e)
    method = {"skill": "literature-kg-evidence", "version": VERSION,
              "steps": ["papers loaded per independent source with the organizer's paragraph ids",
                        "entities and relations written by the agent as short fragment lines",
                        "every line checked by script against the paper text: quote located, paragraph id "
                        "corrected, names and numbers confirmed, unsupported items refused",
                        "cross-paper alignment with a logged basis; instance-level items never merged",
                        "queries executed on the graph; answers checked against cited paragraphs",
                        "stable ids and a change log per build"],
              "extraction": {s: ("script seed only" if s in seeded else "agent fragments") for s in sids},
              "parse_errors": parse_errors[:20]}
    extra = load_json(os.path.join(work, "extra.json"), {}) or {}
    result, unmapped, refused_extra = output.assemble(state, graph, queries, status, builder, artifacts + ["report.md"],
                                                      method, extra if isinstance(extra, dict) else {})
    if not result["verification"]["all_passed"] and st == "success":
        failed = [c["check"] for c in result["verification"]["checks"] if not c["passed"]]
        status["state"] = "partial"
        status["reasons"].append("self-check failed: %s" % "; ".join(failed))
        result, unmapped, refused_extra = output.assemble(state, graph, queries, status, builder,
                                                          artifacts + ["report.md"], method,
                                                          extra if isinstance(extra, dict) else {})
    output.write_report(result, graph, queries, status, builder, out_dir)
    save_json(os.path.join(out_dir, "result.json"), result)
    save_json(os.path.join(work, STATE), state)
    summary = {"status": result["status"], "nodes": len(graph["nodes"]), "edges": len(graph["edges"])}
    shared = sum(1 for n in graph["nodes"] if len(n["papers"]) > 1)
    L = ["BUILD %d: status %s | nodes %d (%s; shared %d) | edges %d (%s) | queries %d" % (
        entry["build"], result["status"], len(graph["nodes"]),
        ", ".join("%s %d" % (p.label, sum(1 for n in graph["nodes"] if p.sid in n["papers"])) for p in papers),
        shared, len(graph["edges"]), ", ".join("%s %d" % (p.label, per_paper[p.sid]) for p in papers),
        len(queries))]
    n_items = sum(1 for it in items if it["kind"] in "NEMCXQ")
    L.append("LINES read %d from %d files | repaired %d | refused %d | not parsed %d" % (
        n_items, len(files), len(graph["repairs"]), len(graph["rejected"]), len(parse_errors)))
    for r in graph["rejected"][:12]:
        L.append("  REFUSED %s %s: %s" % (r.get("at") or "", r["item"][:50], r["reason"]))
    if len(graph["rejected"]) > 12:
        L.append("  ... %d more in %s" % (len(graph["rejected"]) - 12,
                                              os.path.join(out_dir, "refused_lines.json")))
    for e in parse_errors[:6]:
        L.append("  NOT PARSED %s" % e)
    if graph["merged"] or graph["kept_separate"]:
        L.append("ALIGNMENT merged %d: %s | kept apart %d: %s" % (
            len(graph["merged"]), "; ".join(m["names"][0] for m in graph["merged"][:8]),
            len(graph["kept_separate"]), "; ".join("%s / %s" % (k["a"][:24], k["b"][:24])
                                                   for k in graph["kept_separate"][:6])))
    L.append("QUERIES " + " | ".join("%s %s (%d edges%s)" % (q["id"], q["status"], len(q["result"]["edges"]),
                                                            "; " + q["checks"][0][:70] if q["checks"] else "")
                                     for q in queries))
    filled = [f["name"] for f in state["contract_fields"] if f["name"] not in unmapped]
    L.append("CONTRACT %d of %d fields filled%s" % (len(filled), len(state["contract_fields"]),
                                                    "; UNMAPPED: %s -> write {\"field\": value} into %s" % (
                                                        ", ".join(unmapped), os.path.join(work, "extra.json"))
                                                    if unmapped else ""))
    if refused_extra:
        L.append("  extra.json keys ignored (graph content must come from fragment lines): %s" % ", ".join(
            refused_extra))
    ver = result["verification"]
    L.append("SELF-CHECK %d of %d passed; %d of %d quotes verbatim" % (
        sum(1 for c in ver["checks"] if c["passed"]), len(ver["checks"]), ver["quotes_verbatim"],
        ver["quotes_checked"]))
    todo = []
    cited = {(v["source_id"], v["paragraph_id"]) for x in graph["nodes"] + graph["edges"] for v in x["evidence"]
             if x.get("origin") != "script"}
    covered = {}
    frag_names = {os.path.splitext(f["file"])[0].lower() for f in files}
    for meta, p in zip(state.get("papers") or [], papers):
        for part in meta.get("parts") or []:
            covered[part["name"]] = any((p.sid, pid) in cited for pid in part["pids"]) or \
                part["name"].lower() in frag_names
    for meta, p in zip(state.get("papers") or [], papers):
        for part in meta.get("parts") or []:
            if not covered[part["name"]]:
                todo.append("part %s (%s) has no lines yet: read %s and write %s" % (
                    part["name"], "; ".join(part["sections"])[:60] or "paper %s" % p.label, part["file"],
                    os.path.join(work, "kg", part["name"] + ".txt")))
                break  # one part at a time
    for p in papers:
        if p.sid not in seeded and per_paper[p.sid] < 15:
            todo.append("paper %s has %d relations: add E lines for its main results, comparisons and conditions "
                        "(aim at 15 to 35 per paper, methods and datasets included)" % (p.label, per_paper[p.sid]))
    cited = {(v["source_id"], v["paragraph_id"]) for x in graph["nodes"] + graph["edges"] for v in x["evidence"]}
    rows = [(p, pid) for p in papers if p.sid not in seeded for pid in p.pids
            if re.search(r"tab", pid, re.I) and re.search(r"\d", p.text[pid]) and (p.sid, pid) not in cited]
    if len(rows) >= 2:
        todo.append("%d table rows with values are cited by no line (e.g. %s): add result lines for the key rows, "
                    "one result per sample and metric, linked to the sample" % (
                        len(rows), ", ".join("%s:%s" % (p.label, pid) for p, pid in rows[:4])))
    if len(papers) > 1 and not any(m.get("decided_by") == "agent" for m in graph["merged"] + graph["kept_separate"]):
        todo.append("write M lines: which look-alike names across papers are the same concept (with basis) and "
                    "which must stay apart")
    if not graph["not_reported"]:
        todo.append("write X lines for what the task asks about but a paper does not report")
    if agent_q < 3:
        todo.append("write at least 3 Q lines (you wrote %d); the skill's default queries are only a stand-in"
                    % agent_q)
    orphans = [n for n in graph["nodes"] if n["degree"] == 0 and n["origin"] != "script"]
    if len(orphans) > max(3, len(graph["nodes"]) // 4):
        todo.append("%d nodes have no relation (e.g. %s): connect the important ones with E lines" % (
            len(orphans), ", ".join(n["name"][:24] for n in orphans[:4])))
    if unmapped:
        todo.append("fill the unmapped contract fields in extra.json")
    summary["detail"] = {
        "per_paper": {p.label: per_paper[p.sid] for p in papers}, "rejected": graph["rejected"], "covered": covered,
        "agent_queries": agent_q, "todo": [t for t in todo if not t.startswith("part ")],
        "merged": [" = ".join(m["names"][:2]) for m in graph["merged"]],
        "kept": ["%s / %s" % (k["a"][:28], k["b"][:28]) for k in graph["kept_separate"]],
        "metrics": [n["name"][:40] for n in graph["nodes"] if n["type"] in ("metric", "result")
                    and n["origin"] != "script"],
        "orphans": [n["name"][:30] for n in orphans], "cross_hints": cross_hints(graph, papers),
        "inconsistency_hints": inconsistency_hints(papers),
        "names": {p.label: [n["name"] for n in graph["nodes"] if n["papers"] == [p.sid] and n["origin"] != "script"
                            and n["type"] in ("sample", "material", "method", "metric", "instrument", "task",
                                              "dataset", "concept")] for p in papers},
        "similar": B.similar_names(graph["nodes"]),
        "pending": ["%s / %s" % (k["a"][:30], k["b"][:30]) for k in graph["kept_separate"]
                    if k["decided_by"] == "rule" and B.plural_key(k["a"]) == B.plural_key(k["b"])],
        "query_issues": ["%s (%s): %s" % (q["id"], q["status"], "; ".join(
            q["checks"] + ([notices[q["id"]]] if q["id"] in notices else []))[:300] or
            "the query returned nothing from the graph")
                         for q in queries if q["generated_by"] == "agent" and
                         (q["checks"] or q["status"] in ("no_result", "undetermined"))],
        "edge_lines": ["  %s [%s:%s] %s --%s%s--> %s%s :: \"%s\"" % (
            e["id"], next(p.label for p in papers if p.sid == e["source_id"]), e["evidence"][0]["paragraph_id"],
            e["subject_name"][:36], "NOT " if e["negated"] else "", e["predicate"], e["object_name"][:36],
            " (!the sentence calls a difference not significant: keep the line only if this relation is the "
            "significant one, else write compared_with or delete it)"
            if "not statistically significant" in (e.get("statement_type") or "") else
            " (!one end is not named in this sentence: keep the line only if the sentence is about it)"
            if any((v.get("role") or "").startswith("context: ") and "condition" not in v["role"]
                   for v in e["evidence"][1:]) else
            " (!the sentence has a negation: add | negated if the relation itself is denied)"
            if not e["negated"] and cues.NEGATION.search(re.sub(r"(?i)\bnot only\b", " ",
                                                                e["evidence"][0]["quote"])) else
            " (!the sentence adds the subject to something else: the subject may be that combination, "
            "e.g. Y/X or X-modified Y)"
            if e.get("predicate_class") in ("improves", "reduces", "outperforms", "causes") and re.search(
                r"(?i)\b(?:incorporat\w*|inclusion|addition|adding|introduc\w*|dop\w*|blend\w*|modif\w*)\b[^.;]{0,40}"
                r"\b(?:of|with)\s+" + re.escape(e["subject_name"].split(" (")[0][:30]) + r"\b[^.;]{0,30}\b(?:into|in|to|onto)\b",
                e["evidence"][0]["quote"]) else "",
            e["evidence"][0]["quote"][:240]) for e in graph["edges"] if not e.get("derived")][:70]}
    if quiet:
        return summary
    L.append("OUTPUT %s | report.md | graph/ (json, csv, graphml, mmd, svg, png)" % os.path.join(out_dir,
                                                                                         "result.json"))
    L.append("TIME %d s since start (budget 900 s)" % elapsed)
    if todo and elapsed < 600:
        L.append("TODO (most valuable first):")
        L += ["  - " + t for t in todo[:5]]
        L.append("NEXT ACTION: do the first TODO item now, then run build again. (%d open item(s); about %d s "
                 "left)" % (len(todo), max(0, 840 - elapsed)))
    elif todo:
        L.append("DONE (time): stop adding. The result is saved; open items are stated in its status and "
                 "uncertainty: " + "; ".join(todo[:3])[:300])
        L.append("NEXT ACTION: finish now with a short summary of status and result location.")
    else:
        L.append("DONE: no open item. NEXT ACTION: finish with a short summary of status and result location.")
    print("\n".join(L))
    return summary


def cmd_build(a):
    run_build(os.path.abspath(a.work))


def part_order(state):
    """Parts in the order they are handed out: papers take turns, so that a slow run covers every paper; inside
    a paper the opening part comes first and the others follow by how many results they hold."""
    queues = []
    for p in state.get("papers") or []:
        parts = p.get("parts") or []
        queues.append(parts[:1] + sorted(parts[1:], key=lambda x: -x.get("score", 0)))
    order = []
    for i in range(max([len(q) for q in queues] or [0])):
        order += [q[i] for q in queues if i < len(q)]
    return order


def part_text(part):
    try:
        return open(part["file"], encoding="utf-8").read().rstrip()
    except OSError:
        return "(part file missing: %s)" % part["file"]


def next_step(work):
    """Rebuild, then print exactly one next action: the next unread part with its text, the query file, the
    open fixes, or DONE. Time-aware: late in the budget it stops handing out new parts."""
    info = run_build(work, quiet=True)
    if not info:
        return
    state = load_json(os.path.join(work, STATE)) or {}
    res = load_json(os.path.join(state["out"], "result.json")) or {}
    kg_dir = os.path.join(work, "kg")
    # the session began before `start` was run (loading the skill, looking at the input): PRE_START seconds
    # are assumed for that, so that the budget is not overrun by what this clock cannot see
    elapsed = int(time.time() - (state.get("started_epoch") or time.time())) + PRE_START
    have = {os.path.splitext(n)[0].lower() for n in os.listdir(kg_dir)} if os.path.isdir(kg_dir) else set()
    d = info["detail"]
    L = ["CHECKED: status %s | nodes %d | edges %d (%s) | refused %d | %d s used of 900" % (
        info["status"], info["nodes"], info["edges"],
        ", ".join("%s %d" % (k, v) for k, v in d["per_paper"].items()), len(d["rejected"]), elapsed)]
    order = part_order(state)
    pending = [part for part in order if part["name"].lower() not in have and not d["covered"].get(part["name"])]
    done_parts = len(order) - len(pending)
    pace = elapsed / float(max(1, done_parts))            # seconds this agent needs per part so far
    reserve = max(170.0, min(1.8 * pace, 300.0))          # for the query file and the closing answer
    # one part says little about the pace: it carries the start-up and any slow model call
    late = elapsed > 560 or (done_parts >= 2 and 900 - elapsed - reserve < pace)
    seen = set(state.get("refusals_shown") or [])
    fresh = [r for r in d["rejected"] if "%s|%s" % (r.get("at"), r["item"]) not in seen]
    if fresh:
        L.append("  LEFT OUT %d line(s) the text does not support (listed in the result with reasons), e.g.:"
                 % len(fresh))
        for r in fresh[:3]:
            L.append("    %s %s: %s" % (r.get("at") or "", r["item"][:44], r["reason"].split(";")[0][:110]))
        L.append("  This is final for those lines: do not rewrite them. For the next lines, name things as the "
                 "cited sentence names them.")
        state["refusals_shown"] = sorted(seen | {"%s|%s" % (r.get("at"), r["item"]) for r in fresh})
        save_json(os.path.join(work, STATE), state)
    if pending and not late:
        part = pending[0]
        label = part["name"].split("-")[0]
        L += ["", "NEXT PART %s (%d more after it). Its text:" % (part["name"], len(pending) - 1),
              "-----", part_text(part), "-----"]
        names = d["names"].get(label) or []
        if names:
            L.append("Names already in the graph for paper %s (use the same name for the same thing; a new name "
                     "only for a new thing): %s" % (label, "; ".join(n[:48] for n in names[:28])))
        L.append(write_now(os.path.join(kg_dir, part["name"] + ".txt"), part["name"]) + " Then run next again.")
        if pace > 105:
            L.append("Time is tight (%d s per part so far): write at most 8 lines, the most important relations "
                     "only." % pace)
    elif not d["agent_queries"] and "queries" not in have:
        if pending:
            L.append("TIME: %d s used; the unread parts (%s) are skipped and recorded as a limit." % (
                elapsed, ", ".join(p["name"] for p in pending)))
        L += ["", "NOT FINISHED: the graph is built, the status stays partial until the alignment, the conflicts "
                  "and the queries of this case are written.",
              "NOW write %s with:" % os.path.join(kg_dir, "queries.txt"),
              "  - M lines: `M same | name in one paper | name in the other paper | basis` for one concept "
              "under two names or in two papers, `M different | name | name | reason` for look-alikes that "
              "must stay apart (samples, controls, values and conditions of different papers always stay "
              "apart). Use node names or the papers' own wording; a name that is no node yet is looked up in "
              "the text.",
              "    merged by rule so far: %s" % ("; ".join(d["merged"][:8]) or "none"),
              "    look-alikes kept apart so far: %s" % ("; ".join(d["kept"][:6]) or "none"),
              "    DECIDE with one M line each (the same word in both papers; same quantity or method, or two "
              "different things?): %s" % ("; ".join(d["pending"][:6]) or "none open"),
              "    names inside one paper that may be one thing (M same makes them one node): %s"
              % ("; ".join(d["similar"]) or "none found"),
              "  - N lines for a concept of one paper that the other paper also names. Found in the text "
              "(copy the lines you judge to be the same thing; the script merges them with a logged basis):"] + \
             (["      " + h for h in d["cross_hints"]] or ["      (none found)"]) + [
              "  - C lines: statements that conflict or do not agree, inside one paper or between papers "
              "(different values for the same thing, a claim and its limitation, an abstract that says more than "
              "the results), each with the two sentences that disagree. Only real disagreements: two studies "
              "with different designs are not a conflict.",
              "    places to check inside one paper (write a C line only if the two really disagree): %s"
              % ("; ".join(d["inconsistency_hints"]) or "none found"),
              "  - X lines: what the task asks about but a paper does not report (say where you looked).",
              "  - at least 3 Q lines: question | query | answer with (REF) references, question and answer written in "
              "Chinese (names, numbers and units as in the paper). Take the questions from "
              "the task; if it lists none, ask about the key results and conditions of each paper, the shared "
              "and the look-alike concepts, and the comparative or causal claims. Every number in an answer "
              "must stand in a sentence the answer cites; say only what the cited sentences say.",
              "    metrics and results in the graph: %s" % ("; ".join(d["metrics"][:10]) or "none"),
              "Then run next again."]
    elif d["query_issues"] and not state.get("query_check_shown") and elapsed < 600:
        state["query_check_shown"] = True
        save_json(os.path.join(work, STATE), state)
        L += ["", "QUERY CHECK: the queries ran; these answers do not match the text or the graph:"]
        L += ["  " + x for x in d["query_issues"][:6]]
        L += ["A sentence of an answer whose numbers are not in the sentences it cites is left out of the result. "
              "NOW correct those Q lines once in %s: cite the sentence that holds the number, drop what the "
              "papers do not say, add the E line the answer needs, or set the status (partial, not_reported). "
              "Then run next again." % os.path.join(kg_dir, "queries.txt")]
    elif not state.get("reviewed") and elapsed < 420 and d["edge_lines"]:
        state["reviewed"] = True
        save_json(os.path.join(work, STATE), state)
        L += ["", "REVIEW your relations once against their quotes (%d edges):" % len(d["edge_lines"])]
        L += d["edge_lines"]
        L += ["For each line: does the quoted sentence itself state this relation, in this direction, about "
              "these two things, with this value? Look first at the lines marked (!...). Correct a wrong E line "
              "in its fragment file (swap the ends, change the relation, name the thing the sentence is about, "
              "cite the right sentence) or delete it; deleting a doubtful line is a good correction."]
        if d["similar"]:
            L.append("Names inside one paper that may be one thing: %s. For each pair that is the same thing add "
                     "to %s:  M same | first name | second name | why they are the same  (the script makes "
                     "them one node). Leave pairs that are different things."
                     % ("; ".join(d["similar"]), os.path.join(kg_dir, "queries.txt")))
        if d["orphans"]:
            L.append("Entities without a relation: %s. Add an E line for the important ones."
                     % ", ".join(d["orphans"][:8]))
        L.append("NOW make these corrections in one pass (skip what is right; do not rewrite lines the script "
                 "left out), then run next again.")
    elif pending and 900 - elapsed > max(200.0, min(pace, 240.0) + 120.0):
        part = pending[0]
        label = part["name"].split("-")[0]
        L += ["", "TIME ALLOWS A SKIPPED PART: %s (%d more skipped after it; %d s left). Its text:" % (
            part["name"], len(pending) - 1, 900 - elapsed), "-----", part_text(part), "-----"]
        names = d["names"].get(label) or []
        if names:
            L.append("Names already in the graph for paper %s (use the same name for the same thing): %s" % (
                label, "; ".join(n[:48] for n in names[:28])))
        L.append(write_now(os.path.join(kg_dir, part["name"] + ".txt"), part["name"]) + " Write at most 8 lines, the most "
                 "important relations only; the queries are run again by the script. Then run next again.")
    else:
        todo = d["todo"] if not late and not state.get("todo_shown") and elapsed < 600 else []
        if todo:
            state["todo_shown"] = True
            save_json(os.path.join(work, STATE), state)
            L += ["", "LAST ADDITIONS (once; most valuable first):"] + ["  - " + t for t in todo[:3]]
            L.append("NOW add these, then run next one more time. (about %d s left)" % max(0, 840 - elapsed))
        else:
            L += ["", "DONE: result.json, report.md and graph/ are saved in %s (status %s). Do not run more "
                      "commands or checks: the script has already verified every quote. Finish now with a short "
                      "summary of the status, the counts and the limits." % (state["out"], res.get("status"))]
    print("\n".join(L))


def cmd_next(a):
    next_step(os.path.abspath(a.work))


def cmd_check(a):
    state = load_json(os.path.join(a.work, STATE)) or {}
    out_dir = a.out or state.get("out") or "/app/output"
    res = load_json(os.path.join(out_dir, "result.json"))
    if res is None:
        print("result.json not found in %s; run kg.py build first" % out_dir)
        sys.exit(1 if a.strict else 0)
    text = {(p.sid, pid): p.text[pid] for p in load_papers(a.work, state) for pid in p.pids}
    total, bad = 0, []

    def walk(o, where):
        nonlocal total
        if isinstance(o, dict):
            if isinstance(o.get("quote"), str) and "paragraph_id" in o and "source_id" in o:
                total += 1
                if o["quote"] not in text.get((o["source_id"], o["paragraph_id"]), ""):
                    bad.append("%s: quote not verbatim in %s/%s" % (where, o["source_id"], o["paragraph_id"]))
            for k, v in o.items():
                walk(v, "%s.%s" % (where, k) if len(where) < 60 else where)
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, where)
    walk(res, "result")
    missing = [f["name"] for f in state.get("contract_fields") or [] if f["name"] not in res]
    report = {"quotes_checked": total, "quotes_not_verbatim": len(bad), "problems": bad[:20],
              "contract_fields_missing": missing, "case_id": res.get("case_id"), "status": res.get("status")}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    print("CHECK %s" % ("passed" if not bad and not missing else "found problems: fix the fragments and build again"))
    if a.strict and (bad or missing):
        sys.exit(1)


def emergency(work, out, tb):
    """A build that crashes still leaves a result.json that says so."""
    state = load_json(os.path.join(work, STATE), {}) or {}
    out_dir = state.get("out") or out
    path = os.path.join(out_dir, "result.json")
    if os.path.isfile(path):
        return
    res = {"case_id": state.get("case_id"), "status": "failed",
           "status_reason": "the skill script raised an error before a graph was built",
           "run_status": {"state": "failed", "reasons": ["script error: %s" % tb.strip().splitlines()[-1][:300]],
                          "limits": ["no graph was produced"],
                          "manual_takeover": "read the input directly and write the graph by hand"}}
    for f in state.get("contract_fields") or []:
        res.setdefault(f["name"], {"value": None, "status": "not_determined", "reason": "script error"})
    os.makedirs(out_dir, exist_ok=True)
    save_json(path, res)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("start", "next", "build", "check"):
        p = sub.add_parser(name)
        p.add_argument("--input", default="/input")
        p.add_argument("--work", default="/app/work")
        p.add_argument("--out", default=None, help="output folder; build and check take it from start")
        p.add_argument("--strict", action="store_true", help="exit 1 when check finds a problem")
    a = ap.parse_args(argv)
    if a.cmd == "start" and not a.out:
        a.out = "/app/output"
    try:
        {"start": cmd_start, "next": cmd_next, "build": cmd_build, "check": cmd_check}[a.cmd](a)
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 - never leave the case without a deliverable or with a failing exit code
        tb = traceback.format_exc()
        try:
            emergency(a.work, a.out or "/app/output", tb)
        except Exception:  # noqa: BLE001
            pass
        print("SCRIPT ERROR (the previous result.json is kept):\n" + tb[-1500:])
        sys.exit(2 if a.strict else 0)


if __name__ == "__main__":
    main()
