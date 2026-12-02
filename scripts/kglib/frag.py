"""Parse graph fragments written by the agent: one item per line, fields separated by " | ".

    N type | name | aliases | ref | quote [| key=value | flag]
    E subject | relation | object | ref | quote [| conditions] [| flag]
    M same|different | name in one paper | name in the other paper | basis
    C description | ref | quote [| ref | quote]
    X paper or * | what is not reported or cannot be determined | where it was checked
    Q question | kind args | answer with refs such as (A:s3-p2) [| status]

The parser is forgiving on purpose: a missing optional field, a bullet or a number in front of the line, a JSON
file with the same content, or a quote that itself contains " | " are all accepted. Nothing here judges the
content; kglib.build does that against the paper text.
"""
import json
import re

KINDS = "NEMCXQ"
FLAGS = {"cited", "hedged", "negated"}
SAME = {"same", "merge", "merged", "equal", "identical", "同一", "合并", "相同"}
DIFF = {"different", "distinct", "separate", "keep_apart", "not_same", "do_not_merge", "不合并", "不同", "分开"}
_LEAD = re.compile(r"^\s*(?:[-*•]\s+|\d+[.)]\s+)?([NEMCXQnemcxq])(?:\s*[:：]\s*|\s+)(.*)$")
_KV = re.compile(r"^([a-z_]{2,16})\s*=\s*(.*)$", re.I)
SENT_REF = re.compile(r"[.#]\d{1,3}\]?\s*$")          # ...paragraph_id.3  (sentence number at the end)
_REF_LIKE = re.compile(r"^[\[\(（]?\s*[A-Za-z][\w\-]{0,24}\s*[:：]\s*\S+\s*[\]\)）]?$")


def looks_like_ref(s):
    return bool(_REF_LIKE.match((s or "").strip())) and len(s) < 60


def _fields(body):
    return [f.strip() for f in re.split(r"\s*\|\s*", body.strip())]


def _tail_options(fields, keep):
    """Split trailing key=value and flag fields from the first `keep` fields; middle extras rejoin the last."""
    opts, flags = {}, set()
    while len(fields) > keep:
        f = fields[-1]
        m = _KV.match(f)
        if f.lower() in FLAGS:
            flags.add(f.lower())
        elif m and m.group(1).lower() in ("value", "unit", "conditions", "condition", "cond", "metric", "type",
                                          "same_as", "basis", "status", "note"):
            opts[m.group(1).lower()] = m.group(2).strip()
        else:
            break
        fields = fields[:-1]
    return fields, opts, flags


def parse_line(line):
    """One fragment line -> item dict, None for a comment or blank line, or {'error': reason}."""
    s = line.strip()
    if not s or s.startswith(("#", "//", "```")):
        return None
    m = _LEAD.match(s)
    if not m:
        return {"error": "line does not start with N, E, M, C, X or Q"}
    kind, f = m.group(1).upper(), _fields(m.group(2))
    if kind == "N":
        f, opts, flags = _tail_options(f, 3)
        if len(f) < 3:
            return {"error": "N needs: type | name | aliases | ref"}
        # accepted shapes: type|name|ref   type|name|aliases|ref   type|name|ref|quote   type|name|aliases|ref|quote
        if len(f) == 3:
            f = [f[0], f[1], "", f[2], ""]
        elif len(f) == 4:
            f = [f[0], f[1], f[2], f[3], ""] if (looks_like_ref(f[3]) or not looks_like_ref(f[2])) else \
                [f[0], f[1], "", f[2], f[3]]
        quote = " | ".join(f[4:])
        aliases = [a.strip() for a in re.split(r"[;；]", f[2]) if a.strip() and a.strip() not in ("-", "—", "none")]
        return {"kind": "N", "type": f[0], "name": f[1], "aliases": aliases, "ref": f[3], "quote": quote,
                "opts": opts, "flags": flags}
    if kind == "E":
        f, opts, flags = _tail_options(f, 4)
        if len(f) < 4:
            return {"error": "E needs: subject | relation | object | ref"}
        cond = opts.get("conditions") or opts.get("condition") or opts.get("cond") or ""
        quote = ""
        if len(f) == 5:
            # with a sentence number in the ref the fifth field is the condition; otherwise it is a quote
            if SENT_REF.search(f[3]):
                cond = cond or f[4]
            else:
                quote = f[4]
        elif len(f) >= 6:
            quote, cond = f[4], cond or " | ".join(f[5:])
        return {"kind": "E", "subject": f[0], "relation": f[1], "object": f[2], "ref": f[3], "quote": quote,
                "conditions": cond, "opts": opts, "flags": flags}
    if kind == "M":
        if len(f) < 3:
            return {"error": "M needs: same|different | name | name | basis"}
        words = [x.lower().replace(" ", "_") for x in f]
        pos = next((i for i, w in enumerate(words[:3]) if w in SAME or w in DIFF), None)
        if pos is None:
            return {"error": "M needs the word same or different"}
        verdict = "same" if words[pos] in SAME else "different"
        rest = [x for i, x in enumerate(f) if i != pos]
        if len(rest) < 2:
            return {"error": "M needs two names"}
        return {"kind": "M", "verdict": verdict, "a": rest[0], "b": rest[1], "basis": " | ".join(rest[2:])}
    if kind == "C":
        # description | ref | ref ; a leading paper label and references written inside the text are accepted
        refs = [x for x in f if looks_like_ref(x)]
        words = [x for x in f if not looks_like_ref(x) and len(x) > 3]
        desc = max(words, key=len) if words else ""
        if not refs:
            refs = re.findall(r"\b[A-Z][\w\-]{0,12}:[A-Za-z0-9][\w.\-]*\d", desc)
        if not desc or not refs:
            return {"error": "C needs: what conflicts | REF | REF"}
        return {"kind": "C", "description": desc, "evidence": [{"ref": x, "quote": ""} for x in refs[:4]]}
    if kind == "X":
        if len(f) == 1:
            return {"kind": "X", "scope": "*", "what": f[0], "note": ""}
        if len(f) == 2:
            return {"kind": "X", "scope": "*", "what": f[0], "note": f[1]}
        return {"kind": "X", "scope": f[0], "what": f[1], "note": " | ".join(f[2:])}
    f, opts, _ = _tail_options(f, 3)
    if len(f) < 2:
        return {"kind": "Q", "question": f[0], "spec": "", "answer": "", "status": opts.get("status", "")}
    status = ""
    if len(f) >= 4 and re.fullmatch(r"[a-z_]{4,16}", f[-1].lower()):
        status, f = f[-1].lower(), f[:-1]
    return {"kind": "Q", "question": f[0], "spec": f[1], "answer": " | ".join(f[2:]),
            "status": opts.get("status", status)}


