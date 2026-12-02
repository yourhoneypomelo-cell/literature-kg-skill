"""Run queries over the built graph. Every query returns its result subgraph with the evidence of each edge,
what stays undetermined per paper, and a status; an answer written by the agent is checked against the text."""
import re

from . import cues
from .build import claim_numbers, clip, has_number, split_claims, supported_number
from .textnorm import norm_key, plural_key, tokens

KINDS = ("neighbors", "relation", "compare", "path", "type", "shared", "conflicts", "search")
KIND_SYN = {"neighbour": "neighbors", "neighbours": "neighbors", "neighbor": "neighbors", "around": "neighbors",
            "relations": "relation", "edges": "relation", "predicate": "relation", "comparison": "compare",
            "compare_papers": "compare", "types": "type", "entity_type": "type", "cross_paper": "shared",
            "alignment": "shared", "merged": "shared", "conflict": "conflicts", "text": "search", "find": "search",
            "keyword": "search", "paths": "path"}
STATUSES = ("answered", "partial", "not_reported", "undetermined", "conflicting", "no_result")
_REF_TOKEN = re.compile(r"(?<![\w/.])([A-Za-z][\w\-]{0,40})[:：]([A-Za-z0-9][\w.\-]*\w)")


def refs_in(text, builder):
    """[(start, end, paper, paragraph_id, sentence or None)] for every LABEL:paragraph[.N] written in text."""
    out = []
    for m in _REF_TOKEN.finditer(text or ""):
        paper, pid, sent = builder.sentence_of(m.group(0))
        if paper is not None and pid:
            out.append((m.start(), m.end(), paper, pid, sent))
    return out


def best_sentence(text, claim):
    """The sentence of a paragraph that a claim most likely rests on: its numbers first, then its words."""
    nums = claim_numbers(claim)
    words = {w for w in tokens(claim) if len(w) > 3}
    best, score = None, -1
    for s, e in cues.sentences(text):
        low = text[s:e].lower()
        sc = 3 * sum(1 for n in nums if has_number(text[s:e], n)) + sum(1 for w in words if w in low)
        if sc > score:
            best, score = clip(text, s, e, 420), sc
    return best


DEFAULTS = [
    ("Which quantitative results does each paper report, for which sample or method and under which conditions?",
     "relation has_result,measured_by"),
    ("Which concepts are shared by the papers, and which look-alike terms are kept apart?", "shared"),
    ("Which comparative or effect claims does each paper make, with direction and conditions?",
     "relation outperforms,improves,reduces,causes,compared_with"),
    ("Which statements conflict, and what is not reported?", "conflicts"),
]


def find_nodes(graph, text):
    text = (text or "").strip().strip("'\"`")
    if not text:
        return []
    by_id = [n for n in graph["nodes"] if n["id"].lower() == text.lower()]
    if by_id:
        return by_id
    k, pk = norm_key(text), plural_key(text)
    hit = [n for n in graph["nodes"] if plural_key(n["name"]) == pk or norm_key(n["name"]) == k or
           any(norm_key(a) == k for a in n["aliases"])]
    if hit:
        return hit
    if len(k) >= 4:
        return [n for n in graph["nodes"] if k in norm_key(n["name"]) or any(k in norm_key(a) for a in n["aliases"])]
    return []


def parse_spec(spec):
    spec = (spec or "").strip()
    m = re.match(r"^([A-Za-z_]+)\b\s*[:：]?\s*(.*)$", spec)
    if not m:
        return "search", spec
    kind = m.group(1).lower()
    kind = KIND_SYN.get(kind, kind)
    if kind not in KINDS:
        return "search", spec
    return kind, m.group(2).strip()


def edge_view(e):
    return {k: e[k] for k in ("id", "subject", "subject_name", "predicate", "object", "object_name", "source_id",
                              "conditions", "attribution", "negated", "evidence_strength", "evidence")}


def node_view(n):
    return {"id": n["id"], "name": n["name"], "type": n["type"], "papers": n["papers"]}


