#!/usr/bin/env python3
"""kgcheck: checker of the lean literature knowledge graph skill (standard library only, Python 3.8+).

    python3 kgcheck.py inventory --input /input --work /app/work [--out /app/output]
    python3 kgcheck.py build --work /app/work [--out DIR] [--parts DIR] [--input DIR]

inventory  verifies each paper file against the manifest sha256, writes papers/<source_id>.txt with
           "[paragraph_id] text" per paragraph, lists the output_contract fields and writes a partial result.json.
build      merges parts/*.json, checks every quote byte-exactly against its paragraph, writes result.json,
           graph.json, nodes.csv, edges.csv and report.md and prints a numbered defect list. The status is success
           only when no defect is left.
"""
import argparse
import csv
import functools
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
from difflib import SequenceMatcher

VERSION = "3.0.0"
INSTANCE = {"sample", "result", "dataset", "condition", "conclusion", "cohort", "group", "arm", "device",
            "population", "value", "finding", "measurement"}
RESULT_TYPES = {"result", "value", "finding", "measurement"}
LOCATOR_NOTE = ("locators are the organizer's paragraph ids (source_id + paragraph_id); they are not PDF page "
                "numbers and no page number is claimed")
NOT_AVAILABLE = ["figure and image pixels", "supplementary files", "underlying raw clinical or experimental data"]
MANIFESTS = ("corpus-manifest.json", "corpus_manifest.json", "manifest.json")
SKIP_FILES = {"case.json", "task.md", "result.json", "readme.md"} | set(MANIFESTS)
PAPER_EXT = (".json", ".xml", ".nxml")

# ==== text =========================================================================================

_TRANS = {ord(c): "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u2043\ufe63\uff0d"}
_TRANS.update({ord(c): "'" for c in "\u2018\u2019\u201a\u201b\u2032\u00b4`"})
_TRANS.update({ord(c): '"' for c in "\u201c\u201d\u201e\u201f\u2033\u00ab\u00bb"})
_TRANS.update({ord(c): None for c in "\u00ad\u200b\u200c\u200d\u2060\ufeff"})
_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z(\[\"\u201c\u4e00-\u9fff])|(?<=[\u3002\uff01\uff1f\uff1b])\s*(?=\S)")
_NO_BREAK = re.compile(r"(?:\bet al|\be\.g|\bi\.e|\bFigs?|\bEqs?|\bRefs?|\bvs|\bca|\bapprox|\bNo|\bDr|\bProf|\bSec|"
                       r"\bTab|\bvol|\bcf|\bresp|\bSuppl?|\betc)\.$", re.I)
_NUM = re.compile(r"(?<![\w.])[-+\u2212]?\d+(?:[.,]\d+)*(?:\.\d+)?")
CITED = re.compile(r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]|\bet al\.|\b(?:previous(?:ly)?|prior|earlier) (?:stud|work|report)|"
                   r"\bha(?:s|ve) been (?:reported|shown|demonstrated)", re.I)
_CMP = (r"(?:higher|lower|greater|larger|smaller|more|less|better|worse|stronger|weaker|faster|slower|longer|"
        r"shorter|increased|decreased|elevated|reduced|enriched|depleted)")
RANK = re.compile(r"^(?:outperforms?|exceeds?|surpass(?:es)?|superior_to|beats?|(?:\w+_)?%s(?:_\w+)?_than)$" % _CMP)
IN_GROUP = re.compile(r"^(?:\w+_)?%s(?:_\w+)?_(?:in|for|at|under|with|among)$" % _CMP)
CONTROL = re.compile(r"\b(?:control|untreated|pristine|blank|vehicle|placebo|sham|naive|baseline|reference|"
                     r"wild[- ]?type|unvaccinated|unexposed|pure|bare)\b", re.I)
ARM_WORDS = re.compile(r"\b(?:group|arm|cohort|device|film|sample|control|placebo|patients?|mice|rats?|"
                       r"participants?|subjects?)\b", re.I)
COMPARE = re.compile(r"\bthan\b|\bversus\b|\bvs\.?|compared (?:to|with)|relative to|\bwhereas\b|\bwhile\b", re.I)


def norm_text(s):
    s = unicodedata.normalize("NFKC", str(s if s is not None else "")).translate(_TRANS)
    return re.sub(r"\s+", " ", s).strip()


def nkey(s):
    return re.sub(r"[\W_]+", "", norm_text(s).casefold())


@functools.lru_cache(maxsize=8192)
def _loose(text):
    """Case-folded NFKC text with unified dashes and quote marks and single spaces, plus the source index of each
    character, so that a loose match can be cut back out of the original characters."""
    out, idx, space = [], [], True
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).translate(_TRANS):
            if c.isspace():
                if space:
                    continue
                c, space = " ", True
            else:
                space = False
            for cc in c.casefold():
                out.append(cc)
                idx.append(i)
    return "".join(out), tuple(idx)


def find_loose(quote, text):
    """The exact substring of text that quote matches up to case, spacing, dashes and quote marks, or None."""
    q = _loose(quote)[0].strip()
    t, idx = _loose(text)
    k = t.find(q) if len(q) >= 8 else -1
    return text[idx[k]:idx[k + len(q) - 1] + 1] if k >= 0 else None


def mentions(text, names):
    """True when one of names stands in text as whole words (a plural s is allowed)."""
    t = _loose(text)[0]
    for n in names:
        k = _loose(str(n))[0].strip()
        for m in re.finditer(re.escape(k), t) if len(k) >= 2 else []:
            a, b = m.start(), m.end() + (t[m.end():m.end() + 1] == "s")
            if (a == 0 or not t[a - 1].isalnum()) and (b == len(t) or not t[b].isalnum()):
                return True
    return False


def is_abbrev(s):
    s = norm_text(s)
    return 2 <= len(s) <= 12 and " " not in s and sum(1 for c in s if c.isupper()) >= 2


def sentences(text):
    """(start, end) spans of the sentences of text."""
    spans, pos = [], 0
    for m in _SENT_SPLIT.finditer(text):
        head = text[pos:m.start()]
        if _NO_BREAK.search(text[max(pos, m.start() - 10):m.start()]) or len(head) < 12 or \
                head.count("(") > head.count(")") or head.count("[") > head.count("]"):
            continue
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


def sentence_around(text, start, end):
    """The sentence, or run of sentences, of text that the span [start, end) touches."""
    spans = [(s, e) for s, e in sentences(text) if s < end and e > start] or [(0, len(text))]
    return text[spans[0][0]:spans[-1][1]].strip()


def numbers(s):
    return [m.group(0).lstrip("+").replace("\u2212", "-").replace(",", "") for m in _NUM.finditer(s or "")]


def has_number(text, num):
    """True when num stands in text as a whole number (11 is not in 20.11, 0.5 is not in 10.5)."""
    t = (text or "").replace(",", "").replace("\u2212", "-")
    for m in re.finditer(re.escape(num.lstrip("-")), t):
        before, after = t[max(0, m.start() - 1):m.start()], t[m.end():m.end() + 2]
        if not (before and (before.isdigit() or before == ".")) and not (
                after[:1].isdigit() or (after[:1] == "." and after[1:2].isdigit())):
            return True
    return False


def pub(x):
    """x without the private keys (those starting with _) that the checks use."""
    if isinstance(x, dict):
        return {k: pub(v) for k, v in x.items() if not k.startswith("_")}
    return [pub(v) for v in x] if isinstance(x, list) else x


# ==== corpus =======================================================================================

