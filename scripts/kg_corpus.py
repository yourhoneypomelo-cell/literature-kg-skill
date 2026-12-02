"""Load the case and the papers; parse the agent's fragment lines.

corpus:
    Discover case inputs and load papers as paragraph lists with stable locators.

    Supported material: JSON (any nesting with paragraph-like objects), JATS/XML, Markdown/text and PDF
    (through pdftotext or PyMuPDF when present). Each paragraph keeps the locator given by the source;
    generated locators are marked so they are never presented as publisher IDs or PDF pages.

frag:
    Parse graph fragments written by the agent: one item per line, fields separated by " | ".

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

from html.parser import HTMLParser
import hashlib
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

from kg_text import norm_text


# ==== corpus ======================================================================================

TEXT_KEYS = ("text", "content", "paragraph", "para_text", "body", "raw_text", "plain_text", "value", "caption",
             "sentence_text", "md", "markdown")
PID_KEYS = ("paragraph_id", "para_id", "paragraphId", "pid", "p_id", "anchor", "locator", "jats_id", "xml_id",
            "block_id", "id")
SID_KEYS = ("source_id", "paper_id", "doc_id", "document_id", "sourceId", "paperId", "material_id", "article_id",
            "paper", "source", "doc")
SPLIT_KEYS = SID_KEYS + ("doi", "DOI", "pmcid", "pmid")
SECTION_KEYS = ("section", "section_title", "heading", "sec_title", "section_path")
SKIP_NAMES = {"result.json"}
NOT_PAPER = re.compile(r"(?i)^(resources?|interface[-_ ]?example|execution[-_ ]?contract|output[-_ ]?contract|"
                       r"example[-_ ]?(input|output)|scientific[-_ ]?tools[-_ ]?provenance|license|changelog)"
                       r"([-_.]|$)")
MATERIAL_EXT = {".json", ".xml", ".nxml", ".md", ".markdown", ".txt", ".pdf", ".html", ".htm"}


def _read_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def find_key(obj, names, depth=0):
    """Depth-first search for the first value stored under any of names."""
    if depth > 8:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in names:
                return v
        for v in obj.values():
            r = find_key(v, names, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_key(v, names, depth + 1)
            if r is not None:
                return r
    return None


def list_inputs(input_dir):
    files = []
    for root, dirs, names in os.walk(input_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for n in sorted(names):
            p = os.path.join(root, n)
            files.append({"path": os.path.relpath(p, input_dir).replace("\\", "/"),
                          "bytes": os.path.getsize(p)})
    return files


def find_task_files(input_dir, extra_dirs=()):
    """Locate case.json and task.md in the input dir, its parent or extra dirs."""
    found = {}
    for d in [input_dir] + list(extra_dirs):
        if not d or not os.path.isdir(d):
            continue
        for n in ("case.json", "task.md", "TASK.md", "instruction.md"):
            p = os.path.join(d, n)
            if os.path.isfile(p):
                key = "case" if n == "case.json" else "task"
                found.setdefault(key, p)
    return found


# ---------- JSON paragraphs ----------

def _first_str(d, keys):
    for k in keys:
        v = d.get(k)
        if isinstance(v, (str, int)) and not isinstance(v, bool) and str(v).strip():
            return str(v).strip()
    return None


def _text_of(d):
    for k in TEXT_KEYS:
        v = d.get(k)
        if isinstance(v, str) and len(v.strip()) >= 15:
            return v
        if isinstance(v, dict):
            t = v.get("text") or v.get("value")
            if isinstance(t, str) and len(t.strip()) >= 15:
                return t
    return None


def _pid_of(d):
    pid = _first_str(d, PID_KEYS)
    if pid:
        return pid
    for k in ("attrs", "attributes", "meta", "metadata", "@attrs", "loc", "location"):
        sub = d.get(k)
        if isinstance(sub, dict):
            pid = _first_str(sub, PID_KEYS)
            if pid:
                return pid
    return None


INLINE_CHILD_KEYS = {"sentences", "spans", "runs", "tokens", "xrefs", "refs", "citations", "formulas", "math",
                     "inline", "marks", "annotations", "entities", "footnotes", "links"}


def _has_paragraph_children(d):
    """True when d is a container: a child list holds paragraph-like objects whose text is not
    simply a piece of d's own text (sentences or inline spans of the same paragraph)."""
    own = _text_of(d) or ""
    for k, v in d.items():
        if k in INLINE_CHILD_KEYS or not (isinstance(v, list) and v and isinstance(v[0], dict)):
            continue
        for x in v[:5]:
            if not isinstance(x, dict):
                continue
            t = _text_of(x)
            if t and len(t) >= 40 and t.strip()[:30] not in own:
                return True
    return False