def run_one(graph, kind, args, sids):
    nodes, edges, extra, notes = [], [], {}, []
    by_id = {n["id"]: n for n in graph["nodes"]}

    def touching(ids):
        return [e for e in graph["edges"] if e["subject"] in ids or e["object"] in ids]
    if kind == "neighbors":
        hit = find_nodes(graph, args)
        ids = {n["id"] for n in hit}
        edges = touching(ids)
        nodes = hit + [by_id[i] for e in edges for i in (e["subject"], e["object"]) if i not in ids]
    elif kind == "relation":
        preds, _, of = args.partition(" of ")
        if not of and " " in preds.strip() and "," not in preds:
            preds, of = preds.split(None, 1)
        want = {p.strip().lower().replace(" ", "_") for p in re.split(r"[,;/]", preds) if p.strip()}
        edges = [e for e in graph["edges"] if e["predicate"] in want or e["predicate_class"] in want]
        if of.strip():
            ids = {n["id"] for n in find_nodes(graph, of)}
            edges = [e for e in edges if e["subject"] in ids or e["object"] in ids]
        nodes = [by_id[i] for e in edges for i in (e["subject"], e["object"])]
    elif kind == "compare":
        hit = find_nodes(graph, args)
        heads = {norm_key(x) for n in hit for x in [n["name"]] + n["aliases"] if len(norm_key(x)) >= 2}
        hit = hit + [n for n in graph["nodes"] if n["type"] == "result" and n not in hit and any(
            norm_key(re.split(r"[\d(（]", n["name"], maxsplit=1)[0]).endswith(h) for h in heads)]
        ids = {n["id"] for n in hit}
        edges = touching(ids)   # the metric, its results, and what has those results; nothing further away
        nodes = hit + [by_id[i] for e in edges for i in (e["subject"], e["object"]) if i not in ids]
        notes.append("values and conditions are listed per paper and are not pooled across papers")
    elif kind == "path":
        parts = re.split(r"\s*(?:->|→|=>| to )\s*", args, maxsplit=1)
        a, b = (parts + [""])[:2]
        src, dst = find_nodes(graph, a), find_nodes(graph, b)
        if src and dst:
            goal = {n["id"] for n in dst}
            prev, frontier = {src[0]["id"]: None}, [src[0]["id"]]
            found = None
            while frontier and found is None:
                nxt = []
                for cur in frontier:
                    for e in touching({cur}):
                        other = e["object"] if e["subject"] == cur else e["subject"]
                        if other not in prev:
                            prev[other] = (cur, e)
                            nxt.append(other)
                            if other in goal:
                                found = other
                                break
                    if found:
                        break
                frontier = nxt
            while found is not None and prev[found] is not None:
                cur, e = prev[found]
                edges.insert(0, e)
                found = cur
            nodes = [by_id[i] for e in edges for i in (e["subject"], e["object"])]
            if not edges:
                notes.append("no path between the two entities in the graph")
    elif kind == "type":
        want = {t.strip().lower() for t in re.split(r"[,;/\s]+", args) if t.strip()}
        nodes = [n for n in graph["nodes"] if n["type"] in want]
    elif kind == "shared":
        extra["merged"] = graph["merged"]
        extra["kept_separate"] = graph["kept_separate"]
        nodes = [by_id[m["node_id"]] for m in graph["merged"] if m.get("node_id") in by_id]
        if not graph["merged"]:
            notes.append("no concept is merged across papers")
    elif kind == "conflicts":
        extra["conflicts"] = graph["conflicts"]
        extra["not_reported"] = graph["not_reported"]
        ids = {i for c in graph["conflicts"] for i in c.get("edges", [])}
        edges = [e for e in graph["edges"] if e["id"] in ids]
        if not graph["conflicts"]:
            notes.append("no conflicting statements were found among the extracted edges; this is not proof "
                         "that the papers agree")
    else:
        words = [w for w in tokens(args) if len(w) > 1]
        hit = find_nodes(graph, args)
        ids = {n["id"] for n in hit}

        def says(e):  # every search word is in the quote or in the names of the two ends
            hay = (e["evidence"][0]["quote"] + " " + e["subject_name"] + " " + e["object_name"]).lower()
            return bool(words) and all(w in hay for w in words)
        edges = [e for e in graph["edges"] if says(e)]
        edges += [e for e in touching(ids) if e not in edges]
        nodes = hit + [by_id[i] for e in edges for i in (e["subject"], e["object"]) if i not in ids]
    seen, uniq = set(), []
    for n in nodes:
        if n["id"] not in seen:
            seen.add(n["id"])
            uniq.append(n)
    per_paper = {s: sum(1 for e in edges if e["source_id"] == s) for s in sids}
    undetermined = []
    if kind in ("neighbors", "relation", "compare", "search") and (edges or uniq):
        for s in sids:
            if not per_paper[s] and not any(s in n["papers"] for n in uniq):
                undetermined.append({"source_id": s, "reason": "no evidence-bound statement for this query in %s" % s})
    return uniq, edges, extra, notes, per_paper, undetermined