def _from_json(obj):
    """The same items from a JSON fragment: keys nodes, edges, merges, conflicts, not_reported, queries."""
    items = []
    if isinstance(obj, list):
        obj = {"nodes": [x for x in obj if isinstance(x, dict) and "name" in x],
               "edges": [x for x in obj if isinstance(x, dict) and ("subject" in x or "from" in x)]}
    if not isinstance(obj, dict):
        return items

    def ref(d):
        if d.get("ref"):
            return str(d["ref"])
        sid = d.get("source_id") or d.get("source") or d.get("paper") or ""
        pid = d.get("paragraph_id") or d.get("paragraph") or d.get("pid") or ""
        return ("%s:%s" % (sid, pid)) if sid else str(pid)
    for d in obj.get("nodes") or obj.get("entities") or []:
        if isinstance(d, dict) and d.get("name"):
            al = d.get("aliases") or []
            items.append({"kind": "N", "type": str(d.get("type") or "other"), "name": str(d["name"]),
                          "aliases": [al] if isinstance(al, str) else [str(a) for a in al], "ref": ref(d),
                          "quote": str(d.get("quote") or ""), "opts": {k: str(d[k]) for k in ("value", "unit")
                                                                       if d.get(k) is not None},
                          "flags": {x for x in FLAGS if d.get(x)}})
    for d in obj.get("edges") or obj.get("relations") or []:
        if isinstance(d, dict):
            s, o = d.get("subject") or d.get("from") or d.get("source"), d.get("object") or d.get("to") or \
                d.get("target")
            p = d.get("relation") or d.get("predicate") or d.get("type")
            if s and o and p:
                items.append({"kind": "E", "subject": str(s), "relation": str(p), "object": str(o), "ref": ref(d),
                              "quote": str(d.get("quote") or ""), "conditions": str(d.get("conditions") or ""),
                              "opts": {}, "flags": {x for x in FLAGS if d.get(x)}})
    for d in obj.get("merges") or obj.get("alignment") or []:
        if isinstance(d, dict) and d.get("a") and d.get("b"):
            v = str(d.get("verdict") or d.get("decision") or "same").lower()
            items.append({"kind": "M", "verdict": "different" if v in DIFF else "same", "a": str(d["a"]),
                          "b": str(d["b"]), "basis": str(d.get("basis") or "")})
    for d in obj.get("not_reported") or obj.get("uncertain") or []:
        if isinstance(d, dict):
            items.append({"kind": "X", "scope": str(d.get("paper") or d.get("scope") or "*"),
                          "what": str(d.get("what") or d.get("item") or ""), "note": str(d.get("note") or "")})
        elif isinstance(d, str):
            items.append({"kind": "X", "scope": "*", "what": d, "note": ""})
    for d in obj.get("queries") or []:
        if isinstance(d, dict) and d.get("question"):
            items.append({"kind": "Q", "question": str(d["question"]), "spec": str(d.get("query") or d.get("spec") or
                                                                                 d.get("kind") or ""),
                          "answer": str(d.get("answer") or ""), "status": str(d.get("status") or "")})
    return items


def parse_text(text, origin=""):
    """(items, errors) from one fragment file. Each item carries `at` = file:line for messages."""
    stripped = text.lstrip("\ufeff").strip()
    if stripped[:1] in "{[":
        try:
            items = _from_json(json.loads(stripped))
            for i, it in enumerate(items):
                it["at"] = "%s#%d" % (origin, i + 1)
            return items, []
        except ValueError:
            pass  # not JSON after all: read it as lines
    items, errors = [], []
    for n, line in enumerate(text.splitlines(), 1):
        it = parse_line(line)
        if it is None:
            continue
        if "error" in it:
            errors.append("%s:%d %s: %s" % (origin, n, it["error"], line.strip()[:70]))
            continue
        it["at"] = "%s:%d" % (origin, n)
        items.append(it)
    return items, errors