def json_paragraphs(obj):
    """Walk any JSON; return paragraph dicts with inherited section and source ids.

    A paragraph is a dict with paragraph-like text and an ID (direct or under attrs). Child lists of
    inline objects (xrefs, formulas, sentences) do not hide the paragraph; child lists of paragraph-like
    objects make the dict a container instead.
    """
    out = []

    def walk(node, ctx, key_hint):
        if isinstance(node, dict):
            ctx = dict(ctx)
            sid = _first_str(node, SID_KEYS)
            if sid and not (_text_of(node) and key_hint in ("paragraphs", "blocks", "items")):
                ctx["source_id"] = sid
            for k in ("doi", "DOI"):
                if isinstance(node.get(k), str):
                    ctx["doi"] = node[k]
            sec = _first_str(node, SECTION_KEYS)
            if sec:
                ctx["section"] = sec
            elif isinstance(node.get("title"), str) and any(isinstance(v, list) for v in node.values()):
                ctx["section"] = node["title"].strip()
            text = _text_of(node)
            pid = _pid_of(node)
            if not text and pid:
                # text given only as a list of sentences/spans
                for k in ("sentences", "spans", "runs"):
                    if isinstance(node.get(k), list):
                        parts = [(_text_of(x) or x.get("text", "")) if isinstance(x, dict) else str(x)
                                 for x in node[k]]
                        joined = " ".join(p.strip() for p in parts if p and p.strip())
                        if len(joined) >= 15:
                            text = joined
                            break
            if text and pid and not _has_paragraph_children(node):
                psid = _first_str(node, SID_KEYS) or ctx.get("source_id")
                para = {"paragraph_id": pid, "text": text, "section": sec or ctx.get("section", ""),
                        "source_id": psid, "doi": node.get("doi") or node.get("DOI") or ctx.get("doi")}
                for extra in ("kind", "type", "label", "order", "page"):
                    if extra in node and isinstance(node[extra], (str, int)):
                        para[extra] = node[extra]
                out.append(para)
                return
            for k, v in node.items():
                walk(v, ctx, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, ctx, key_hint)

    walk(obj, {}, None)
    # paragraphs that only carry a DOI as their paper key are grouped by DOI
    if out and not any(p.get("source_id") for p in out) and len({p.get("doi") for p in out if p.get("doi")}) > 1:
        for p in out:
            p["source_id"] = p.get("doi")
    if not out and isinstance(obj, dict):
        # {"p1": "text", "p2": "text"} style maps
        for container in [obj] + [v for v in obj.values() if isinstance(v, dict)]:
            pairs = [(k, v) for k, v in container.items()
                     if isinstance(v, str) and len(v) >= 40]
            if len(pairs) >= 3:
                out = [{"paragraph_id": k, "text": v, "section": "", "source_id": None}
                       for k, v in pairs]
                break
    return out