TEXT_KEYS = ("text", "content", "paragraph", "para_text", "body", "value")
PID_KEYS = ("paragraph_id", "para_id", "paragraphId", "pid", "anchor", "locator", "id")
SID_KEYS = ("source_id", "paper_id", "doc_id", "sourceId", "paperId")
INLINE = {"sentences", "spans", "xrefs", "refs", "citations", "formulas", "entities", "runs"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, obj):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def _first(d, keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip():
            return str(v).strip()
    return None


def json_paragraphs(obj):
    """Paragraph dicts {paragraph_id, section, text, source_id} found anywhere in a JSON document."""
    out = []

    def walk(node, sid, section):
        if isinstance(node, list):
            for v in node:
                walk(v, sid, section)
        elif isinstance(node, dict):
            sid = _first(node, SID_KEYS) or sid
            section = _first(node, ("section", "section_title", "heading")) or section
            text = next((node[k] for k in TEXT_KEYS if isinstance(node.get(k), str) and len(node[k].strip()) >= 15),
                        None)
            pid = _first(node, PID_KEYS)
            if text and pid and not any(k not in INLINE and isinstance(v, list) and v and isinstance(v[0], dict)
                                        for k, v in node.items()):
                out.append({"paragraph_id": pid, "section": section or "", "text": text, "source_id": sid})
                return
            for v in node.values():
                walk(v, sid, section)
    walk(obj, None, "")
    return out


def _authors(v):
    v = re.split(r";| and ", v) if isinstance(v, str) else v if isinstance(v, list) else []
    return [str(a.get("name") if isinstance(a, dict) else a).strip() for a in v
            if (a.get("name") if isinstance(a, dict) else str(a).strip())]


def _xml_text(s):
    return norm_text(html.unescape(re.sub(r"<[^>]+>", "", s or "")))


def load_file(path):
    """(metadata, paragraphs, locator type) of a JSON material file; a publisher XML gives its metadata only
    (DOI, title, authors), because the organizer's paragraph ids live in the JSON files."""
    if path.lower().endswith(".json"):
        obj = read_json(path)
        meta = {k: str(obj[k]) if k != "authors" else _authors(obj[k]) for k in ("doi", "title", "journal", "license",
                                                                                 "authors") if obj.get(k)} \
            if isinstance(obj, dict) else {}
        return meta, json_paragraphs(obj), "organizer paragraph id"
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        x = f.read()
    doi = re.search(r'<article-id[^>]*pub-id-type="doi"[^>]*>(.*?)</article-id>', x, re.S)
    title = re.search(r"<article-title[^>]*>(.*?)</article-title>", x, re.S)
    authors = []
    for attrs, body in re.findall(r"<contrib\b([^>]*)>(.*?)</contrib>", x, re.S):
        s, g = re.search(r"<surname>(.*?)</surname>", body, re.S), re.search(r"<given-names[^>]*>(.*?)<", body, re.S)
        if s and ("author" in attrs or "contrib-type" not in attrs):
            authors.append((_xml_text(g.group(1)) + " " if g else "") + _xml_text(s.group(1)))
    return {"doi": _xml_text(doi.group(1)) if doi else None, "title": _xml_text(title.group(1)) if title else None,
            "authors": authors}, [], "none (metadata only)"


def _same_paper(paper, meta, paras):
    doi = str(meta.get("doi") or "").strip().lower()
    if doi and doi == str(paper.get("doi") or "").strip().lower():
        return True
    a, b = ({nkey(p["text"])[:120] for p in x} for x in (paper["paragraphs"], paras))
    return bool(a and b) and len(a & b) / float(min(len(a), len(b))) > 0.5


def load_corpus(input_dir, case=None):
    """{papers, notes, errors, files}: every paper with its paragraphs, checked against the manifest."""
    rep = {"papers": [], "notes": [], "errors": [], "files": []}
    for root, dirs, names in os.walk(input_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rep["files"] += [os.path.relpath(os.path.join(root, n), input_dir).replace("\\", "/") for n in sorted(names)]
    files, papers, entries, used = rep["files"], rep["papers"], [], set()
    mrel = next((f for f in files if os.path.basename(f).lower() in MANIFESTS), None)
    try:
        m = read_json(os.path.join(input_dir, mrel)) if mrel else []
        entries = (m.get("papers") or m.get("documents") or m.get("sources") or []) if isinstance(m, dict) else m
    except (ValueError, OSError) as e:
        rep["errors"].append("%s unreadable: %s" % (mrel, e))
    if not mrel:
        rep["notes"].append("no corpus manifest: every paper file in the input is read as one paper")
    for i, e in enumerate([x for x in entries if isinstance(x, dict)]):
        sid = _first(e, SID_KEYS + ("id",)) or "paper-%s" % chr(65 + i)
        fname = str(e.get("file") or e.get("path") or e.get("filename") or "")
        rel = next((f for f in files if fname and os.path.basename(f) == os.path.basename(fname)), None)
        p = {"source_id": sid, "doi": e.get("doi"), "title": e.get("title"), "authors": _authors(e.get("authors")),
             "license": e.get("license"), "file": rel or fname, "sha256_manifest": e.get("sha256"),
             "paragraphs": [], "alternate_files": [], "locator_type": "organizer paragraph id"}
        papers.append(p)
        if not rel:
            rep["errors"].append("%s: file %r named in the manifest is missing" % (sid, fname))
            continue
        used.add(rel)
        p["sha256"] = sha256(os.path.join(input_dir, rel))
        p["sha256_ok"] = (p["sha256"] == str(p["sha256_manifest"]).lower()) if p["sha256_manifest"] else None
        if p["sha256_ok"] is False:
            rep["errors"].append("%s: sha256 of %s does not match the manifest" % (sid, rel))
        try:
            meta, paras, p["locator_type"] = load_file(os.path.join(input_dir, rel))
        except Exception as ex:  # noqa: BLE001 - report the file and go on
            rep["errors"].append("%s: %s unreadable (%s)" % (sid, rel, ex))
            continue
        if len({q.get("source_id") for q in paras if q.get("source_id")}) > 1:
            paras = [q for q in paras if q.get("source_id") == sid]
        p.update({k: v for k, v in meta.items() if v and not p.get(k)}, paragraphs=paras)
        if not paras:
            rep["errors"].append("%s: kgcheck found no JSON paragraphs in %s; read that file directly and cite its "
                                 "own locators" % (sid, rel))
    for rel in files:
        base = os.path.basename(rel).lower()
        if rel in used or base in SKIP_FILES:
            continue
        if not base.endswith(PAPER_EXT):
            rep["notes"].append("%s: not read by kgcheck (it reads JSON paragraph files and publisher XML metadata)"
                                % rel)
            continue
        try:
            meta, paras, loc = load_file(os.path.join(input_dir, rel))
        except Exception as ex:  # noqa: BLE001
            rep["notes"].append("%s unreadable (%s); not used" % (rel, ex))
            continue
        groups = {}
        for q in paras:
            groups.setdefault(q.get("source_id"), []).append(q)
        twin = next((p for p in papers if p["paragraphs"] and _same_paper(p, meta, paras)), None)
        if len([g for g in groups if g]) > 1 and any(p["paragraphs"] for p in papers):
            known = {p["source_id"]: {q["paragraph_id"]: q["text"] for q in p["paragraphs"]} for p in papers}
            same = sum(1 for q in paras if known.get(q.get("source_id"), {}).get(q["paragraph_id"]) == q["text"])
            rep["notes"].append("%s is an aggregate index of %d paragraphs (%s); %d are identical to the paper files, "
                                "so it is an index, not a separate paper" % (rel, len(paras), ", ".join(
                                    "%s %d" % (g, len(v)) for g, v in groups.items()), same))
        elif len([g for g in groups if g]) > 1:
            papers += [{"source_id": str(g), "file": rel, "paragraphs": v, "alternate_files": [], "authors": [],
                        "locator_type": loc} for g, v in groups.items()]
            rep["notes"].append("papers taken from the aggregate index %s" % rel)
        elif twin:
            took = [k for k in ("doi", "title", "authors") if meta.get(k) and not twin.get(k)]
            twin.update({k: meta[k] for k in took})
            twin["alternate_files"].append(rel)
            rep["notes"].append("%s is %s in another format (same DOI or text), not a separate paper%s" % (
                rel, twin["source_id"], "; %s taken from it" % ", ".join(took) if took else ""))
        elif not entries and paras:
            papers.append(dict(meta, source_id=os.path.splitext(os.path.basename(rel))[0], file=rel, paragraphs=paras,
                               alternate_files=[], locator_type=loc, authors=meta.get("authors") or []))
        else:
            rep["notes"].append("%s is not listed in the manifest; not used as a paper" % rel)
    papers.sort(key=lambda p: 0 if "primary" in str(p.get("file")).lower() else 1)
    for i, p in enumerate(papers):
        p["label"], seen = chr(65 + i) if i < 26 else "P%d" % i, {}
        for q in p["paragraphs"]:
            q.pop("source_id", None)
            seen[q["paragraph_id"]] = seen.get(q["paragraph_id"], 0) + 1
            q["paragraph_id"] += "#%d" % seen[q["paragraph_id"]] if seen[q["paragraph_id"]] > 1 else ""
    if case and papers:
        papers[0].update({k: case[k] for k in ("doi", "title", "authors") if case.get(k) and not papers[0].get(k)})
        rep["notes"].append("root DOI, title and authors of case.json belong to %s only" % papers[0]["source_id"])
    if len([p for p in papers if p["paragraphs"]]) < 2:
        rep["notes"].append("fewer than 2 papers with text: cross-paper alignment is limited")
    return rep


# ==== contract =====================================================================================

# (section, cues) in order: a cue fits the start of a word of the field name; "_" or Chinese cues fit anywhere
ROUTES = [(t, tuple(c.split())) for t, c in (
    ("run_status", "run_status execution_status exec_status"), ("status", "status"),
    ("kept_separate", "non_merge nonmerge not_merge kept separate distinct do_not_merge keep_apart \u4e0d\u5408\u5e76"),
    ("alignment", "align decision \u5bf9\u9f50"), ("merged", "merge \u5408\u5e76"), ("conflicts", "conflict \u51b2\u7a81"),
    ("queries", "quer question answer \u67e5\u8be2"),
    ("uncertainty", "boundar uncertain unreport not_report unknown undetermin \u4e0d\u786e\u5b9a \u672a\u62a5\u544a"),
    ("evidence", "evidence citation quote provenance \u8bc1\u636e"), ("sources", "source paper document corpus \u6765\u6e90"),
    ("nodes", "node entit \u8282\u70b9 \u5b9e\u4f53"), ("edges", "edge relation triple \u5173\u7cfb \u8fb9"),
    ("knowledge_graph", "graph"), ("change_log", "change increment update history \u53d8\u66f4 \u589e\u91cf"),
    ("limits", "limit \u9650\u5236"), ("verification", "verif valid check \u6838\u9a8c \u81ea\u67e5"),
    ("artifacts", "artifact export file output \u4ea7\u7269"), ("method", "method workflow pipeline approach \u65b9\u6cd5"),
    ("summary", "summary overview report \u6458\u8981"), ("issues", "error warning degrad pending human takeover"),
    ("runtime", "runtime budget timing"), ("change_log", "log"))]
STATUS_WORDS = {
    "success": ("success", "succeeded", "ok", "complete", "completed", "done", "\u6210\u529f", "\u5b8c\u6210"),
    "partial": ("partial", "partial_success", "partially_complete", "incomplete", "\u90e8\u5206\u5b8c\u6210"),
    "failed": ("failed", "unable_to_determine", "unable", "insufficient_evidence", "input_error", "error", "refused",
               "\u65e0\u6cd5\u5224\u65ad", "\u5931\u8d25"),
}


def contract_fields(case):
    """[{name, note, enum}] from an output_contract given as a dict, a list or a JSON schema."""
    oc = next((case[k] for k in ("output_contract", "outputContract", "output_schema", "required_outputs",
                                 "output_fields", "result_schema", "contract")
               if isinstance(case, dict) and case.get(k) is not None), None)
    out = []

    def add(name, note="", enum=None):
        name = str(name).strip().strip("`*")
        if name and not any(f["name"] == name for f in out):
            out.append({"name": name, "note": note if isinstance(note, str) else json.dumps(note, ensure_ascii=False),
                        "enum": enum})
    if isinstance(oc, dict) and (isinstance(oc.get("properties"), dict) or isinstance(oc.get("required"), list)):
        props = oc.get("properties") if isinstance(oc.get("properties"), dict) else {}
        for name in list(oc.get("required") or []) + list(props):
            spec = props.get(name) if isinstance(props.get(name), dict) else {}
            add(name, spec.get("description", ""), spec.get("enum"))
    elif isinstance(oc, dict):
        for name, spec in oc.items():
            if isinstance(spec, dict):
                add(name, spec.get("description") or spec.get("desc") or "", spec.get("enum"))
            else:
                add(name, spec if isinstance(spec, str) else "")
    elif isinstance(oc, list):
        for x in oc:
            if isinstance(x, dict):
                add(x.get("name") or x.get("field") or x.get("key") or "", x.get("description") or "", x.get("enum"))
            else:
                add(x)
    elif isinstance(oc, str):
        for m in re.finditer(r"`([A-Za-z_][\w.]*)`", oc):
            add(m.group(1))
    return out


def route(name):
    """The section of the result that a contract field name asks for, or None."""
    k = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()).strip("_")
    words = k.split("_")
    if k in ("case_id", "caseid", "id", "case", "case_identifier"):
        return "case_id"
    if k in ("state", "run_state", "kg"):
        return "run_status" if k != "kg" else "knowledge_graph"
    for target, cues in ROUTES:
        if any((c in k) if ("_" in c or not c.isascii()) else any(t.startswith(c) for t in words) for c in cues):
            return target
    return None


def status_word(state, field):
    """Our state in the vocabulary that the contract lists for its status field, when it lists one."""
    vocab = list(field.get("enum") or []) if field else []
    if not vocab and field:
        vocab = re.findall(r"[A-Za-z_]{2,}|[\u4e00-\u9fff]{2,}", (field.get("note") or "").split("\uff0c")[0])
    return next((c for c in vocab if str(c).lower() in STATUS_WORDS[state]), state)


# ==== build ========================================================================================

PART_KEYS = {"nodes": ("nodes", "entities"), "edges": ("edges", "relations"), "merges": ("merges", "merged"),
             "kept_apart": ("kept_apart", "kept_separate", "keep_apart", "not_merged", "non_merges"),
             "conflicts": ("conflicts",), "not_reported": ("not_reported", "unreported"), "queries": ("queries",)}
CHECKS = [("part", "every part file is valid JSON"), ("paper", "every record names a known paper"),
          ("quote", "every quote is a byte-exact substring of the cited paragraph"), ("id", "ids are unique"),
          ("end", "edges, merges and queries refer to known nodes of their paper"),
          ("number", "every number in a result name or query answer is in the cited sentence"),
          ("than", "comparison edges follow the side of 'than' in their sentence"),
          ("arms", "two arms of one paper are neither aliases nor merged"),
          ("instance", "samples, results, cohorts and conditions are not merged across papers"),
          ("basis", "every merge has a basis and every kept-apart record a reason"),
          ("conflict", "every conflict keeps both sentences"),
          ("query", "every answered query names the nodes or edges it used"),
          ("contract", "every output_contract field has content"), ("queries", "at least 3 queries")]
ORDER = {k: i for i, (k, _) in enumerate(CHECKS)}


class Build:
    def __init__(self, corpus):
        self.papers = [p for p in corpus["papers"] if p["paragraphs"]]
        self.para = {(p["source_id"], q["paragraph_id"]): q for p in self.papers for q in p["paragraphs"]}
        self.defects, self.repairs, self.changes, self.part_files = [], [], [], []
        self.nodes, self.alias, self.edges, self.edge_by_id, self.extra = {}, {}, [], {}, {}
        self.merged, self.kept, self.refused, self.conflicts, self.not_reported, self.queries = [], [], [], [], [], []
        self.quotes, self.has_findings = [0, 0], False

    def bad(self, kind, where, msg):
        self.defects.append({"kind": kind, "where": where, "message": msg})

    def paper(self, sid):
        return next(p for p in self.papers if p["source_id"] == sid)

    def paper_of(self, ref):
        low = str(ref or "").strip().lower()
        for p in self.papers:
            lab = p["label"].lower()
            if low and low in (p["source_id"].lower(), lab, "paper-" + lab, "paper " + lab, "paper_" + lab,
                               str(p.get("doi") or "").lower()):
                return p["source_id"]
        return None

    # ---- evidence ---------------------------------------------------------------------------------
    def anchor(self, rec, where):
        """Evidence of a record, checked against the paragraph it cites; None when its paper is unknown."""
        sid = self.paper_of(rec.get("paper") or rec.get("source_id") or rec.get("source"))
        pid = str(rec.get("paragraph_id") or rec.get("paragraph") or "").strip().strip("[]")
        if ":" in pid and self.paper_of(pid.split(":", 1)[0]):
            sid, pid = self.paper_of(pid.split(":", 1)[0]), pid.split(":", 1)[1]
        if sid is None:
            return self.bad("paper", where, "unknown paper %r; use one of %s" % (
                rec.get("paper"), ", ".join(p["source_id"] for p in self.papers)))
        quote = str(rec.get("quote") or "").strip()
        if len(quote) > 1 and quote[0] + quote[-1] in ('""', "\u201c\u201d"):
            quote = quote[1:-1].strip()
        ev, para = {"source_id": sid, "paragraph_id": pid, "quote": quote, "_ok": False, "_s": ""}, \
            self.para.get((sid, pid))
        self.quotes[0] += 1
        if not quote:
            self.bad("quote", where, "no quote: copy one sentence of [%s %s]" % (sid, pid))
            return ev
        if para is not None and quote in para["text"]:
            return self._ok(ev, para, quote)
        exact = find_loose(quote, para["text"]) if para is not None else None
        if exact:
            self.repairs.append("%s: quote set to the exact characters of [%s %s]" % (where, sid, pid))
            return self._ok(ev, para, exact)
        paras = self.paper(sid)["paragraphs"]
        hits = [(q, quote) for q in paras if quote in q["text"]] or \
            [(q, x) for q, x in ((q, find_loose(quote, q["text"])) for q in paras) if x]
        if len(hits) == 1:
            self.repairs.append("%s: paragraph_id %r corrected to %r, where the quote stands" % (
                where, pid, hits[0][0]["paragraph_id"]))
            ev["paragraph_id"] = hits[0][0]["paragraph_id"]
            return self._ok(ev, *hits[0])
        if hits:
            msg = "the quote stands in several paragraphs (%s); cite one of them" % ", ".join(
                q["paragraph_id"] for q, _ in hits[:5])
        else:
            msg = ("quote not found verbatim in [%s %s]" if para is not None else
                   "paragraph [%s %s] does not exist and the quote is not verbatim anywhere in that paper") % (sid, pid)
            near = self.closest(quote, sid, pid)
            msg += '; closest sentence [%s]: "%s"' % near if near else ""
        self.bad("quote", where, msg)
        return ev

    def anchors(self, recs, where):
        return [ev for ev in (self.anchor(r, where) for r in recs or [] if isinstance(r, dict)) if ev]

    def _ok(self, ev, para, quote):
        k = para["text"].find(quote)
        ev.update(quote=quote, _ok=True, _s=sentence_around(para["text"], k, k + len(quote)),
                  _sec=para.get("section") or "")
        self.quotes[1] += 1
        return ev

    def closest(self, quote, sid, pid):
        q, best = _loose(quote)[0], (0.0, None, "")
        for p in sorted(self.paper(sid)["paragraphs"], key=lambda p: p["paragraph_id"] != pid):
            for s, e in sentences(p["text"]):
                sm = SequenceMatcher(None, q, _loose(p["text"][s:e])[0], autojunk=False)
                cover = sum(m.size for m in sm.get_matching_blocks() if m.size >= 4) / float(len(q) or 1)
                if cover > best[0]:
                    best = (cover, p["paragraph_id"], p["text"][s:e])
        return (best[1], best[2][:300]) if best[0] >= 0.3 else None

    # ---- parts ------------------------------------------------------------------------------------
    def run(self, folder):
        recs = {k: [] for k in PART_KEYS}
        for name in sorted(os.listdir(folder)) if folder and os.path.isdir(folder) else []:
            if not name.lower().endswith(".json"):
                continue
            try:
                obj = read_json(os.path.join(folder, name))
            except (ValueError, OSError) as e:
                self.bad("part", name, "not valid JSON (%s); fix the file" % e)
                continue
            self.part_files.append(name)
            if isinstance(obj, list):
                obj = {"nodes": [x for x in obj if isinstance(x, dict) and "subject" not in x],
                       "edges": [x for x in obj if isinstance(x, dict) and "subject" in x]}
            if not isinstance(obj, dict):
                self.bad("part", name, 'a part file holds one JSON object such as {"nodes": [...], "edges": [...]}')
                continue
            for k, keys in PART_KEYS.items():
                for x in [x for kk in keys if isinstance(obj.get(kk), list) for x in obj[kk]]:
                    recs[k].append((name, x if isinstance(x, dict) else {"item": str(x)}))
            self.extra.update(obj.get("extra") if isinstance(obj.get("extra"), dict) else {})
            self.has_findings = self.has_findings or any(k in obj for k in ("queries", "conflicts", "not_reported"))
        for f, d in recs["nodes"]:
            self.add_node(f, d)
        self.join_duplicates()
        for f, d in recs["merges"]:
            self.merge(f, d)
        for f, d in recs["kept_apart"]:
            self.keep_apart(f, d)
        self.check_aliases()
        for f, d in recs["edges"]:
            self.add_edge(f, d)
        self.check_results()
        for i, (f, d) in enumerate(recs["conflicts"]):
            self.add_conflict(f, d, i)
        for f, d in recs["not_reported"]:
            self.not_reported.append({"paper": self.paper_of(d.get("paper")) or str(d.get("paper") or "*"),
                                      "item": str(d.get("item") or d.get("what") or ""),
                                      "where_looked": str(d.get("where_looked") or d.get("note") or "")})
        for i, (f, d) in enumerate(recs["queries"]):
            self.add_query(f, d, i)

    # ---- nodes and alignment ------------------------------------------------------------------------
    def rid(self, ref):
        r, n = str(ref if ref is not None else "").strip(), 0
        while r in self.alias and n < 50:
            r, n = self.alias[r], n + 1
        return r

    def find_node(self, ref, sid=None):
        """The node with this id, or else the only node of paper sid (any paper when None) with this name."""
        if self.rid(ref) in self.nodes:
            return self.nodes[self.rid(ref)]
        k = nkey(ref)
        hits = [n for n in self.nodes.values() if k and (sid is None or sid in n["papers"]) and
                k in [nkey(x) for x in [n["name"]] + n["aliases"]]]
        return hits[0] if len(hits) == 1 else None

    def add_node(self, f, d):
        nid, name = str(d.get("id") or "").strip(), norm_text(d.get("name"))
        where = "%s node %s" % (f, nid or name or "?")
        if not nid or not name:
            return self.bad("id", where, "a node needs an id and a name")
        ev = self.anchor(d, where)
        if ev is None:
            return
        al = d.get("aliases") or []
        al = [norm_text(x) for x in (re.split(r"[;\uff1b]", al) if isinstance(al, str) else al)]
        typ = re.sub(r"[^a-z_]", "", str(d.get("type") or "").lower().replace(" ", "_").replace("-", "_"))
        n = {"id": nid, "type": typ or "concept", "name": name, "aliases": [x for x in al if x and nkey(x) != nkey(name)],
             "papers": [ev["source_id"]], "evidence": [ev], "_part": f}
        old = self.nodes.get(nid)
        if old and (nkey(old["name"]) != nkey(name) or ev["source_id"] not in old["papers"]):
            return self.bad("id", where, "id %s already names %r in %s; give this node its own id" % (
                nid, old["name"], "/".join(old["papers"])))
        if old:
            self._absorb(old, n)
        else:
            self.nodes[nid] = n

    def _absorb(self, keep, other):
        known = [(x["source_id"], x["paragraph_id"], x["quote"]) for x in keep["evidence"]]
        keep["evidence"] += [v for v in other["evidence"] if (v["source_id"], v["paragraph_id"], v["quote"]) not in known]
        for a in [other["name"]] + other["aliases"]:
            if nkey(a) not in [nkey(x) for x in [keep["name"]] + keep["aliases"]]:
                keep["aliases"].append(a)
        keep["papers"] += [p for p in other["papers"] if p not in keep["papers"]]
        if other["id"] != keep["id"]:
            self.alias[other["id"]] = keep["id"]
            self.nodes.pop(other["id"], None)

    def join_duplicates(self):
        seen = {}
        for nid in list(self.nodes):
            n = self.nodes[nid]
            k = (n["papers"][0], n["type"], nkey(n["name"]))
            if k in seen:
                self._absorb(self.nodes[seen[k]], n)
                self.changes.append("node %s joined into %s: same name and type in %s" % (nid, seen[k], k[0]))
            else:
                seen[k] = nid

    def arm_like(self, n):
        return n["type"] in INSTANCE or bool(ARM_WORDS.search(n["name"]))

    def distinct_arms(self, x, y, sid):
        """True when two names of one paper are different groups: one is a control and the other is not, or a
        sentence of the paper names both as the two sides of a comparison."""
        if nkey(x) == nkey(y):
            return False
        if bool(CONTROL.search(x)) != bool(CONTROL.search(y)):
            return True
        if is_abbrev(x) or is_abbrev(y):
            return False
        for p in self.paper(sid)["paragraphs"]:
            if mentions(p["text"], [x]) and mentions(p["text"], [y]):
                if any(COMPARE.search(p["text"][s:e]) and mentions(p["text"][s:e], [x]) and
                       mentions(p["text"][s:e], [y]) for s, e in sentences(p["text"])):
                    return True
        return False

    def _ends(self, d, keys=("a", "b")):
        ids = d.get("nodes") or d.get("names") or [d.get(k) for k in keys if d.get(k)]
        return ids if isinstance(ids, list) else [ids]

    def merge(self, f, d):
        ids = self._ends(d)
        where = "%s merge %s" % (f, " + ".join(str(x) for x in ids))
        found = [self.find_node(x) for x in ids]
        if len(ids) < 2 or None in found:
            return self.bad("end", where, "a merge needs two or more known node ids%s" % "".join(
                ": unknown %s" % x for x, n in zip(ids, found) if n is None))
        uniq = [n for i, n in enumerate(found) if n["id"] not in [m["id"] for m in found[:i]]]
        if len(uniq) < 2:
            return
        basis, names = str(d.get("basis") or d.get("reason") or "").strip(), [n["name"] for n in uniq]
        papers = sorted({p for n in uniq for p in n["papers"]})
        inst = [n for n in uniq if n["type"] in INSTANCE]
        problem = None if basis else ("basis", "a merge needs a basis (why the names are the same concept)")
        if len(papers) > 1 and inst:
            problem = ("instance", "%s: samples, results, cohorts and conditions never merge across papers; record "
                                   "them under kept_apart" % ", ".join("%s (%s)" % (n["name"], n["type"]) for n in inst))
        for i, a in enumerate(uniq):
            for b in uniq[i + 1:]:
                shared = [p for p in a["papers"] if p in b["papers"]]
                if not problem and shared and self.arm_like(a) and self.arm_like(b) and \
                        self.distinct_arms(a["name"], b["name"], shared[0]):
                    problem = ("arms", "'%s' and '%s' are two arms of %s (control and treated, or the two sides of a "
                                       "comparison); keep them apart" % (a["name"], b["name"], shared[0]))
        if problem:
            self.refused.append({"names": names, "papers": papers, "why": problem[1]})
            return self.bad(problem[0], where, problem[1])
        extra = self.anchors(d.get("quotes") or d.get("evidence"), where)
        for n in uniq[1:]:
            self._absorb(uniq[0], n)
        per = [next(x for x in extra + uniq[0]["evidence"] if x["source_id"] == p) for p in papers]
        self.merged.append({"node_id": uniq[0]["id"], "names": names, "papers": papers, "basis": basis,
                            "evidence": pub(per), "scope": "same concept only; samples, conditions and values stay "
                                                           "with their own paper"})
        self.changes.append("merged %s into %s (%s)" % (", ".join(n["id"] for n in uniq[1:]), uniq[0]["id"],
                                                        ", ".join(papers)))

    def keep_apart(self, f, d):
        ids, reason = self._ends(d), str(d.get("reason") or d.get("basis") or "").strip()
        where = "%s kept_apart %s" % (f, " / ".join(str(x) for x in ids))
        if len(ids) < 2 or not reason:
            return self.bad("basis", where, "a kept-apart record needs two nodes or names and a reason")
        found = [self.find_node(x) for x in ids]
        self.kept.append({"names": [n["name"] if n else str(x) for x, n in zip(ids, found)],
                          "node_ids": [n["id"] if n else None for n in found], "kind": str(d.get("kind") or ""),
                          "papers": sorted({p for n in found if n for p in n["papers"]}), "reason": reason,
                          "evidence": [pub(n["evidence"][0]) for n in found if n]})

    def check_aliases(self):
        for n in self.nodes.values():
            for a in n["aliases"] if self.arm_like(n) else []:
                if any(self.distinct_arms(n["name"], a, p) for p in n["papers"]):
                    self.bad("arms", "%s node %s" % (n["_part"], n["id"]), "alias '%s' is another arm than '%s' "
                             "(control and treated, or the two sides of a comparison); give it its own node" % (
                                 a, n["name"]))

    # ---- edges and checks ---------------------------------------------------------------------------
    def add_edge(self, f, d):
        eid = str(d.get("id") or "").strip() or "%s-e%d" % (f.rsplit(".", 1)[0], len(self.edges) + 1)
        where = "%s edge %s" % (f, eid)
        if eid in self.edge_by_id:
            return self.bad("id", where, "edge id %s is used twice" % eid)
        pred = re.sub(r"[^a-z0-9]+", "_", str(d.get("predicate") or d.get("relation") or "").lower()).strip("_")
        ev = self.anchor(d, where)
        if ev is None:
            return
        sid, ends = ev["source_id"], []
        for role in ("subject", "object"):
            n = self.find_node(d.get(role), sid)
            if n is None:
                self.bad("end", where, "%s %r is not a node id (nor a node name of %s)" % (role, d.get(role), sid))
            elif sid not in n["papers"]:
                self.bad("end", where, "%s %s belongs to %s, the edge cites %s; declare it in %s and merge if it is "
                                       "the same concept" % (role, n["id"], "/".join(n["papers"]), sid, sid))
                n = None
            ends.append(n)
        if not pred:
            self.bad("end", where, "the edge has no predicate")
        if None in ends or not pred:
            return
        if ends[0]["id"] == ends[1]["id"]:
            return self.bad("end", where, "subject and object are the same node %s" % ends[0]["id"])
        sent = ev["_s"] or ev["quote"]
        attr = str(d.get("attribution") or "").lower() or ("cited" if CITED.search(sent) else "background" if re.search(
            r"(?i)introduc|background", ev.get("_sec", "")) else "author")
        cert = str(d.get("certainty") or "stated").lower()
        e = {"id": eid, "subject": ends[0]["id"], "predicate": pred, "object": ends[1]["id"], "source_id": sid,
             "paragraph_id": ev["paragraph_id"], "quote": ev["quote"], "conditions": d.get("conditions") or "",
             "attribution": attr, "certainty": cert, "evidence_strength": "weak" if attr in ("cited", "background")
             else "moderate" if cert in ("hedged", "possible", "suggested", "uncertain") else "strong",
             "quote_verified": ev["_ok"], "_s": ev["_s"]}
        self.edges.append(e)
        self.edge_by_id[eid] = e
        if ev["_ok"]:
            self.check_than(e, ends, sent, where)

    def check_than(self, e, ends, sent, where):
        m = re.search(r"(?i)\bthan\b", sent)
        if not m:
            return
        head, tail = sent[:m.start()], sent[m.end():]
        s, o = ([n["name"]] + n["aliases"] for n in ends)
        if IN_GROUP.match(e["predicate"]) and mentions(tail, o) and not mentions(head, o):
            self.bad("than", where, "'%s' stands after 'than', so the sentence compares against it; '%s %s %s' "
                                    "reverses the sentence: point the edge to the group named before 'than'" % (
                                        ends[1]["name"], ends[0]["name"], e["predicate"], ends[1]["name"]))
        elif RANK.match(e["predicate"]) and mentions(tail, s) and not mentions(head, s) and mentions(head, o):
            self.bad("than", where, "subject '%s' stands after 'than' and '%s' before it; the ranking is reversed "
                                    "(the subject is the side named before 'than')" % (ends[0]["name"], ends[1]["name"]))

    def check_results(self):
        for n in self.nodes.values():
            cited = " ".join(v["_s"] for v in n["evidence"] if v["_ok"])
            miss = [x for x in numbers(n["name"]) if not has_number(cited, x)] if n["type"] in RESULT_TYPES else []
            if miss and cited:
                self.bad("number", "%s node %s" % (n["_part"], n["id"]), "number(s) %s in the result name '%s' are "
                         "not in the cited sentence" % (", ".join(miss), n["name"]))

    def add_conflict(self, f, d, i):
        cid = str(d.get("id") or "C%d" % (i + 1))
        where = "%s conflict %s" % (f, cid)
        sides = self.anchors(d.get("sides") or d.get("evidence"), where)
        if len(sides) < 2:
            self.bad("conflict", where, "a conflict needs both sentences: two sides with paper, paragraph_id, quote")
        papers = sorted({v["source_id"] for v in sides})
        self.conflicts.append({"id": cid, "description": str(d.get("description") or ""), "papers": papers,
                               "scope": "within one paper" if len(papers) == 1 else "across papers",
                               "sides": pub(sides), "handling": "both statements kept with their quotes; no value "
                                                                "is pooled"})

    def _strip_refs(self, text):
        ids = set(self.nodes) | set(self.alias) | set(self.edge_by_id) | {q["id"] for q in self.queries} | \
            {pid for _, pid in self.para} | {p["source_id"] for p in self.papers}
        for x in sorted((x for x in ids if len(x) >= 2), key=len, reverse=True):
            text = text.replace(x, " ")
        return re.sub(r"(?i)\b(?:fig(?:ure)?s?|tables?|eqs?|equations?|sections?|refs?|Q)\.?\s*\d+[a-z]?\b", " ", text)

    def add_query(self, f, d, i):
        qid = str(d.get("id") or "Q%d" % (i + 1))
        where, nodes, edges = "%s query %s" % (f, qid), [], []
        for x in d.get("nodes") or []:
            n = self.find_node(x)
            if n is None:
                self.bad("end", where, "node %r is not in the graph" % x)
            nodes += [n] if n and n not in nodes else []
        for x in d.get("edges") or []:
            e = self.edge_by_id.get(str(x))
            if e is None:
                self.bad("end", where, "edge %r is not in the graph" % x)
            edges += [e] if e and e not in edges else []
        extra = self.anchors(d.get("evidence"), where)
        ids = {n["id"] for n in nodes} | {e["subject"] for e in edges} | {e["object"] for e in edges}
        sub = edges + [e for e in self.edges if e not in edges and e["subject"] in ids and e["object"] in ids]
        answer = str(d.get("answer") or "").strip()
        status = str(d.get("status") or "").strip().lower() or ("answered" if ids and answer else "no_result")
        if status == "answered" and not (ids or extra):
            self.bad("query", where, "answered without the node or edge ids it used")
        cited = " ".join([v["_s"] or v["quote"] for n in nodes for v in n["evidence"]] +
                         [e["_s"] or e["quote"] for e in sub] + [v["_s"] or v["quote"] for v in extra])
        miss = sorted({x for x in numbers(self._strip_refs(answer)) if not re.fullmatch(r"-?\d", x)
                       and not has_number(cited, x)})
        if miss:
            self.bad("number", where, "number(s) %s in the answer are not in the sentences of the nodes and edges it "
                                      "uses; cite them or drop the numbers" % ", ".join(miss))
        self.queries.append({
            "id": qid, "question": str(d.get("question") or ""), "status": status, "answer": answer,
            "query": str(d.get("query") or "the listed nodes and edges, and every edge among those nodes"),
            "result_subgraph": {"nodes": [{"id": n["id"], "name": n["name"], "type": n["type"], "papers": n["papers"]}
                                          for n in self.nodes.values() if n["id"] in ids],
                                "edges": [edge_out(self, e) for e in sub]},
            "evidence": pub(extra + [v for n in nodes for v in n["evidence"]])[:30],
            "undetermined": str(d.get("undetermined") or d.get("cannot_determine") or "")})


# ==== output =======================================================================================

def node_out(n):
    v = n["evidence"][0]
    return dict(pub(n), scope="instance" if n["type"] in INSTANCE else "concept", source_id=v["source_id"],
                paragraph_id=v["paragraph_id"], quote=v["quote"], quote_verified=all(x["_ok"] for x in n["evidence"]))


def edge_out(b, e):
    return dict(pub(e), subject_name=b.nodes[e["subject"]]["name"], object_name=b.nodes[e["object"]]["name"],
                direction="subject -> object")


def assemble(inv, corpus, b, fields, history, stage):
    """result.json: case_id, status and a short overview first, then every contract field, then the rest."""
    mapping = {f["name"]: "extra" if f["name"] in b.extra else route(f["name"]) or "unmapped" for f in fields}
    if stage == "build":
        for name in [k for k, v in mapping.items() if v == "unmapped"]:
            b.bad("contract", "contract field " + name, "no section of the graph fits this field; write its value "
                                                        "under \"extra\" in parts/findings.json")
        if len(b.queries) < 3:
            b.bad("queries", "findings.json", "%d queries; write at least 3 with question, answer, the node and edge "
                  "ids used and status%s" % (len(b.queries), "" if b.has_findings else " (expected until "
                                                                                       "findings.json is written)"))
    b.defects.sort(key=lambda x: ORDER.get(x["kind"], 99))
    defects = ["%d. [%s] %s: %s" % (i + 1, d["kind"], d["where"], d["message"]) for i, d in enumerate(b.defects)]
    kinds = {}
    for d in b.defects:
        kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
    if not b.papers:
        state, reasons = "failed", ["no paper text could be read from the input"] + corpus["errors"]
    elif stage == "inventory":
        state, reasons = "partial", ["inventory only: no graph parts have been built yet"]
    else:
        reasons = (["%d open defect(s): %s" % (len(defects), ", ".join("%s %d" % kv for kv in kinds.items()))]
                   if defects else []) + ([] if b.nodes and b.edges else ["the graph has no nodes or no edges"])
        state = "partial" if reasons else "success"
    word = status_word(state, next((f for f in fields if route(f["name"]) == "status"), None))
    limits = [LOCATOR_NOTE, "not available in the input: " + ", ".join(NOT_AVAILABLE),
              "nodes and edges are extracted by the agent; the script checks quotes, ids, numbers, the side of 'than' "
              "and arms, not the full meaning of every relation"] + ["input: " + x for x in corpus["errors"]]
    nodes, edges, papers = [node_out(n) for n in b.nodes.values()], [edge_out(b, e) for e in b.edges], corpus["papers"]
    count = lambda key, xs: {k: sum(1 for x in xs if x[key] == k) for k in sorted({x[key] for x in xs})}  # noqa: E731
    per = {p["source_id"]: {"nodes": sum(1 for n in nodes if p["source_id"] in n["papers"]),
                            "edges": sum(1 for e in edges if e["source_id"] == p["source_id"])} for p in papers}
    summary = {"papers": len(papers), "nodes": len(nodes), "edges": len(edges), "node_types": count("type", nodes),
               "relation_types": count("predicate", edges), "evidence_strength": count("evidence_strength", edges),
               "per_paper": per, "merged": len(b.merged), "kept_apart": len(b.kept), "conflicts": len(b.conflicts),
               "queries": len(b.queries)}
    sources = [{k: v for k, v in dict(
        {k: p.get(k) for k in ("source_id", "label", "doi", "title", "authors", "journal", "license", "file",
                               "sha256", "sha256_ok", "alternate_files", "locator_type")},
        paragraphs=len(p["paragraphs"]), locator_note=LOCATOR_NOTE, metadata_from="corpus manifest and this paper's "
        "own files; root DOI, title and authors of case.json belong to the first paper only").items()
        if v not in (None, "", [])} for p in papers]
    runtime = {"seconds_since_inventory": int(time.time() - (inv.get("started") or time.time())),
               "builds": len(history)}
    sec = {"case_id": inv.get("case_id"), "status": word, "sources": sources, "nodes": nodes, "edges": edges,
           "run_status": {"state": state, "status": word, "reasons": reasons, "defects": len(defects),
                          "limits": limits, "runtime": runtime, "manual_takeover": "none needed" if state == "success"
                          else "fix the defects in verification.defects in /app/work/parts/*.json, then run "
                               "kgcheck.py build again"},
           "knowledge_graph": {"summary": summary, "nodes": nodes, "edges": edges},
           "alignment": {"policy": "concepts merge across papers only with a stated basis; samples, results, cohorts, "
                                   "datasets and conditions stay per paper; a merge says the concept is the same, "
                                   "never that samples, conditions or values are", "merged": b.merged,
                         "kept_apart": b.kept, "refused_merges": b.refused},
           "merged": b.merged, "kept_separate": b.kept, "queries": b.queries,
           "conflicts": b.conflicts or [{"description": "no conflict was recorded; this is not proof that the papers "
                                                        "agree", "sides": []}],
           "uncertainty": {"locator": LOCATOR_NOTE, "not_reported": b.not_reported,
                           "undetermined": [{"query": q["id"], "status": q["status"], "note": q["undetermined"]}
                                            for q in b.queries if q["status"] != "answered" or q["undetermined"]],
                           "conflicts": [c["description"] for c in b.conflicts],
                           "weaker_evidence": [{k: e[k] for k in ("id", "attribution", "certainty", "evidence_strength")}
                                               for e in edges if e["evidence_strength"] != "strong"],
                           "unverified_quotes": [x["id"] for x in nodes + edges if not x["quote_verified"]],
                           "open_defects": defects[:40], "not_available": NOT_AVAILABLE},
           "evidence": [dict(v, of=n["id"], kind="node") for n in nodes for v in n["evidence"]] +
                       [{"of": e["id"], "kind": "edge", "source_id": e["source_id"], "paragraph_id": e["paragraph_id"],
                         "quote": e["quote"]} for e in edges],
           "change_log": {"policy": "node and edge ids are kept across builds; new parts or papers add ids; merges, "
                                    "joined duplicates and repaired citations are listed", "builds": history[-10:],
                          "merges_and_joins": b.changes, "repairs": b.repairs},
           "verification": {"checks": [{"check": c, "passed": k not in kinds} for k, c in CHECKS],
                            "quotes_checked": b.quotes[0], "quotes_verbatim": b.quotes[1], "defects": defects,
                            "repairs": b.repairs},
           "limits": limits, "summary": summary, "runtime": runtime,
           "artifacts": ["result.json", "graph.json", "nodes.csv", "edges.csv", "report.md"],
           "method": {"skill": "literature-kg-lean", "version": VERSION, "workflow": "the agent writes part files per "
                      "paper; kgcheck.py merges them and checks quotes byte-exactly, ids, numbers, 'than', arms and "
                      "the contract"},
           "issues": {"defects": defects, "input_errors": corpus["errors"]}}
    result = {"case_id": sec["case_id"], "status": word, "status_reason": "; ".join(reasons) or "no defect left",
              "overview": {"note": "short summary; the full graph, every quote and every check follow",
                           "papers": [{"source_id": p["source_id"], "title": str(p.get("title") or "")[:140],
                                       "nodes": per[p["source_id"]]["nodes"], "edges": per[p["source_id"]]["edges"]}
                                      for p in papers],
                           "graph": {"nodes": len(nodes), "edges": len(edges), "relation_types": summary["relation_types"]},
                           "alignment": {"merged": [" = ".join(m["names"]) + ": " + m["basis"][:120] for m in b.merged],
                                         "kept_apart": [" / ".join(k["names"]) + ": " + k["reason"][:120] for k in b.kept]},
                           "conflicts": len(b.conflicts), "not_reported": len(b.not_reported),
                           "queries": [{k: q[k] if k != "answer" else q[k][:300] for k in ("id", "question", "status",
                                                                                           "answer")} for q in b.queries],
                           "checks": {"quotes_verbatim": "%d of %d" % (b.quotes[1], b.quotes[0]),
                                      "defects": len(defects)}}}
    for name, t in mapping.items():
        result[name] = b.extra[name] if t == "extra" else sec[t] if t in sec else {
            "value": None, "status": "not_determined", "reason": "no section of the graph fits this field name"}
    held = set(mapping.values())
    for key in ("run_status", "sources", "knowledge_graph", "alignment", "conflicts", "queries", "uncertainty",
                "change_log", "verification"):
        if key not in result and key not in held and not (key == "knowledge_graph" and {"nodes", "edges"} <= held) \
                and not (key == "alignment" and {"merged", "kept_separate"} <= held):
            result[key] = sec[key]
    result["contract_mapping"] = mapping
    return result, defects


def write_outputs(out, result, b, corpus, defects):
    os.makedirs(out, exist_ok=True)
    nodes, edges = [node_out(n) for n in b.nodes.values()], [edge_out(b, e) for e in b.edges]
    write_json(os.path.join(out, "result.json"), result)
    write_json(os.path.join(out, "graph.json"), {"nodes": nodes, "edges": edges, "merged": b.merged, "kept_apart": b.kept,
                                                 "conflicts": b.conflicts, "not_reported": b.not_reported,
                                                 "queries": b.queries})
    for name, rows, cols in (("nodes.csv", nodes, ("id", "type", "name", "aliases", "scope", "papers", "source_id",
                                                   "paragraph_id", "quote")),
                             ("edges.csv", edges, ("id", "subject", "subject_name", "predicate", "object",
                                                   "object_name", "source_id", "paragraph_id", "conditions",
                                                   "attribution", "certainty", "evidence_strength", "quote"))):
        with open(os.path.join(out, name), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows([["; ".join(r[c]) if isinstance(r[c], list) else r[c] for c in cols] for r in rows])
    L = ["# Knowledge graph report", "", "Case `%s`. Status: **%s**. %s" % (
        result["case_id"], result["status"], result["status_reason"]), "", "Locators: %s." % LOCATOR_NOTE, "",
        "| paper | source_id | DOI | title | paragraphs | nodes | edges |", "| --- | --- | --- | --- | --- | --- | --- |"]
    L += ["| %s | %s | %s | %s | %d | %d | %d |" % (
        p["label"], p["source_id"], p.get("doi") or "-", str(p.get("title") or "-")[:70], len(p["paragraphs"]),
        sum(1 for n in nodes if p["source_id"] in n["papers"]), sum(1 for e in edges if e["source_id"] == p["source_id"]))
        for p in corpus["papers"]] + ["", "## Queries", ""]
    for q in b.queries:
        L += ["### %s %s" % (q["id"], q["question"]), "", "Status: **%s**. %s" % (q["status"], q["answer"]), ""] + \
            ['- %s `%s` %s `%s` [%s %s]: "%s"' % (e["id"], e["subject_name"], e["predicate"], e["object_name"],
                                                 e["source_id"], e["paragraph_id"], e["quote"][:200])
             for e in q["result_subgraph"]["edges"][:12]] + [""]
    L += ["## Alignment", ""] + (["- Merged %s (%s). Basis: %s" % (" = ".join(m["names"]), ", ".join(m["papers"]),
                                                                     m["basis"]) for m in b.merged] +
                                 ["- Kept apart %s. %s" % (" / ".join(k["names"]), k["reason"]) for k in b.kept]
                                 or ["- None recorded."])
    L += ["", "## Conflicts", ""] + (["- %s (%s): %s" % (c["id"], c["scope"], c["description"]) for c in b.conflicts]
                                     or ["- None recorded; this is not proof that the papers agree."])
    L += ["", "## Not reported", ""] + (["- %s: %s (looked: %s)" % (x["paper"], x["item"], x["where_looked"])
                                         for x in b.not_reported] or ["- Nothing recorded."])
    L += ["", "## Defects", ""] + (defects or ["None."]) + [""]
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(L))


# ==== commands =====================================================================================

def _load(input_dir):
    try:
        case, err = read_json(os.path.join(input_dir, "case.json")), None
    except (OSError, ValueError) as e:
        case, err = {}, "case.json unreadable: %s" % e
    corpus = load_corpus(input_dir, case)
    corpus["errors"][:0] = [err] if err else []
    return case, corpus, contract_fields(case)


def cmd_inventory(a):
    case, corpus, fields = _load(a.input)
    pdir, parts = os.path.join(a.work, "papers"), os.path.join(a.work, "parts")
    for d in (pdir, parts, a.out):
        os.makedirs(d, exist_ok=True)
    sha = {True: "verified", False: "MISMATCH", None: "not given"}
    written = []
    for p in corpus["papers"]:
        L = ["# %s (paper %s) from %s" % (p["source_id"], p["label"], p.get("file")),
             "# DOI %s | sha256 %s | %d paragraphs" % (p.get("doi") or "-", sha[p.get("sha256_ok")], len(p["paragraphs"])),
             "# Title: %s" % (p.get("title") or "-"),
             '# Cite as "paper": "%s", "paragraph_id": the id in brackets; copy quotes exactly from the text after it.'
             % p["source_id"], ""]
        section = None
        for q in p["paragraphs"]:
            if q.get("section") and q["section"] != section:
                section = q["section"]
                L += ["", "## " + section]
            L.append("[%s] %s" % (q["paragraph_id"], q["text"]))
        written.append(os.path.join(pdir, re.sub(r"[^\w.-]+", "_", p["source_id"]) + ".txt"))
        with open(written[-1], "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(L) + "\n")
    ipath = os.path.join(a.work, "inventory.json")
    inv = {"version": VERSION, "case_id": case.get("case_id") or case.get("id"), "input": os.path.abspath(a.input),
           "out": os.path.abspath(a.out), "started": read_json(ipath).get("started") if os.path.isfile(ipath) else None,
           "papers": [{k: p.get(k) for k in ("source_id", "label", "doi", "title", "file", "sha256_ok",
                                             "alternate_files")} for p in corpus["papers"]],
           "notes": corpus["notes"], "errors": corpus["errors"], "task_md": os.path.isfile(os.path.join(a.input, "task.md")),
           "contract_fields": [dict(f, maps_to=route(f["name"])) for f in fields]}
    inv["started"] = inv["started"] or time.time()
    write_json(ipath, inv)
    print("kgcheck %s inventory: case %s" % (VERSION, inv["case_id"]))
    print("papers (root DOI, title and authors belong to the first paper only):")
    for p in corpus["papers"]:
        print("  %s %-10s %-26s sha256 %-9s %3d paragraphs  %s  %s" % (
            p["label"], p["source_id"], p.get("file"), sha[p.get("sha256_ok")], len(p["paragraphs"]),
            p.get("doi") or "-", str(p.get("title") or "")[:70]))
    print("\n".join(["  note: " + x for x in corpus["notes"]] + ["  ERROR: " + x for x in corpus["errors"]]))
    print("contract fields (%d): %s" % (len(fields), ", ".join("%s->%s" % (f["name"], route(f["name"]) or "extra")
                                                              for f in fields)))
    if any(n.endswith(".json") for n in os.listdir(parts)):
        print("parts already exist in %s: result.json left as it is; run build" % parts)
    else:
        b = Build(corpus)
        result, _ = assemble(inv, corpus, b, fields, [], "inventory")
        write_outputs(a.out, result, b, corpus, [])
        written.append(os.path.join(a.out, "result.json") + " (status %s: inventory only)" % result["status"])
    print("wrote: " + ", ".join(written))
    print("NEXT: read %s/<source_id>.txt and write %s/<paper>-1.json (step 1 of SKILL.md)" % (pdir, parts))
    return 0


def cmd_build(a):
    ipath = os.path.join(a.work, "inventory.json")
    if not os.path.isfile(ipath):
        print("no %s: run inventory first" % ipath)
        return 2
    inv = read_json(ipath)
    out = a.out or inv.get("out") or "/app/output"
    case, corpus, fields = _load(a.input or inv["input"])
    b = Build(corpus)
    b.run(a.parts or os.path.join(a.work, "parts"))
    hpath = os.path.join(a.work, "history.json")
    hist = read_json(hpath) if os.path.isfile(hpath) else {"builds": [], "ids": []}
    ids = list(b.nodes) + list(b.edge_by_id)
    entry = {"build": len(hist["builds"]) + 1, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "parts": b.part_files,
             "nodes": len(b.nodes), "edges": len(b.edges), "new_ids": [x for x in ids if x not in hist["ids"]][:60],
             "retired_ids": [x for x in hist["ids"] if x not in ids and x not in b.alias][:60]}
    result, defects = assemble(inv, corpus, b, fields, hist["builds"] + [entry], "build")
    entry["defects"] = len(defects)
    write_json(hpath, {"builds": hist["builds"] + [entry], "ids": ids})
    write_outputs(out, result, b, corpus, defects)
    print("kgcheck build %d for %s: %d papers, %d nodes, %d edges, %d merged, %d kept apart, %d conflicts, %d queries"
          % (entry["build"], inv.get("case_id"), len(b.papers), len(b.nodes), len(b.edges), len(b.merged),
             len(b.kept), len(b.conflicts), len(b.queries)))
    print("parts: %s\nquotes: %d of %d verbatim; repairs: %d" % (", ".join(b.part_files) or "none", b.quotes[1],
                                                                b.quotes[0], len(b.repairs)))
    print("\n".join("  repaired: " + r for r in b.repairs[:8]) or "  no repairs")
    print("result.json: %s (status %s)" % (os.path.join(out, "result.json"), result["status"]))
    if defects:
        print("DEFECTS (%d) - fix each one in the part file named, then run build again:" % len(defects))
        print("\n".join("  " + d for d in defects))
    else:
        print("NO DEFECTS: status %s. Stop and write a two-line summary." % result["status"])
    return 0


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="kgcheck.py", description="Lean literature knowledge graph checker %s" % VERSION)
    sub = ap.add_subparsers(dest="cmd")
    for cmd, helptext, args in (
            ("inventory", "verify the input, write paper text files and a first partial result",
             (("--input", "/input"), ("--work", "/app/work"), ("--out", "/app/output"))),
            ("build", "merge parts/*.json, check them and write result.json with the defect list",
             (("--work", "/app/work"), ("--out", None), ("--parts", None), ("--input", None)))):
        p = sub.add_parser(cmd, help=helptext)
        for name, default in args:
            p.add_argument(name, default=default, help="default: %s" % (default or "as given to inventory, or "
                                                                                  "<work>/parts for --parts"))
    a = ap.parse_args(argv)
    return {"inventory": cmd_inventory, "build": cmd_build}.get(a.cmd, lambda _: ap.print_help() or 0)(a)


if __name__ == "__main__":
    sys.exit(main())