def run_queries(graph, q_items, builder):
    sids = [p.sid for p in builder.papers]
    items = [dict(q, generated_by="agent") for q in q_items]
    have = {parse_spec(q.get("spec"))[0] for q in items}
    for fresh_only in (True, False):
        for question, spec in DEFAULTS:
            if len(items) >= 3:
                break
            if any(x["question"] == question for x in items) or (fresh_only and parse_spec(spec)[0] in have):
                continue
            items.append({"question": question, "spec": spec, "answer": "", "status": "",
                          "generated_by": "skill default (fewer than 3 queries were written)"})
    out = []
    for i, q in enumerate(items, 1):
        kind, args = parse_spec(q.get("spec"))
        if not (q.get("spec") or "").strip():
            kind, args = "search", " ".join(t for t in tokens(q["question"]) if len(t) > 4)[:80]
        nodes, edges, extra, notes, per_paper, undetermined = run_one(graph, kind, args, sids)
        checks, cited, answer_evidence, edits = [], [], [], []
        answer = (q.get("answer") or "").strip()
        graph_texts = [v["quote"] for e in edges for v in e["evidence"]] + [v["quote"] for n in nodes
                                                                            for v in by_evidence(graph, n["id"])]
        # ---- the written answer, claim by claim: every reference must name a paragraph of the input, and
        # every number must stand in (or follow from) the sentences the claim cites
        claims = [(c, refs_in(c, builder)) for c in split_claims(answer)]
        all_cited = [paper.text[pid] for _, refs in claims for _, _, paper, pid, _ in refs]
        kept, missing, cited_sents = [], [], []
        for claim, refs in claims:
            for m in _REF_TOKEN.finditer(claim):
                if not any(r[0] == m.start() for r in refs) and re.search(r"\d", m.group(2)) and \
                        builder.split_ref(m.group(0))[0] is not None:
                    checks.append("reference %s does not name a paragraph of the input" % m.group(0))
            own = [sent or paper.text[pid] for _, _, paper, pid, sent in refs]
            own_par = [paper.text[pid] for _, _, paper, pid, _ in refs]
            nums = claim_numbers(claim)
            lost = [n for n in nums if not supported_number(n, own_par + all_cited + graph_texts,
                                                           derive_from=own or own_par or all_cited)]
            if lost:
                missing += lost
                edits.append({"left_out": "one sentence of the written answer%s" % (
                    " that cited %s" % ", ".join(dict.fromkeys("%s:%s" % (p.sid, pid) for _, _, p, pid, _ in refs))
                    if refs else ""),
                    "reason": "its numbers are not in the cited sentences and do not follow from them, so "
                              "it is not part of the answer"})
                continue
            kept.append(claim)
            for _, _, paper, pid, sent in refs:
                if {"source_id": paper.sid, "paragraph_id": pid} not in cited:
                    cited.append({"source_id": paper.sid, "paragraph_id": pid})
                if sent is None:  # no sentence number: the sentence of the paragraph that fits the claim best
                    sent = best_sentence(paper.text[pid], claim)
                cited_sents.append((paper.sid, pid, sent))
                ev = {"source_id": paper.sid, "paragraph_id": pid, "quote": sent}
                if sent and ev not in answer_evidence and len(answer_evidence) < 24:
                    answer_evidence.append(ev)
        agent_notice = ""
        if edits:
            checks.append("%d sentence(s) of the written answer were left out: their numbers are not in the "
                          "cited text" % len(edits))
            agent_notice = "numbers not in the cited sentences: %s" % ", ".join(sorted(set(missing))[:8])
            answer = "".join(kept).strip()
        # ---- the relations stated by the very sentences the answer cites belong to its support
        by_id = {n["id"]: n for n in graph["nodes"]}
        added = 0

        def cites(e):
            for v in e["evidence"][:1]:
                for sid, pid, sent in cited_sents:
                    if (v["source_id"], v["paragraph_id"]) == (sid, pid) and sent and (
                            sent[:80] in v["quote"] or v["quote"][:80] in sent):
                        return True
            return False
        if kind in ("neighbors", "relation", "compare", "search", "path"):
            for e in graph["edges"]:
                if e not in edges and added < 12 and cites(e):
                    edges.append(e)
                    added += 1
                    for nid in (e["subject"], e["object"]):
                        if by_id[nid] not in nodes:
                            nodes.append(by_id[nid])
            if added:
                notes.append("%d relations were added to the result because the answer cites their sentences"
                             % added)
        declared = (q.get("status") or "").strip().lower().replace(" ", "_")
        if declared == "not_reported" and kind in ("neighbors", "relation", "compare", "search", "path", "type"):
            # the answer is that the papers do not report it: what the query returned does not state it either,
            # so only the relations of the sentences the answer points to are listed as its support
            found = (len(nodes), len(edges))
            edges = [e for e in edges if cites(e)] if kind != "type" else []
            keep = {nid for e in edges for nid in (e["subject"], e["object"])}
            nodes = [n for n in nodes if n["id"] in keep]
            notes.append("the query returned %d nodes and %d relations; none of them reports what is asked, so "
                         "they are not listed. The sentences that were checked are in answer_evidence" % found)
        if kind == "shared" and answer:
            low = answer.lower()
            for k in graph["kept_separate"]:
                if k["decided_by"] == "rule" and plural_key(k["a"]) == plural_key(k["b"]) and \
                        re.search(r"(?<![a-z])%s(?![a-z])" % re.escape(k["a"].lower()), low) and \
                        not re.search(r"(?:apart|separate|distinct|different|不合并|分开|区分)[^.;]{0,160}%s|%s[^.;]{0,160}"
                                      r"(?:apart|separate|distinct|different|不合并|分开|区分)"
                                      % (re.escape(k["a"].lower()), re.escape(k["a"].lower())), low):
                    checks.append("the answer speaks of '%s' as shared, but the graph keeps the two papers' '%s' "
                                  "apart (one common word, no stated basis): write  M same | %s | %s | basis  or "
                                  "say that they are kept apart" % (k["a"], k["a"], k["a"], k["b"]))
        per_paper = {s: sum(1 for e in edges if e["source_id"] == s) for s in sids}
        in_result = {e["source_id"] for e in edges} | {s for n in nodes for s in n["papers"]}
        absent = sorted({c["source_id"] for c in cited} - in_result)
        if absent and declared != "not_reported" and kind in ("compare", "relation", "neighbors", "search", "path"):
            checks.append("for %s the answer rests on the cited sentences (answer_evidence) only: no relation of "
                          "the graph states it; add the E line or say that the graph does not hold it"
                          % ", ".join(absent))
        undetermined = [u for u in undetermined if per_paper.get(u.get("source_id"), 0) == 0 and
                        u.get("source_id") not in {c["source_id"] for c in cited}]
        # the relations that state what the answer says come first; further matches of the query follow them
        backing = [e for e in edges if cites(e)]
        if backing and len(backing) < len(edges):
            edges = backing + [e for e in edges if e not in backing]
            notes.append("the first %d relations rest on sentences the answer cites; the other %d are further "
                         "matches of the query" % (len(backing), len(edges) - len(backing)))
        limit = max(20, len(backing))
        if len(edges) > limit:
            notes.append("the query matched %d relations; %d are listed" % (len(edges), limit))
            edges = edges[:limit]
            keep = {nid for e in edges for nid in (e["subject"], e["object"])}
            nodes = [n for n in nodes if n["id"] in keep]

        def clean_ref(m):
            paper, pid = builder.paragraph_of(m.group(0))
            return "%s:%s" % (paper.sid, pid) if paper and pid else m.group(0)

        def one_each(m):  # "(A:p3.1, A:p3.4)" names one paragraph twice once the sentence numbers are gone
            parts = [x.strip() for x in re.split(r"\s*[;；,，]\s*|\s+(?:and|vs\.?|versus|to)\s+", m.group(1))
                     if x.strip()]
            if parts and all(_REF_TOKEN.fullmatch(x) for x in parts):
                return "(%s)" % "; ".join(dict.fromkeys(parts))
            return m.group(0)
        answer = re.sub(r"\(([^()]*)\)", one_each, _REF_TOKEN.sub(clean_ref, answer))
        if answer and kind == "shared" and q["generated_by"] == "agent":
            answer += " [Graph record: merged across papers: %s; kept apart: %s.]" % (
                ", ".join(m["names"][0] for m in graph["merged"][:10]) or "none",
                "; ".join("%s / %s" % (k["a"], k["b"]) for k in graph["kept_separate"][:8]) or "none")
        if answer and kind == "conflicts" and q["generated_by"] == "agent":
            answer += " [Graph record: %d conflict(s) and %d not-reported item(s) are listed with their " \
                      "evidence in this result.]" % (len(graph["conflicts"]), len(graph["not_reported"]))
        if answer and kind == "compare" and len(in_result | {c["source_id"] for c in cited}) > 1 and not re.search(
                r"not pooled|not compar|不可比|不能直接比较|不合并|分开|different (?:devices|samples|conditions|cells)",
                answer, re.I):
            answer += " [Values come from different papers, samples and conditions; they are listed side by " \
                      "side and are not pooled or ranked.]"
        has_result = bool(edges or nodes or extra.get("merged") or extra.get("kept_separate") or
                          extra.get("conflicts") or extra.get("not_reported"))
        status = (q.get("status") or "").strip().lower().replace(" ", "_")
        if status not in STATUSES:
            status = ""
        if not status:
            status = "answered" if (has_result or cited) else "no_result"
        if status == "answered" and not has_result and not cited:
            status = "no_result"
            checks.append("the graph holds no evidence for this query; this is not a negative finding")
        if status == "answered" and edits:
            # a sentence whose number no cited text holds was left out: what remains stands as partial when
            # it has evidence, otherwise nothing is established
            status = "partial" if (edges or nodes or cited) else "undetermined"
        source = "agent"
        if edits:
            source = "agent; %d unsupported sentence(s) left out by the skill (see answer_edits)" % len(edits)
        if not answer:
            source = "composed by the skill from the result edges" + (
                " (no sentence of the written answer was supported)" if edits else "")
            parts = []
            for s in sids:
                mine = [e for e in edges if e["source_id"] == s][:5]
                if mine:
                    parts.append("%s: %s" % (s, "; ".join("%s %s%s %s [%s]" % (
                        e["subject_name"], "does not " if e["negated"] else "", e["predicate"], e["object_name"],
                        e["evidence"][0]["paragraph_id"]) for e in mine)))
            if extra.get("merged") is not None:
                parts.append("merged across papers: %s; kept apart: %s" % (
                    ", ".join(m["names"][0] for m in extra["merged"][:8]) or "none",
                    ", ".join("%s / %s" % (k["a"], k["b"]) for k in extra["kept_separate"][:6]) or "none"))
            if extra.get("conflicts") is not None:
                parts.append("conflicts: %d; not reported: %s" % (
                    len(extra["conflicts"]), "; ".join(x["item"] for x in extra["not_reported"][:6]) or "none"))
            answer = " | ".join(parts) or "no result in the graph"
        res = {"id": "Q%d" % i, "question": q["question"], "kind": kind, "params": args, "status": status,
               "answer": answer, "answer_source": source, "generated_by": q["generated_by"],
               "cited_paragraphs": cited, "answer_evidence": answer_evidence, "checks": checks,
               "result": {"nodes": [node_view(n) for n in nodes], "edges": [edge_view(e) for e in edges]},
               "edges_per_paper": per_paper, "undetermined": undetermined, "notes": notes}
        if edits:
            res["answer_edits"] = edits
            res["_notice"] = agent_notice   # for the agent's console only; removed before result.json is written
        res["result"].update(extra)
        out.append(res)
    return out


def by_evidence(graph, node_id):
    n = next((x for x in graph["nodes"] if x["id"] == node_id), None)
    return n["evidence"] if n else []