def json_metadata(obj):
    meta = {}
    if not isinstance(obj, dict):
        return meta
    for k in ("doi", "DOI"):
        if isinstance(obj.get(k), str):
            meta["doi"] = obj[k]
    for k in ("title", "article_title", "paper_title"):
        if isinstance(obj.get(k), str):
            meta["title"] = obj[k]
            break
    for k in ("authors", "author", "creators"):
        if obj.get(k):
            meta["authors"] = _authors(obj[k])
            break
    for k in ("license", "licence", "license_url"):
        if obj.get(k):
            meta["license"] = obj[k] if isinstance(obj[k], str) else json.dumps(obj[k])[:200]
            break
    for k in ("journal", "venue", "year", "pub_year"):
        if isinstance(obj.get(k), (str, int)):
            meta[k] = obj[k]
    sid = _first_str(obj, SID_KEYS)
    if sid:
        meta["source_id"] = sid
    if "doi" not in meta or "title" not in meta:
        for k in ("metadata", "meta", "paper", "article", "front"):
            if isinstance(obj.get(k), dict):
                sub = json_metadata(obj[k])
                for kk, vv in sub.items():
                    meta.setdefault(kk, vv)
    return meta


def _authors(v):
    if isinstance(v, str):
        return [a.strip() for a in re.split(r";|, and | and ", v) if a.strip()]
    out = []
    if isinstance(v, list):
        for a in v:
            if isinstance(a, str):
                out.append(a)
            elif isinstance(a, dict):
                name = a.get("name") or " ".join(
                    str(a.get(k, "")) for k in ("given", "given_names", "first", "surname",
                                                "family", "last") if a.get(k)).strip()
                if name:
                    out.append(name)
    return out


# ---------- XML (JATS) ----------

def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _itertext(el):
    return norm_text("".join(el.itertext()))


def jats_paper(path):
    tree = ET.parse(path)
    root = tree.getroot()
    meta = {"file": path}
    for el in root.iter():
        name = _local(el.tag)
        if name == "article-id" and el.get("pub-id-type") == "doi" and "doi" not in meta:
            meta["doi"] = _itertext(el)
        elif name == "article-title" and "title" not in meta:
            meta["title"] = _itertext(el)
        elif name == "license" and "license" not in meta:
            href = [v for k, v in el.attrib.items() if k.endswith("href")]
            meta["license"] = href[0] if href else _itertext(el)[:200]
    authors = []
    for c in root.iter():
        if _local(c.tag) == "contrib" and c.get("contrib-type") == "author":
            sur = given = ""
            for sub in c.iter():
                if _local(sub.tag) == "surname":
                    sur = _itertext(sub)
                elif _local(sub.tag) == "given-names":
                    given = _itertext(sub)
            if sur or given:
                authors.append((given + " " + sur).strip())
    meta["authors"] = authors
    paras, counter = [], [0]

    def walk(el, section, region):
        name = _local(el.tag)
        if name in ("ref-list", "back") and region != "body":
            return
        if name == "abstract":
            region, section = "abstract", "Abstract"
        if name == "body":
            region = "body"
        if name == "sec":
            t = next((c for c in el if _local(c.tag) == "title"), None)
            if t is not None:
                section = _itertext(t)
        if name == "p" and region in ("abstract", "body"):
            text = _itertext(el)
            if len(text) >= 15:
                counter[0] += 1
                pid = el.get("id")
                paras.append({"paragraph_id": pid or "gen-p%03d" % counter[0],
                              "id_origin": "source" if pid else "generated",
                              "section": section or region, "text": text})
            return
        if name in ("table-wrap", "fig") and region == "body":
            cap = next((c for c in el.iter() if _local(c.tag) == "caption"), None)
            if cap is not None:
                text = _itertext(cap)
                if len(text) >= 15:
                    counter[0] += 1
                    pid = el.get("id")
                    paras.append({"paragraph_id": (pid or "gen-cap%03d" % counter[0]),
                                  "id_origin": "source" if pid else "generated",
                                  "section": section or region, "kind": name + "-caption",
                                  "text": text})
            return
        for c in el:
            walk(c, section, region)

    walk(root, "", "front")
    return meta, paras


# ---------- Markdown / text / PDF ----------

def text_paragraphs(text, prefix="L"):
    paras, section, buf, start = [], "", [], None
    lines = text.splitlines()

    def flush(end_line):
        if buf:
            t = norm_text(" ".join(buf))
            if len(t) >= 15:
                paras.append({"paragraph_id": "%s%d" % (prefix, start), "id_origin": "line",
                              "section": section, "text": t})

    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("#"):
            flush(i)
            buf, start = [], None
            section = s.lstrip("#").strip()
        elif not s:
            flush(i)
            buf, start = [], None
        else:
            if start is None:
                start = i
            buf.append(s)
    flush(len(lines))
    return paras


def pdf_paragraphs(path):
    """Extract PDF text per page; locators are real page numbers 'p<page>.<n>'."""
    pages, tool = [], None
    exe = shutil.which("pdftotext")
    if exe:
        try:
            out = subprocess.run([exe, "-layout", path, "-"], capture_output=True, timeout=120)
            if out.returncode == 0:
                pages = out.stdout.decode("utf-8", "replace").split("\f")
                if pages and not pages[-1].strip():
                    pages.pop()   # pdftotext ends with a form feed
                tool = "pdftotext"
        except (OSError, subprocess.SubprocessError):
            pages = []
    if not pages:
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(path)
            pages = [pg.get_text() for pg in doc]
            tool = "pymupdf"
        except Exception:
            pages = []
    if not pages:
        try:
            from pypdf import PdfReader
            pages = [pg.extract_text() or "" for pg in PdfReader(path).pages]
            tool = "pypdf"
        except Exception:
            return [], {"error": "no PDF text tool available (pdftotext, PyMuPDF, pypdf)"}
    paras = []
    # running heads and footers repeat across pages; short lines that appear on most pages are dropped
    def _head_key(line):
        return re.sub(r"\d+", "#", norm_text(line).casefold())[:80]
    head_counts = {}
    for page in pages:
        for ln in {_head_key(x) for x in page.splitlines() if 3 < len(x.strip()) < 140}:
            head_counts[ln] = head_counts.get(ln, 0) + 1
    recurring = {k for k, c in head_counts.items() if c >= max(3, len(pages) // 3)}

    paras = []
    for pno, page in enumerate(pages, 1):
        lines = []
        for raw in page.splitlines():
            ln = raw.strip()
            if not ln:
                lines.append("")
                continue
            if len(ln) < 140 and _head_key(ln) in recurring:
                continue
            lines.append(raw)
        # join hyphenated line breaks before blocks are split, so mid-word breaks never survive
        page_text = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", "\n".join(lines))
        blocks = re.split(r"\n\s*\n", page_text)
        n = 0
        for b in blocks:
            t = norm_text(re.sub(r"(\w)-\n(\w)", r"\1\2", b))
            if len(t) < 30:
                continue
            n += 1
            pid = "p%d.%d" % (pno, n)
            section = ""
            m = re.match(r"^(\d+(?:\.\d+)*\.?\s+[A-Z][^.]{2,80})\.?\s+(.*)$", t, re.S)
            if m and len(m.group(1)) < 90:
                section, t = m.group(1), m.group(2)
            paras.append({"paragraph_id": pid, "id_origin": "pdf_page",
                          "page": pno, "section": section, "text": t})
    info = {"tool": tool, "pages": len(pages)}
    if not paras:
        info["error"] = "PDF has no extractable text layer; OCR is needed"
    return paras, info


# ---------- corpus assembly ----------

def _manifest_entries(manifest):
    if isinstance(manifest, dict):
        for k in ("papers", "documents", "sources", "corpus", "items", "materials"):
            if isinstance(manifest.get(k), list):
                return manifest[k]
        if all(isinstance(v, dict) for v in manifest.values()) and manifest:
            return [dict(v, source_id=v.get("source_id", k)) for k, v in manifest.items()]
    if isinstance(manifest, list):
        return manifest
    return []


def _entry_files(entry):
    files = []

    def walk(v):
        if isinstance(v, str) and re.search(r"\.(json|xml|nxml|md|txt|pdf)$", v, re.I):
            files.append(os.path.basename(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(entry)
    return files


def _role_of(fname):
    f = fname.lower()
    if "primary" in f:
        return "primary"
    if "secondary" in f:
        return "secondary"
    return None


class _TextCollector(HTMLParser):
    """Keeps headings and paragraph-like blocks, with their ids, out of an HTML article."""

    BLOCK = {"p", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "blockquote", "dd", "dt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []        # (tag, id)
        self.buf = []
        self.section = []
        self.blocks = []
        self.title = None
        self.doi = None
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "nav", "footer", "header", "aside"):
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "title":
            self._in_title = True
            self.buf = []
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()
            self.block = {"tag": tag, "id": a.get("id") or "", "text": ""}
        if tag in self.BLOCK or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.stack.append((tag, a.get("id") or ""))
            if tag not in ("h1", "h2", "h3", "h4", "h5", "h6"):
                self.buf = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer", "header", "aside"):
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag == "title":
            self._in_title = False
            self.title = " ".join("".join(self.buf).split()) or self.title
            self.buf = []
            return
        if self.stack and tag == self.stack[-1][0]:
            self.stack.pop()
        if tag in self.BLOCK or tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.buf.append(data)
            return
        self.buf.append(data)

    def _flush(self):
        text = " ".join("".join(self.buf).split())
        self.buf = []
        if not text:
            return
        cur = self.stack[-1] if self.stack else ("p", "")
        tag = cur[0]
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.section = [text][:1]
            return
        if tag in ("td", "th"):
            # table cells of one row are joined by the caller; here each cell is a block
            pass
        self.blocks.append({"paragraph_id": cur[1] or "", "section": " > ".join(self.section) or "Body",
                            "text": text, "tag": tag})


def html_paper(path):
    """Read an HTML article: title, DOI meta, and paragraph blocks with stable ids."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()
    c = _TextCollector()
    c.feed(raw)
    c.close()
    m = re.search(r'<meta[^>]+name=["\']citation_doi["\'][^>]+content=["\']([^"\']+)', raw, re.I) or         re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_doi["\']', raw, re.I)
    doi = m.group(1) if m else None
    title = c.title
    paras = []
    n = 0
    for b in c.blocks:
        if b["tag"] in ("h1", "h2", "h3", "h4", "h5", "h6"):
            continue
        n += 1
        paras.append({"paragraph_id": b["paragraph_id"] or "h-%04d" % n, "section": b["section"],
                      "text": b["text"]})
    seen = {}
    out = []
    for para in paras:
        pid = para["paragraph_id"]
        seen[pid] = seen.get(pid, 0) + 1
        if seen[pid] > 1:
            para["paragraph_id"] = "%s-%d" % (pid, seen[pid])
        out.append(para)
    return {"doi": doi, "title": title}, out


def load_file(path):
    ext = os.path.splitext(path)[1].lower()
    info = {"file": os.path.basename(path), "sha256": _sha256(path)}
    if ext == ".json":
        obj = _read_json(path)
        return json_metadata(obj), json_paragraphs(obj), info, obj
    if ext in (".xml", ".nxml"):
        try:
            meta, paras = jats_paper(path)
            return meta, paras, info, None
        except ET.ParseError as e:
            info["error"] = "XML parse error: %s" % e
            return {}, [], info, None
    if ext == ".pdf":
        paras, pinfo = pdf_paragraphs(path)
        info.update(pinfo)
        return {}, paras, info, None
    if ext in (".html", ".htm"):
        meta, paras = html_paper(path)
        return meta, paras, info, None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    return {}, text_paragraphs(text), info, None


def _paper_fingerprint(paras):
    joined = " ".join(p["text"][:200] for p in paras[:20])
    return hashlib.sha1(norm_text(joined).casefold().encode("utf-8")).hexdigest()


def _overlap(paras_a, paras_b):
    a = {norm_text(p["text"]).casefold()[:160] for p in paras_a}
    b = {norm_text(p["text"]).casefold()[:160] for p in paras_b}
    if not a or not b:
        return 0.0
    return len(a & b) / float(min(len(a), len(b)))


def load_corpus(input_dir, case=None):
    """Return (papers, report). papers is an ordered list of paper dicts."""
    report = {"files": list_inputs(input_dir), "notes": [], "errors": [], "skipped": []}
    manifest = None
    mpath = None
    names = ("corpus-manifest.json", "corpus_manifest.json", "manifest.json")
    found = sorted((f["path"] for f in report["files"] if os.path.basename(f["path"]).lower() in names),
                   key=lambda p: (p.count("/"), names.index(os.path.basename(p).lower())))
    if found:  # the manifest may sit in a sub-folder of the input
        mpath = os.path.join(input_dir, found[0])
        try:
            manifest = _read_json(mpath)
        except (ValueError, OSError) as e:
            report["errors"].append({"file": found[0], "error": "manifest unreadable: %s" % e})
    entries = _manifest_entries(manifest) if manifest is not None else []
    report["manifest"] = os.path.basename(mpath) if mpath else None
    report["manifest_entries"] = [_first_str(e, SID_KEYS) or _first_str(e, ("id", "key", "name")) or "?"
                                  for e in entries if isinstance(e, dict)]

    candidates = []
    for f in report["files"]:
        name = os.path.basename(f["path"])
        ext = os.path.splitext(name)[1].lower()
        if ext not in MATERIAL_EXT or name in SKIP_NAMES:
            continue
        if name.lower() in ("case.json", "task.md", "readme.md") or (mpath and name == os.path.basename(mpath)):
            continue
        # interface examples, execution contracts and tool notes of the platform are not papers
        listed = any(name in _entry_files(e) for e in entries if isinstance(e, dict))
        if NOT_PAPER.search(name) and not listed:
            report["skipped"].append({"file": f["path"], "reason": "platform or interface document, not a paper"})
            continue
        candidates.append(os.path.join(input_dir, f["path"]))

    loaded = []
    for path in candidates:
        try:
            meta, paras, info, raw = load_file(path)
        except Exception as e:  # keep going; report the file
            report["errors"].append({"file": os.path.basename(path), "error": repr(e)})
            continue
        if info.get("error"):
            report["errors"].append({"file": info["file"], "error": info["error"]})
        loaded.append({"path": path, "name": os.path.basename(path), "meta": meta,
                       "paras": paras, "info": info, "role": _role_of(os.path.basename(path))})

    by_sid = {}
    aggregates = []
    for item in loaded:
        sids = {p.get("source_id") for p in item["paras"] if p.get("source_id")}
        if len(sids) > 1:
            aggregates.append(item)
            continue
        if not item["paras"]:
            report["skipped"].append({"file": item["name"], "reason": "no paragraphs found"})
            continue
        sid = (sids.pop() if sids else None) or item["meta"].get("source_id")
        item["sid_hint"] = sid
    singles = [i for i in loaded if i not in aggregates and i["paras"]]

    def entry_for(item):
        for e in entries:
            if item["name"] in _entry_files(e):
                return e
        doi = (item["meta"].get("doi") or "").lower()
        for e in entries:
            if doi and doi == str(find_key(e, ("doi", "DOI")) or "").lower():
                return e
        return None

    papers = []
    for item in singles:
        e = entry_for(item)
        sid = None
        if e:
            sid = _first_str(e, SID_KEYS) or _first_str(e, ("id", "key", "name"))
        sid = sid or item.get("sid_hint") or item["role"] or os.path.splitext(item["name"])[0]
        dup = None
        doi = str((item["meta"] or {}).get("doi") or "").strip().lower()
        for p in papers:
            same_doi = bool(doi) and str(p.get("doi") or "").strip().lower() == doi
            if p["source_id"] == sid or same_doi or _overlap(p["paragraphs"], item["paras"]) > 0.6:
                dup = p
                break
        if dup:
            dup["alternate_files"].append(item["info"])
            report["notes"].append("%s is another format of %s; not counted as a separate paper"
                                   % (item["name"], dup["source_id"]))
            if item["name"].lower().endswith(".xml"):
                dup["publisher_xml"] = item["name"]
            # a format loaded first (markdown, xml) may lack the DOI the other format carries; keep it,
            # so later formats of the same paper still match by DOI
            for k in ("doi", "title"):
                if not dup.get(k) and (item["meta"] or {}).get(k):
                    dup[k] = item["meta"][k]
            continue
        meta = dict(item["meta"])
        if e:
            for k, names in (("doi", ("doi", "DOI")), ("title", ("title",)),
                             ("license", ("license", "licence")), ("authors", ("authors",))):
                v = find_key(e, names)
                if v:
                    meta[k] = _authors(v) if k == "authors" else (
                        v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)[:200])
            h = find_key(e, ("sha256", "hash", "source_hash", "checksum"))
            if h:
                meta["manifest_hash"] = h
        listed, actual = str(meta.get("manifest_hash") or "").lower(), (item["info"] or {}).get("sha256")
        check = None if not listed or not actual else (
            "sha256 of %s matches the corpus manifest" % item["name"] if listed.endswith(str(actual)) or
            str(actual).startswith(listed) else "sha256 of %s differs from the corpus manifest (manifest %s, file "
                                                "%s)" % (item["name"], listed[:16], str(actual)[:16]))
        papers.append({"source_id": str(sid), "role": item["role"], "file": item["name"],
                       "doi": meta.get("doi"), "title": meta.get("title"),
                       "authors": meta.get("authors", []), "license": meta.get("license"),
                       "manifest_hash": meta.get("manifest_hash"), "hash_check": check, "file_info": item["info"],
                       "alternate_files": [], "paragraphs": item["paras"]})

    for agg in aggregates:
        groups = {}
        for p in agg["paras"]:
            groups.setdefault(p["source_id"], []).append(p)
        for sid, paras in groups.items():
            match = next((p for p in papers if p["source_id"] == sid or
                          _overlap(p["paragraphs"], paras) > 0.6), None)
            if match:
                match["alternate_files"].append(dict(agg["info"], role="aggregate index"))
                missing = {q["paragraph_id"] for q in paras} - {q["paragraph_id"] for q in match["paragraphs"]}
                if missing:
                    report["notes"].append("%s lists %d paragraphs of %s not in its own file"
                                           % (agg["name"], len(missing), sid))
                continue
            e = next((x for x in entries if (_first_str(x, SID_KEYS) or "") == sid), None)
            papers.append({"source_id": str(sid), "role": None, "file": agg["name"],
                           "doi": find_key(e, ("doi", "DOI")) if e else None,
                           "title": find_key(e, ("title",)) if e else None,
                           "authors": _authors(find_key(e, ("authors",)) or []) if e else [],
                           "license": find_key(e, ("license",)) if e else None,
                           "manifest_hash": None, "file_info": agg["info"],
                           "alternate_files": [], "paragraphs": paras})

    # Root-level metadata (case.json) belongs to the primary paper only.
    if case and papers:
        prim = next((p for p in papers if p["role"] == "primary"), papers[0])
        for k in ("doi", "title"):
            v = find_key(case, (k, k.upper()))
            if isinstance(v, str) and not prim.get(k):
                prim[k] = v
                report["notes"].append("%s for %s taken from case root metadata" % (k, prim["source_id"]))

    papers.sort(key=lambda p: {"primary": 0, "secondary": 1}.get(p["role"], 2))
    for p in papers:
        seen = {}
        for para in p["paragraphs"]:
            para.pop("source_id", None)
            para.setdefault("id_origin", "source")
            pid = para["paragraph_id"]
            if pid in seen:
                seen[pid] += 1
                para["paragraph_id"] = "%s#%d" % (pid, seen[pid])
                report["notes"].append("duplicate paragraph id %s in %s renamed" % (pid, p["source_id"]))
            else:
                seen[pid] = 1
        p["fingerprint"] = _paper_fingerprint(p["paragraphs"])
        p["paragraph_count"] = len(p["paragraphs"])
    if len(papers) < 2:
        report["notes"].append("only %d independent paper(s) found; cross-paper alignment is limited"
                               % len(papers))
    return papers, report


# ==== frag ========================================================================================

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
