"""Build the evidence-bound graph and run the queries.

build:
    Build the evidence-bound graph: check every fragment item against the paper text, repair what can be
    repaired, refuse what has no evidence, align concepts across papers and keep stable IDs.

    Rules, each enforced here and reported in the build output:
    - evidence is cited by sentence (PAPER:paragraph_id.N) and the script takes that sentence as the quote; a quote
      written by the agent is located instead (exactly, after normalization, across an ellipsis or approximately).
      Either way the stored quote is an exact substring of the paragraph, whole sentences where they fit;
    - a wrong sentence or paragraph is corrected when the item is found elsewhere in the same paper, and an item
      whose quote belongs to another paper is refused;
    - an entity must be named in the paper, and every number in a result's name must be in its quote;
    - both endpoints of a relation must be named in the cited paragraph (or the one before it); an endpoint named
      in the neighbouring sentence widens the quote to both sentences, one named further away is quoted as context
      and the strength becomes "contextual"; a relation from a node to itself is refused;
    - concepts merge across papers only on a shared normalized name or a stated basis; samples, results, datasets,
      conditions and conclusions never merge; the same abbreviation with different long forms is kept apart.

query:
    Run queries over the built graph. Every query returns its result subgraph with the evidence of each edge,
    what stays undetermined per paper, and a status; an answer written by the agent is checked against the text.
"""

import re

import kg_text as cues
from kg_text import is_abbreviation, jaccard, locate_quote, norm_key, norm_text, plural_key, tokens


# ==== build =======================================================================================

TYPES = ("researcher", "material", "method", "task", "metric", "result", "conclusion", "sample", "dataset",
         "condition", "instrument", "concept")
INSTANCE = {"result", "conclusion", "sample", "dataset", "condition", "researcher"}
TYPE_SYN = {
    "material": "compound chemical substance drug catalyst reagent molecule polymer alloy additive gene protein "
                "species organism strain vaccine intervention_material",
    "method": "technique approach algorithm model procedure process treatment intervention strategy protocol "
              "framework architecture therapy design",
    "metric": "measure indicator outcome endpoint parameter property variable index score",
    "result": "finding value measurement number observation statistic effect_size",
    "conclusion": "claim statement inference implication limitation hypothesis",
    "sample": "device specimen cohort population group participant patient subject cell electrode film "
              "configuration variant arm",
    "dataset": "data corpus benchmark database registry survey",
    "condition": "setting environment parameter_setting circumstance timepoint duration temperature dose",
    "instrument": "tool equipment software apparatus assay questionnaire scale_instrument",
    "task": "problem application objective goal aim question",
    "researcher": "author person scientist team institution organization",
    "concept": "other entity term phenomenon mechanism disease disorder theory field topic",
}
_TYPE_MAP = {w: t for t, ws in TYPE_SYN.items() for w in ws.split()}
REL_SYN = {
    "uses": "use used using employs employ utilizes utilize adopts applies_method",
    "applied_to": "applied used_for used_in targets applies_to treats",
    "measured_by": "measured_in quantified_by evaluated_by assessed_by measures_of is_value_of metric_of",
    "has_result": "achieves achieved reports reported yields shows exhibits has_value attains reaches delivers "
                  "obtains gives",
    "compared_with": "compared_to compare compares_with versus vs comparison",
    "outperforms": "better_than exceeds higher_than superior_to surpasses",
    "improves": "enhances increases promotes boosts raises strengthens extends",
    "reduces": "decreases suppresses inhibits lowers mitigates weakens shortens passivates",
    "causes": "leads_to induces results_in enables produces drives triggers",
    "supports": "evidence_for confirms demonstrates indicates validates",
    "contradicts": "conflicts_with refutes disagrees_with inconsistent_with",
    "part_of": "component_of belongs_to subset_of member_of contained_in layer_of",
    "characterized_by": "characterised_by analyzed_by analysed_by examined_by",
    "has_condition": "under at_condition tested_under measured_under conducted_at",
    "defined_as": "abbreviation_of means stands_for is_defined_as",
    "authored_by": "written_by reported_by",
}
_REL_MAP = {w: r for r, ws in REL_SYN.items() for w in ws.split()}
OPPOSITE = {"improves": "reduces", "reduces": "improves", "supports": "contradicts", "contradicts": "supports"}
EFFECT_STEMS = {"improves": "improv|enhanc|increas|promot|boost|rais", "reduces": "reduc|decreas|suppress|inhibit|lower",
                "causes": "caus|lead|induc|result", "outperforms": "outperform|exceed|surpass|higher|better",
                "supports": "support|confirm|demonstrat"}
UP_CUES = (r"increas|improv|enhanc|higher|highest|boost|promot|rais|larger|better|grow|extend|prolong|augment|"
           r"superior|elevat|strengthen|facilitat|accelerat|greater|gain|benefi|outperform|upgrad|optimi|"
           r"提高|增强|提升|改善|增加|促进")
DOWN_CUES = (r"reduc|decreas|lower|suppress|inhibit|mitigat|diminish|drop|declin|smaller|less|weaker|minimi|"
             r"passivat|eliminat|prevent|limit|shorten|alleviat|fewer|restrain|hinder|block|quench|degrad|"
             r"降低|减少|抑制|减弱|下降")
COMPARE_CUES = (r"\bthan\b|compar|versus|\bvs\b|outperform|exceed|surpass|superior|better|best|highest|higher|"
                r"lower|lowest|relative to|\bover\b|against|优于|高于|低于|相比")
_NUM = re.compile(r"(?<![\w.])[-+−]?\d+(?:[.,]\d+)*(?:\.\d+)?")
_GENERIC = {"the", "a", "an", "of", "and", "for", "with", "in", "on", "to", "by", "at", "from", "based", "using",
            "device", "devices", "sample", "samples", "group", "groups", "cell", "cells", "film", "films", "value",
            "values", "result", "results", "study", "paper", "method", "model", "system", "data"}


_CARRIER = {"ion", "ions", "layer", "layers", "solution", "powder", "particle", "particles", "nanoparticles",
            "additive", "additives", "salt", "salts", "precursor", "substrate", "electrode", "molecule",
            "molecules", "cation", "cations", "anion", "anions", "crystal", "crystals", "etl", "htl"}


def norm_type(t):
    k = re.sub(r"[^a-z_]", "", (t or "").strip().lower().replace(" ", "_").replace("-", "_"))
    if k in TYPES:
        return k, None
    if k in _TYPE_MAP:
        return _TYPE_MAP[k], t
    for part in k.split("_"):
        if part in TYPES:
            return part, t
        if part in _TYPE_MAP:
            return _TYPE_MAP[part], t
    return "concept", t


def norm_rel(r):
    k = re.sub(r"[^a-z0-9_]", "", (r or "").strip().lower().replace(" ", "_").replace("-", "_"))
    if k in REL_SYN:
        return k, k
    if k in _REL_MAP:
        return k, _REL_MAP[k]
    return (k or "related_to"), "other"


def split_typed(s):
    """('sample', 'champion device') from 'sample: champion device'; (None, s) when no type word leads."""
    m = re.match(r"^\s*([A-Za-z_]{3,20})\s*[:：]\s*(\S.*)$", s or "")
    if m:
        word = m.group(1).lower()
        if word in TYPES or word in _TYPE_MAP:
            return norm_type(word)[0], m.group(2).strip()
    return None, (s or "").strip()


def split_alias(name):
    """('power conversion efficiency', ['PCE']) from 'power conversion efficiency (PCE)'."""
    m = re.match(r"^(.{3,}?)\s*[\(（]([A-Za-z0-9][A-Za-z0-9\-+/.]{1,11})[\)）]$", name or "")
    if m and is_abbreviation(m.group(2)) and not re.search(r"\d", m.group(1)):
        return m.group(1).strip(), [m.group(2)]
    return (name or "").strip(), []


def numbers(s):
    return [m.group(0).lstrip("+").replace("−", "-").replace(",", "") for m in _NUM.finditer(s or "")]


def has_number(text, num):
    """True when num stands in text as a whole number token (11 is not in 20.11, 0.5 is not in 10.5)."""
    n = num.lstrip("-")
    for m in re.finditer(re.escape(n), text.replace(",", "")):
        a, b = m.start(), m.end()
        before, after = text.replace(",", "")[max(0, a - 1):a], text.replace(",", "")[b:b + 2]
        if before and (before.isdigit() or before == "."):
            continue
        if after[:1].isdigit() or (after[:1] == "." and after[1:2].isdigit()):
            continue
        return True
    return False


_REF_IN_TEXT = re.compile(r"(?<![\w/.])[A-Za-z][\w\-]{0,40}[:：][A-Za-z0-9][\w.\-]*\w")
_LABELLED = re.compile(r"(?i)\b(?:fig(?:ure)?s?\.?|tables?|eqs?\.?|equations?|sections?|refs?\.?|schemes?|steps?|"
                       r"papers?|rows?|Q)\s*\d+[a-z]?\b")


_NO_SPLIT = re.compile(r"(?i)(?:\b(?:vs|e\.g|i\.e|figs?|eqs?|refs?|ca|approx|al|no|resp|cf)\.)$")


def split_claims(text):
    """The sentences of a written statement. Brackets are not split, so a reference list stays with its
    sentence; the pieces joined together give the text back."""
    out, depth, start = [], 0, 0
    text = text or ""
    for i, ch in enumerate(text):
        if ch in "([（【":
            depth += 1
        elif ch in ")]）】":
            depth = max(0, depth - 1)
        elif depth == 0 and (ch in "。；;" or (ch in ".!?" and (i + 1 == len(text) or text[i + 1].isspace()))):
            if ch == "." and _NO_SPLIT.search(text[start:i + 1]):
                continue
            out.append(text[start:i + 1])
            start = i + 1
    if text[start:].strip():
        out.append(text[start:])
    return out


def claim_numbers(text):
    """The numbers a statement asserts. Paragraph references, figure and table numbers and bare one-digit
    counts are left out: they identify nothing that a quote could confirm."""
    t = _LABELLED.sub(" ", _REF_IN_TEXT.sub(" ", text or ""))
    out = []
    for n in numbers(t):
        if re.fullmatch(r"-?\d", n):
            continue
        out.append(n)
    return list(dict.fromkeys(out))


def supported_number(num, texts, derive_from=None):
    """How a number of a statement is backed by the cited texts: 'written' (the number stands there),
    'rounded' (a number there rounds to it, also across a unit prefix or a percent), 'computed' (the
    difference, ratio or percent change of two numbers of `derive_from`), or None."""
    if any(has_number(t, num) for t in texts):
        return "written"
    try:
        x = abs(float(num))
    except ValueError:
        return None
    dec = len(num.split(".")[1]) if "." in num else 0
    pool = []
    for t in texts:
        for n in numbers(t):
            try:
                pool.append(abs(float(n)))
            except ValueError:
                pass
    for v in pool:
        for scale in (1.0, 100.0, 0.01, 1000.0, 0.001):
            if v != x and round(v * scale, dec) == round(x, dec) and (dec > 0 or x >= 10):
                return "rounded"
    vals = []
    for t in derive_from if derive_from is not None else texts:
        for n in numbers(t):
            try:
                vals.append(float(n))
            except ValueError:
                pass
    vals = list(dict.fromkeys(vals))[:24]
    for a in vals:
        for b in vals:
            if a == b:
                continue
            cands = [a - b]
            if b:
                cands += [a / b, (a / b - 1.0) * 100.0]
            if dec > 0 and any(round(abs(c), dec) == round(x, dec) for c in cands):
                return "computed"   # whole numbers are not accepted this way: too many pairs would fit
    return None


class Paper:
    def __init__(self, p, label):
        self.sid, self.label = p["source_id"], label
        self.meta = {k: p.get(k) for k in ("source_id", "role", "doi", "title", "authors", "license", "file",
                                           "manifest_hash", "hash_check", "publisher_xml")}
        self.pids = [x["paragraph_id"] for x in p["paragraphs"]]
        self.text = {x["paragraph_id"]: x["text"] for x in p["paragraphs"]}
        self.section = {x["paragraph_id"]: x.get("section") or "" for x in p["paragraphs"]}
        self.locator_type = next((x.get("locator_type") for x in p["paragraphs"] if x.get("locator_type")), None) \
            or "paragraph_id"
        self._norm = {}
        self.full_norm = None

    def ntext(self, pid):
        if pid not in self._norm:
            self._norm[pid] = norm_text(self.text[pid]).lower()
        return self._norm[pid]

    def all_norm(self):
        if self.full_norm is None:
            self.full_norm = " \n ".join(self.ntext(p) for p in self.pids)
        return self.full_norm

    def find_pid(self, raw):
        """Match a paragraph id as written: exact, case-insensitive, or with brackets and spaces removed."""
        raw = (raw or "").strip().strip("[]()").strip()
        if raw in self.text:
            return raw
        low = {p.lower(): p for p in self.pids}
        key = raw.lower()
        if key in low:
            return low[key]
        key2 = re.sub(r"\s+", "", key)
        for p in self.pids:
            if re.sub(r"\s+", "", p.lower()) == key2:
                return p
        return None

    def locate(self, quote, pid=None):
        """(pid, hit, moved) for a quote; hit is the textnorm dict; moved says the paragraph id was corrected."""
        if pid and pid in self.text:
            hit = locate_quote(quote, self.text[pid], allow_approximate=True)
            if hit:
                return pid, hit, False
        for p in self.pids:
            if p == pid:
                continue
            hit = locate_quote(quote, self.text[p], allow_approximate=False)
            if hit:
                return p, hit, True
        return None, None, False


def surfaces(name, aliases=()):
    """Strings whose presence in a text counts as a mention of the entity."""
    out = []
    for s in [name] + list(aliases):
        s = (s or "").strip()
        if not s:
            continue
        out.append(s)
        core = re.sub(r"\s*[\(\[（][^)\]）]*[\)\]）]\s*", " ", s).strip()
        if core and core != s and len(core) >= 2:
            out.append(core)
    return list(dict.fromkeys(out))


def _contains(text, ntext, surface):
    s = norm_text(surface.strip())
    if len(s) <= 4 or is_abbreviation(s):
        # short names and abbreviations are matched as written (case kept), on text with the same
        # normalization of dashes and quotes, so "Cl-" finds "Cl−" and "PL" does not find "place"
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", norm_text(text)) is not None
    words = re.split(r"\s+", s)
    # a formula-like word has a digit, a charge sign or two capitals (SnO2, Cl-, KSCN); "X-ray" is not one
    formulas = [w for w in words if len(w) >= 2 and re.search(r"[A-Za-z]", w) and not w[0].islower() and
                (re.search(r"\d|[+\-]$", w) or sum(1 for c in w if c.isupper()) >= 2)]
    rest = [w.lower().strip(",;") for w in words if w not in formulas]
    if formulas and len(words) <= 3 and all(w in _GENERIC or w in _CARRIER for w in rest) and all(
            re.search(r"(?<![A-Za-z0-9])" + re.escape(w.strip(",;")) + r"(?![a-z])", norm_text(text)) for w in formulas):
        return True  # "Cl- ions", "SnO2 layer": the formula carries the identity, the other word is general
    n = norm_text(s).lower()
    # the name as a word of its own, also in the plural: "Clostridium" is not found in "Lachnoclostridium"
    stem = n[:-1] if n.endswith("s") and len(n) > 3 else n
    if re.search(r"(?<![a-z0-9])" + re.escape(stem) + r"(?:s|es)?(?![a-z0-9])", ntext):
        return True
    k = norm_key(s)  # the same letters and digits with other punctuation or spacing (SnO2/phosphorene, SnO2-phosphorene)
    if len(k) < 8 or not re.search(r"[\s\-/]", n):
        return False  # a single word has to match as a word; only compound names are compared letter by letter
    return _on_word_start(ntext, k) or (k.endswith("s") and _on_word_start(ntext, k[:-1]))


def _on_word_start(ntext, key):
    """True when the letters-and-digits form `key` begins at the start of a word of ntext."""
    squeezed, starts = [], set()
    for i, ch in enumerate(ntext):
        if ch.isalnum():
            if i == 0 or not ntext[i - 1].isalnum():
                starts.add(len(squeezed))
            squeezed.append(ch)
    flat = "".join(squeezed)
    pos = flat.find(key)
    while pos >= 0:
        if pos in starts:
            return True
        pos = flat.find(key, pos + 1)
    return False


def _word_in(t, ntext):
    """A word of a name stands in the text as a word of its own (also in the plural or singular)."""
    stem = t[:-1] if t.endswith("s") and len(t) > 3 else t
    return re.search(r"(?<![a-z0-9])" + re.escape(stem) + r"(?:s|es)?(?![a-z0-9])", ntext) is not None


def mentioned(node, text):
    """How a node is named in text: 'name', 'tokens', 'numbers' or None."""
    ntext = norm_text(text).lower()
    for s in surfaces(node["name"], node.get("aliases") or ()):
        if _contains(text, ntext, s):
            return "name"
    nums = numbers(node["name"])
    if node["type"] in ("result", "condition") and nums:
        return "numbers" if all(has_number(text, n) for n in nums) else None
    toks = [t for t in tokens(node["name"]) if len(t) > 2 and t not in _GENERIC]
    hit = sum(1 for t in toks if _word_in(t, ntext))
    if node["type"] in ("conclusion", "result", "condition", "sample", "task") and toks:
        # a sample keeps its identity when the text leaves out its recipe ("champion device (0.5 mol% X)" is
        # "the champion cell with X" later on); a result or condition is its numbers. Most of the words of
        # the name must be there: one shared word does not make a sentence speak of the entity
        need = [] if node["type"] == "sample" else nums
        words = [t for t in toks if not re.fullmatch(r"[\d.]+", t)] if node["type"] == "sample" else toks
        hit = sum(1 for t in words if _word_in(t, ntext))
        floor = 1 if len(words) <= 2 else (2 * len(words) + 2) // 3
        if words and hit >= floor and all(has_number(text, n) for n in need):
            return "tokens"
    elif len(toks) >= 2 and hit >= max(2, (2 * len(toks) + 2) // 3):
        return "tokens"  # a longer name whose words are (nearly) all there, in another order or form
    return None


def sentence_span(text, start, end):
    for s, e in cues.sentences(text):
        if s <= start < e:
            last = e
            for s2, e2 in cues.sentences(text):
                if s2 < end <= e2:
                    last = e2
            return s, max(e, last)
    return start, end


def clip(text, s, e, limit=320):
    q = text[s:e].strip()
    return q if len(q) <= limit else q[:limit].rsplit(" ", 1)[0]


class Builder:
    def __init__(self, papers, registry=None):
        self.papers = papers                      # list of Paper, manifest order
        self.by_label = {}
        for p in papers:
            for key in (p.label, p.sid):
                self.by_label[key.lower()] = p
        self.registry = registry or {"nodes": {}, "edges": {}, "next_n": 1, "next_e": 1}
        self.nodes = {}                           # key -> node
        self.order = []                           # node keys in creation order
        self.edges = []
        self.rejected, self.repairs, self.notes = [], [], []
        self.merged, self.kept_separate, self.conflicts, self.not_reported = [], [], [], []
        self.same_paper_merges = []               # two names of one thing inside one paper, joined on an M line
        self.block_merge = set()

    # ---- references ---------------------------------------------------------------------------------------
    def split_ref(self, ref):
        """(paper, pid_raw) from 'A:s3-p2', 'paper-A s3-p2', '[A:s3-p2]' or a bare paragraph id."""
        r = (ref or "").strip().strip("[]()（）").strip()
        low = r.lower()
        for key in sorted(self.by_label, key=len, reverse=True):
            if low.startswith(key) and len(r) > len(key) and r[len(key)] in ":：/#|, \t":
                return self.by_label[key], r[len(key) + 1:].strip(" :：/#|,")
        bare = re.sub(r"[.#]\d{1,3}$", "", r)
        hits = [p for p in self.papers if p.find_pid(r) or p.find_pid(bare)]
        if len(hits) == 1:
            return hits[0], r
        return None, r

    def paragraph_of(self, ref):
        """(paper, paragraph_id) of a reference with or without a sentence number, or (None, None)."""
        paper, raw = self.split_ref(ref)
        if paper is None:
            return None, None
        pid = paper.find_pid(raw)
        if pid is None:
            m = re.match(r"^(.*)[.#](\d{1,3})$", raw.strip().strip("[]()"))
            pid = paper.find_pid(m.group(1)) if m else None
        return (paper, pid) if pid else (None, None)

    def sentence_of(self, ref):
        """(paper, paragraph_id, sentence) of a reference; sentence is None when no valid number is given."""
        paper, raw = self.split_ref(ref)
        if paper is None:
            return None, None, None
        pid = paper.find_pid(raw)
        if pid is not None:
            return paper, pid, None
        m = re.match(r"^(.*)[.#](\d{1,3})$", raw.strip().strip("[]()"))
        pid = paper.find_pid(m.group(1)) if m else None
        if pid is None:
            return None, None, None
        sents, k = cues.sentences(paper.text[pid]), int(m.group(2))
        if 1 <= k <= len(sents):
            return paper, pid, paper.text[pid][sents[k - 1][0]:sents[k - 1][1]].strip()
        return paper, pid, None

    def evidence(self, ref, quote, need=None):
        """Resolve one evidence item. Returns (dict, None) or (None, reason). `need` are nodes that must be named.

        The reference is PAPER:paragraph_id.N (sentence N of the paragraph) or PAPER:paragraph_id with a quote.
        A sentence number is the usual form: the script then takes the sentence itself as the quote."""
        paper, pid_raw = self.split_ref(ref)
        quote = (quote or "").strip().strip('"“”').strip()
        if paper is None:
            cands = [p for p in self.papers if quote and p.locate(quote)[0]]
            if len(cands) != 1:
                return None, "reference '%s' names no paper; write LABEL:paragraph_id.sentence (labels: %s)" % (
                    ref, ", ".join(p.label for p in self.papers))
            paper = cands[0]
        pid, sent_no = paper.find_pid(pid_raw), None
        if pid is None:
            m = re.match(r"^(.*)[.#](\d{1,3})$", pid_raw.strip().strip("[]()"))
            if m and paper.find_pid(m.group(1)):
                pid, sent_no = paper.find_pid(m.group(1)), int(m.group(2))
        if not quote:
            if pid is None:
                return None, "paragraph '%s' is not in %s" % (pid_raw, paper.label)
            text, sents = paper.text[pid], cues.sentences(paper.text[pid])
            span, repair = None, None
            if sent_no and 1 <= sent_no <= len(sents):
                span = sents[sent_no - 1]
            if span is None or (need and not all(mentioned(n, text[span[0]:span[1]]) for n in need)):
                better = self._best_sentence(paper, pid, need or [])
                if better is not None and better != span:
                    repair = "sentence corrected to the one of %s that names the item" % pid if span else None
                    span = better
                elif span is None:
                    one = [self._best_sentence(paper, pid, [n]) for n in need or []]
                    span = next((x for x in one if x), sents[0] if sents and not need else None)
            if span is None:
                return None, "no sentence of %s:%s names it; give the sentence number shown in the text, as in " \
                             "%s:%s.2" % (paper.label, pid, paper.label, pid)
            ev = {"source_id": paper.sid, "paragraph_id": pid, "quote": clip(text, span[0], span[1], 420),
                  "_span": span, "_paper": paper}
            if repair:
                ev["repair"] = repair
            return ev, None
        found, hit, moved = paper.locate(quote, pid)
        repair = None
        if hit is None:
            other = next((p for p in self.papers if p is not paper and quote and p.locate(quote)[0]), None)
            if other is not None:
                return None, "the quote is in %s, not in %s" % (other.label, paper.label)
            if pid is None:
                return None, "paragraph '%s' is not in %s and the quote was not found" % (pid_raw, paper.label)
            span = self._best_sentence(paper, pid, need or [])
            if span is None:
                return None, "quote not found in %s:%s (copy 5-20 consecutive words from the paragraph)" % (
                    paper.label, pid)
            s, e = span
            found, repair = pid, "re-anchored: the written quote is not in %s; the sentence there that names " \
                                 "the item is cited instead" % pid
        else:
            s, e = hit["start"], hit["end"]
            if moved or pid != found:
                repair = "paragraph corrected from %s to %s" % (pid_raw, found)
            elif hit["match"] == "approximate":
                repair = "quote corrected to the paper's wording"
        text = paper.text[found]
        # a stored quote is one or more whole sentences when they fit: a fragment that starts or stops in
        # mid-sentence reads like a spliced quote and proves less
        s2, e2 = sentence_span(text, s, e)
        if e2 - s2 <= 360:
            s, e = s2, e2
        else:
            while s > 0 and not text[s - 1].isspace():
                s -= 1
            while e < len(text) and not text[e].isspace():
                e += 1
        ev = {"source_id": paper.sid, "paragraph_id": found, "quote": clip(text, s, e, 420), "_span": (s, e),
              "_paper": paper}
        if repair:
            ev["repair"] = repair
        return ev, None

    def _best_sentence(self, paper, pid, need):
        text = paper.text[pid]
        best = None
        for s, e in cues.sentences(text):
            got = sum(1 for n in need if mentioned(n, text[s:e]))
            if need and got == len(need) and (best is None or e - s < best[1] - best[0]):
                best = (s, e)
        return best

    # ---- nodes --------------------------------------------------------------------------------------------
    def node_key(self, typ, name, sid):
        return "%s|%s|%s" % ("i" if typ in INSTANCE else "c", sid, plural_key(name))

    def add_node(self, it, origin="agent"):
        typ, type_raw = norm_type(it["type"])
        name, found_alias = split_alias(norm_text(it["name"]).strip(" .;"))
        if not name:
            return self.reject(it, "empty name")
        node = {"type": typ, "name": name,
                "aliases": list(dict.fromkeys([norm_text(a) for a in it.get("aliases") or []] + found_alias))}
        ev, why = self.evidence(it["ref"], it["quote"], [node])
        if ev is None:
            # the quote failed, but the entity may still be named in the paper: cite the sentence that names it
            paper, _ = self.split_ref(it["ref"])
            where = next((p for p in paper.pids if mentioned(node, paper.text[p])), None) if paper else None
            span = self._best_sentence(paper, where, [node]) if where else None
            if span is None:
                return self.reject(it, why)
            ev = {"source_id": paper.sid, "paragraph_id": where, "quote": clip(paper.text[where], *span),
                  "_span": span, "_paper": paper,
                  "repair": "re-anchored: the written quote was not found; the sentence of %s that names the "
                            "entity is cited instead" % where}
        paper, pid = ev["_paper"], ev["paragraph_id"]
        # an alias is a name too: one that the paper never writes (an instrument model taken from memory, a
        # synonym of the agent's own) is left out, and the entity must then stand on its name alone
        written = [a for a in node["aliases"] if any(_contains(paper.text[p], paper.ntext(p), a)
                                                    for p in paper.pids)]
        if len(written) < len(node["aliases"]):
            gone = [a for a in node["aliases"] if a not in written]
            self.repairs.append({"at": it.get("at"), "item": name,
                                 "repair": "%d alias(es) left out: not written in %s" % (len(gone), paper.label)})
            node["aliases"] = written
        if node.get("type") in ("sample", "dataset", "condition"):
            # "SP group | Control group" are two arms of one study, never two names of one arm
            other_arm = [a for a in node["aliases"] if self._distinct_arms(name, a, paper)]
            if other_arm:
                self.repairs.append({"at": it.get("at"), "item": name,
                                     "repair": "alias(es) %s left out: a different group or sample of %s, not "
                                               "another name of %s" % ("; ".join(other_arm), paper.label, name)})
                node["aliases"] = [a for a in node["aliases"] if a not in other_arm]
        how = mentioned(node, ev["quote"])
        if not how:
            span = self._best_sentence(paper, pid, [node])
            if span is None:
                where = next((p for p in paper.pids if mentioned(node, paper.text[p])), None)
                if where is None:
                    lost = [n for n in numbers(name) if not has_number(paper.text[pid], n)]
                    if typ in ("result", "condition") and lost:
                        return self.reject(it, "number %s in the name is not in %s:%s; a result name may hold "
                                               "only numbers of its quote" % (", ".join(lost), paper.label, pid))
                    return self.reject(it, "'%s' is not named in %s; use the paper's own wording as the name or "
                                           "add it as an alias" % (name[:50], paper.label))
                span, pid = self._best_sentence(paper, where, [node]), where
                if span is None:
                    return self.reject(it, "'%s' is not named in one sentence of %s:%s" % (name[:50], paper.label,
                                                                                         where))
            ev.update({"paragraph_id": pid, "quote": clip(paper.text[pid], *span), "_span": span,
                       "repair": "re-anchored: the sentence of %s that names the entity is cited" % pid})
        nums = numbers(name) + ([it["opts"]["value"]] if it.get("opts", {}).get("value") else [])
        if typ == "result" and nums and not all(has_number(ev["quote"], n) for n in nums):
            bad = [n for n in nums if not has_number(ev["quote"], n)]
            return self.reject(it, "number %s of the result name is not in the cited sentence of %s:%s" % (
                ", ".join(bad), paper.label, ev["paragraph_id"]))
        s, e = ev["_span"]
        sent = paper.text[ev["paragraph_id"]][s:e]
        attribution = "cited" if ("cited" in it.get("flags", ())) or cues.attribution_of(
            sent, paper.section.get(ev["paragraph_id"], ""), "") == "cited" else "author"
        if typ == "researcher" and not re.search(r"[A-Z]", name) and "et al" not in name.lower():
            self.repairs.append({"at": it.get("at"), "item": name,
                                 "repair": "type researcher changed to concept: '%s' names no person or group" % name})
            typ = node["type"] = "concept"
        key = self.node_key(typ, name, paper.sid)
        mention = {"source_id": paper.sid, "paragraph_id": ev["paragraph_id"], "quote": ev["quote"],
                   "attribution": attribution}
        if ev.get("repair"):
            self.repairs.append({"at": it.get("at"), "item": name, "repair": ev["repair"]})
        old = self.nodes.get(key)
        if old is None and typ == "result" and nums:
            # "PCE 16.85%" and "PCE 16.85% (champion device)" from the same paragraph are one result
            head = norm_key(re.split(r"[\d(（]", name, maxsplit=1)[0])
            for n in self.nodes.values():
                if n["type"] == "result" and n["papers"] == [paper.sid] and \
                        norm_key(re.split(r"[\d(（]", n["name"], maxsplit=1)[0]) == head and \
                        sorted(numbers(n["name"])) == sorted(numbers(name)) and \
                        any(m["paragraph_id"] == mention["paragraph_id"] for m in n["mentions"]):
                    old = n
                    if len(name) > len(n["name"]):
                        n["aliases"].append(n["name"])
                        n["name"] = name
                    elif name != n["name"] and name not in n["aliases"]:
                        n["aliases"].append(name)
                    break
        if old is not None:
            for a in node["aliases"]:
                if a not in old["aliases"] and norm_key(a) != norm_key(old["name"]):
                    old["aliases"].append(a)
            if not any(m["paragraph_id"] == mention["paragraph_id"] and m["quote"] == mention["quote"]
                       for m in old["mentions"]) and len(old["mentions"]) < 4:
                old["mentions"].append(mention)
            return old
        node.update({"key": key, "scope": "instance" if typ in INSTANCE else "concept", "papers": [paper.sid],
                     "mentions": [mention], "origin": origin})
        if type_raw:
            node["type_as_written"] = type_raw.strip()
        for k in ("value", "unit"):
            if it.get("opts", {}).get(k):
                node[k] = it["opts"][k]
        self.nodes[key] = node
        self.order.append(key)
        return node

    def resolve(self, name, paper):
        """A node by the name written on an E or M line: same paper first, then shared concepts."""
        k, pk = norm_key(name), plural_key(name)
        if not k:
            return None
        own = [n for n in self.nodes.values() if paper is None or paper.sid in n["papers"]]
        for test in (lambda n: plural_key(n["name"]) == pk or norm_key(n["name"]) == k,
                     lambda n: any(norm_key(a) == k for a in n["aliases"])):
            hit = [n for n in own if test(n)]
            if hit:
                return hit[0]
        # a result or sample may be referred to by the start of its name ("PCE 16.85%" for
        # "PCE 16.85% (champion device)"); other names must match in full, since "recombination" is not
        # "recombination centers"
        if len(k) >= 4:
            hit = [n for n in own if n["type"] in ("result", "sample") and norm_key(n["name"]).startswith(k)
                   and (n["type"] == "sample" or numbers(name))]
            if len(hit) == 1:
                return hit[0]
        if paper is None:
            return None
        # a concept of another paper is found by its full name only: an abbreviation may mean something
        # else there, and align() decides about merging
        hit = [n for n in self.nodes.values() if n["scope"] == "concept" and plural_key(n["name"]) == pk]
        return hit[0] if hit else None

    # ---- edges --------------------------------------------------------------------------------------------
    def _distinct_arms(self, x, y, paper):
        """True when two names of one paper are different groups or samples: one is a control and the other is
        not, or a sentence names both as the two sides of a comparison."""
        ctrl = re.compile(r"(?i)\b(?:control|untreated|pristine|blank|vehicle|placebo|sham|naive|baseline|"
                          r"reference|wild[- ]?type|unvaccinated|unexposed)\b")
        if bool(ctrl.search(x)) != bool(ctrl.search(y)):
            return True
        if norm_key(x) == norm_key(y) or is_abbreviation(x) or is_abbreviation(y):
            return False
        px, py = {"name": x, "aliases": [], "type": "sample"}, {"name": y, "aliases": [], "type": "sample"}
        for pid in paper.pids:
            text = paper.text[pid]
            if not (mentioned(px, text) and mentioned(py, text)):
                continue
            for s, e in cues.sentences(text):
                sent = text[s:e]
                if mentioned(px, sent) and mentioned(py, sent) and re.search(
                        r"(?i)\bthan\b|\bversus\b|\bvs\.?|compared (?:to|with)|relative to|\bwhereas\b|\bwhile\b",
                        sent):
                    return True
        return False

    @staticmethod
    def _than_side(pred, cls, ends, sent):
        """Why a comparison edge runs against its sentence, or None. In "X is higher in A than in B" the group
        after "than" is the lower side: an edge "X higher_in B" or "B outperforms A" is reversed."""
        in_group = re.match(r"(?i)^(?:higher|lower|greater|larger|smaller|more|less|increased|decreased|elevated|"
                            r"reduced|enriched|depleted|abundant)_in$", pred)
        if cls != "outperforms" and not in_group:
            return None
        m = re.search(r"(?i)\bthan\s+(.{0,80})", sent)
        if not m:
            return None
        tail = m.group(1)
        head = sent[:m.start()]
        subj, obj = ends[0], ends[1]
        if in_group and mentioned(obj, tail) and not mentioned(obj, head):
            return "the sentence names '%s' after 'than', as the side it is compared against; '%s' %s '%s' " \
                   "reverses it: name the group the sentence puts first" % (obj["name"], subj["name"], pred,
                                                                            obj["name"])
        if cls == "outperforms" and mentioned(subj, tail) and not mentioned(subj, head) and mentioned(obj, head):
            return "the sentence puts '%s' after 'than' (the weaker side) and '%s' before it; the ranking is " \
                   "reversed: the subject of outperforms is the better one" % (subj["name"], obj["name"])
        return None

    def add_edge(self, it):
        paper, _ = self.split_ref(it["ref"])
        ends = []
        for role in ("subject", "object"):
            typ, raw = split_typed(it[role])          # "sample: champion device" declares the node in place
            name, aliases = split_alias(norm_text(raw))
            n = self.resolve(name, paper)
            if n is None and paper is not None:  # by its abbreviation, inside the same paper only
                n = next((x for x in self.nodes.values() if paper.sid in x["papers"] and
                          {norm_key(a) for a in aliases} & {norm_key(a) for a in x["aliases"]}), None)
            if n is None:
                n = {"type": typ or "concept", "name": name, "aliases": aliases, "_new": True}
            elif typ and typ != "concept" and n["type"] == "concept":
                n["type"], n["scope"] = typ, "instance" if typ in INSTANCE else "concept"
            ends.append(n)
        ev, why = self.evidence(it["ref"], it["quote"], ends)
        if ev is None and it["quote"] and not it.get("conditions"):
            # a fifth field that is no quote of the paper is taken as the condition of the relation
            ev, why2 = self.evidence(it["ref"], "", ends)
            if ev is not None:
                it = dict(it, conditions=it["quote"], quote="")
        if ev is None:
            return self.reject(it, why)
        paper = ev["_paper"]
        para = paper.text[ev["paragraph_id"]]
        context = []
        for idx, n in enumerate(ends):
            if mentioned(n, ev["quote"]):
                continue
            where = ev["paragraph_id"]
            if not mentioned(n, para):
                # running text often names its subject once and goes on with "the film", "this device":
                # the paragraph just before may hold the name; further away is not accepted as evidence
                i = paper.pids.index(where)
                where = paper.pids[i - 1] if i > 0 and mentioned(n, paper.text[paper.pids[i - 1]]) else None
                if where is None:
                    other = ends[1 - idx]
                    own = next((m for m in n.get("mentions") or [] if m["source_id"] == paper.sid), None)
                    core = re.sub(r"\s*[\(\[（][^)\]）]*[\)\]）]\s*", " ", n["name"]).strip().lower()
                    head = (tokens(core) or [""])[-1]
                    head = head[:-1] if head.endswith("s") and len(head) > 3 else head
                    if own is not None and not n.get("_new") and n["type"] not in ("result", "conclusion") and \
                            len(head) >= 3 and re.search(r"\b%ss?\b" % re.escape(head), ev["quote"].lower()) and \
                            mentioned(other, ev["quote"]) in ("name", "numbers"):
                        # the paper speaks of an entity it introduced elsewhere in other words ("the untreated
                        # film" for the control film): the sentence names the same kind of thing and states the
                        # other end, and the sentence that introduces this entity is quoted beside it
                        context.append({"source_id": paper.sid, "paragraph_id": own["paragraph_id"],
                                        "quote": own["quote"],
                                        "role": "context: '%s' is introduced here; the cited sentence refers "
                                                "to it in other words" % n["name"][:40]})
                        continue
                    hint = "add the wording used in this paragraph as an alias of the node, or cite the " \
                           "paragraph that names both ends"
                    return self.reject(it, "'%s' is not named in %s:%s; %s" % (n["name"][:50], paper.label,
                                                                              ev["paragraph_id"], hint))
            sents = cues.sentences(paper.text[where])
            named = [i for i, (a, b) in enumerate(sents) if mentioned(n, paper.text[where][a:b])]
            if not named:
                continue
            s0, e0 = ev["_span"]
            if where == ev["paragraph_id"]:
                here = [i for i, (a, b) in enumerate(sents) if a < e0 and b > s0] or [0]
                near = min(named, key=lambda i: min(abs(i - here[0]), abs(i - here[-1])))
                a, b = sents[near]
                lo, hi = min(s0, a), max(e0, b)
                if (near == here[0] - 1 or near == here[-1] + 1) and hi - lo <= 520:
                    # the neighbouring sentence names the other end: one continuous quote covers both
                    ev["_span"], ev["quote"] = (lo, hi), clip(para, lo, hi, 520)
                    continue
            else:
                near = named[-1]
            a, b = sents[near]
            context.append({"source_id": paper.sid, "paragraph_id": where, "quote": clip(paper.text[where], a, b),
                            "role": "context: this sentence names '%s'" % n["name"][:40]})
        for i, n in enumerate(ends):
            if n.get("_new"):  # an endpoint declared in the E line itself: grounded like any N line
                before = len(self.rejected)
                made = self.add_node({"type": n["type"], "name": n["name"], "aliases": n["aliases"],
                                      "ref": "%s:%s" % (paper.label, ev["paragraph_id"]), "quote": ev["quote"],
                                      "opts": {}, "flags": set(), "at": it.get("at")}, origin="agent")
                if made is None:
                    why = self.rejected[-1]["reason"] if len(self.rejected) > before else "not grounded"
                    del self.rejected[before:]
                    return self.reject(it, "endpoint '%s': %s" % (n["name"][:40], why))
                ends[i] = made
            elif paper.sid not in n["papers"]:
                # a concept declared for another paper and named here too: this paper gets its own node, and
                # align() then merges the two with a logged basis instead of linking them silently
                own = self.add_node({"type": n["type"], "name": n["name"], "aliases": list(n["aliases"]),
                                     "ref": "%s:%s" % (paper.label, ev["paragraph_id"]), "quote": ev["quote"],
                                     "opts": {}, "flags": set(), "at": it.get("at")}, origin="edge endpoint")
                if own is None:
                    return self.reject(it, "'%s' is a node of another paper and is not named in %s" % (
                        n["name"][:50], paper.label))
                ends[i] = own
        pred, cls = norm_rel(it["relation"])
        if ends[0]["key"] == ends[1]["key"]:
            return self.reject(it, "subject and object are the same node ('%s'); name two different things"
                               % ends[0]["name"][:50])
        # the shape of two relations is fixed by their meaning; a reversed line is turned round, not refused
        if cls == "has_result" and ends[0]["type"] == "result" and ends[1]["type"] != "result":
            ends.reverse()
        if cls == "measured_by" and ends[1]["type"] in ("result", "sample") and ends[0]["type"] == "metric":
            ends.reverse()
        if cls == "measured_by" and ends[0]["type"] == "result" and ends[1]["type"] == "metric":
            pred = "value_of"   # a result is a value of its metric; "measured_by" is kept for methods and instruments
        value_note = ""
        if cls in ("improves", "reduces") and ends[1]["type"] == "result":
            # "X improves PCE 16.85%" means X improves the metric; the value stays on the edge as its value
            metric = self.metric_of(ends[1])
            if metric is not None and metric["key"] != ends[0]["key"]:
                value_note, ends[1] = ends[1]["name"], metric
        s, e = ev["_span"]
        sent = para[s:e]
        up, down = re.search(UP_CUES, sent, re.I), re.search(DOWN_CUES, sent, re.I)
        if cls == "improves" and down and not up:
            return self.reject(it, "the cited sentence speaks of a decrease ('%s'), not of an improvement; use "
                                   "reduces, or cite the sentence that states the improvement" % down.group(0))
        if cls == "reduces" and up and not down:
            return self.reject(it, "the cited sentence speaks of an increase ('%s'), not of a reduction; use "
                                   "improves, or cite the sentence that states the reduction" % up.group(0))
        if cls == "outperforms" and not re.search(COMPARE_CUES, sent, re.I):
            pred, cls = "compared_with", "compared_with"   # no ranking word in the sentence: not a ranking
        reversed_side = self._than_side(pred, cls, ends, sent)
        if reversed_side:
            return self.reject(it, reversed_side)
        flags = set(it.get("flags") or ())
        section = paper.section.get(ev["paragraph_id"], "")
        attribution = "cited" if "cited" in flags or cues.attribution_of(sent, section, "") == "cited" else "author"
        statement = None
        if attribution == "author" and cues.INTRO_SECTION.search(section) and not cues.OWN_WORK.search(sent):
            # an introduction sentence without "we" or "this work" states what is known in the field: the
            # paper says it, but it is not a finding of this paper
            attribution, statement = "background", "statement in the introduction (background or motivation), " \
                                                   "not a result reported with data in this paper"
        elif attribution == "author" and cues.DISCUSSION_ONLY.search(section) and not \
                cues.RESULT_SECTION.search(section) and cues.CITATION.search(sent) and not cues.OWN_WORK.search(sent):
            # in a discussion section a sentence that carries a citation and no "we" or "our results" reports
            # the literature, not this paper
            attribution = "cited"
        elif cues.RATIONALE.search(sent):
            statement = "design rationale or expectation stated by the authors, not a measurement"
        hedged = "hedged" in flags or bool(cues.hedged(sent))
        if cls in ("improves", "reduces", "outperforms", "causes") and cues.NOT_SIGNIFICANT.search(sent):
            hedged = True
            statement = "the sentence reports the difference as not statistically significant"
        negated = "negated" in flags
        stem = EFFECT_STEMS.get(cls)
        if stem and not negated and re.search(
                r"\b(?:not|n't|no|never|without|fail(?:ed|s)? to|unable to)\s+(?:\w+\s+){0,3}(?:%s)" % stem, sent, re.I):
            negated = True
            self.notes.append("%s: negation in the quote, edge stored as negated (%s)" % (it.get("at"), pred))
        if negated and re.match(r"(?i)^(?:no|not|non|without|absence of|lack of|free of|free from)\b",
                                ends[1]["name"]):
            # "X supports no phase transition | negated" would deny the denial: the name already carries it
            negated = False
            self.notes.append("%s: the object name already states the negation; the edge is not marked "
                              "negated a second time" % it.get("at"))
        strength = "weak" if attribution in ("cited", "background") else "hedged" if hedged else \
            "contextual" if context else "explicit"
        cond = norm_text(it.get("conditions") or "").strip()
        if cond:
            # a condition is part of the claim: its numbers and most of its words must stand in the cited
            # paragraph (or in the quoted context), otherwise the edge is kept without it
            hay = para + " " + " ".join(c["quote"] for c in context)
            low = norm_text(hay).lower()
            words = [w for w in tokens(cond) if len(w) > 2 and w not in _GENERIC]
            lost = [x for x in claim_numbers(cond) if not has_number(hay, x)]
            if lost or (words and 2 * sum(1 for w in words if w in low) < len(words)):
                stated = self._sentence_stating(paper, cond)
                if stated is not None:
                    context.append(dict(stated, role="context: this sentence states the condition"))
                else:
                    self.repairs.append({"at": it.get("at"), "item": "%s %s %s" % (it["subject"][:30], pred,
                                                                                     it["object"][:30]),
                                         "repair": "condition '%s' left out: no sentence of %s states it" % (
                                             cond[:60], paper.label)})
                    cond = ""
        if strength == "explicit" and context:
            strength = "contextual"  # the condition is stated in another sentence than the relation
        edge = {"subject": ends[0]["key"], "predicate": pred, "predicate_class": cls, "object": ends[1]["key"],
                "source_id": paper.sid, "conditions": cond,
                "attribution": attribution, "hedged": hedged, "negated": negated, "evidence_strength": strength,
                "evidence": [{"source_id": paper.sid, "paragraph_id": ev["paragraph_id"], "quote": ev["quote"]}] +
                context}
        if value_note:
            edge["value"] = value_note
        if statement:
            edge["statement_type"] = statement
        if ev.get("repair"):
            self.repairs.append({"at": it.get("at"), "item": "%s %s %s" % (it["subject"][:30], pred,
                                                                             it["object"][:30]),
                                 "repair": ev["repair"]})
        dup = next((x for x in self.edges if (x["subject"], x["predicate"], x["object"], x["source_id"]) ==
                    (edge["subject"], pred, edge["object"], paper.sid)), None)
        if dup is not None:
            if not any(v["quote"] == edge["evidence"][0]["quote"] for v in dup["evidence"]) and \
                    len(dup["evidence"]) < 4:
                dup["evidence"].append(edge["evidence"][0])
            return dup
        self.edges.append(edge)
        return edge

    def _sentence_stating(self, paper, phrase, min_share=0.6, avoid=()):
        """The sentence of a paper that holds every number of a phrase and most of its words, as an evidence
        dict, or None. Used for conditions and for names that an alignment line speaks about."""
        nums = claim_numbers(phrase)
        words = list(dict.fromkeys(w for w in tokens(phrase) if len(w) > 2 and w not in _GENERIC and
                                   not re.fullmatch(r"[\d.]+", w)))
        if not nums and not words:
            return None
        best, best_score = None, 0.0
        for pid in paper.pids:
            text = paper.text[pid]
            low = paper.ntext(pid)
            if nums and not all(has_number(text, n) for n in nums):
                continue
            if words and not any(w in low for w in words):
                continue
            for s, e in cues.sentences(text):
                sent = text[s:e]
                if (pid, sent.strip()) in avoid or (nums and not all(has_number(sent, n) for n in nums)):
                    continue
                sl = norm_text(sent).lower()
                share = sum(1 for w in words if w in sl) / float(len(words)) if words else 1.0
                if share >= min_share and share > best_score:
                    best, best_score = {"source_id": paper.sid, "paragraph_id": pid, "quote": clip(text, s, e)}, share
        return best

    def metric_of(self, r):
        """The metric node of the same paper that a result is named after ('PCE 16.85% (...)' -> PCE)."""
        sid = r["papers"][0]
        head = norm_key(re.split(r"[\d(（]", r["name"], maxsplit=1)[0])
        if not head:
            return None
        for m in self.nodes.values():
            if m["type"] != "metric" or sid not in m["papers"]:
                continue
            keys = {norm_key(x) for x in [m["name"]] + m["aliases"]}
            if head in keys or any(k and len(k) >= 2 and head.endswith(k) for k in keys):
                return m
        return None

    def link_results(self):
        """A result named after a metric of the same paper gets its measured_by edge when the agent did not
        write one and the result's own quote names the metric."""
        have = {e["subject"] for e in self.edges if e["predicate_class"] == "measured_by"}
        for key in list(self.order):
            r = self.nodes[key]
            if r["type"] != "result" or r["origin"] == "script" or key in have:
                continue
            sid = r["papers"][0]
            best = self.metric_of(r)
            mention = r["mentions"][0]
            if best is None or not mentioned(best, mention["quote"]):
                continue
            self.edges.append({
                "subject": key, "predicate": "value_of", "predicate_class": "measured_by", "object": best["key"],
                "source_id": sid, "conditions": "", "attribution": mention["attribution"], "hedged": False,
                "negated": False, "evidence_strength": "explicit",
                "evidence": [{k: mention[k] for k in ("source_id", "paragraph_id", "quote")}],
                "derived": "added by rule: the result is named after this metric and its quote names the metric"})

    def reject(self, it, why):
        label = it.get("name") or " ".join(str(it.get(k) or "") for k in ("subject", "relation", "object")).strip() \
            or it.get("description") or it.get("question") or ""
        self.rejected.append({"at": it.get("at"), "kind": it.get("kind"), "item": label[:90], "reason": why})
        return None

    # ---- alignment ----------------------------------------------------------------------------------------
    def _alias_keys(self, n):
        return {norm_key(a) for a in n["aliases"] if a} | {norm_key(n["name"]), plural_key(n["name"])}

    def _ev_of(self, n, sid=None):
        m = next((m for m in n["mentions"] if sid is None or m["source_id"] == sid), n["mentions"][0])
        return {"source_id": m["source_id"], "paragraph_id": m["paragraph_id"], "quote": m["quote"]}

    def _definitions(self, paper):
        if not hasattr(paper, "_defs"):
            paper._defs = {}
            for pid in paper.pids:
                for d in cues.find_definitions(paper.text[pid]):
                    paper._defs.setdefault(d["short"], (d["long"], pid))
        return paper._defs

    def align(self, m_items):
        """Merge concept nodes across papers; record merges, refusals and near misses."""
        for it in m_items:
            if it["verdict"] == "different":
                a, b = self.pair(it["a"], it["b"])
                if a is not None and b is not None:
                    self.block_merge.add(frozenset((a["key"], b["key"])))
                    self.block_merge.add(frozenset((plural_key(a["name"]), plural_key(b["name"]))))
        sid_order = {p.sid: i for i, p in enumerate(self.papers)}
        concept = [self.nodes[k] for k in self.order if self.nodes[k]["scope"] == "concept"]
        for n in concept:
            if n.get("merged_into"):
                continue
            for o in concept:
                if o is n or o.get("merged_into") or set(o["papers"]) & set(n["papers"]):
                    continue
                if sid_order[o["papers"][0]] <= sid_order[n["papers"][0]]:
                    continue
                basis = self._merge_basis(n, o)
                if basis:
                    self._merge(n, o, basis, "rule")
        for it in m_items:
            a, b = self.pair(it["a"], it["b"], ground=it["verdict"])
            if a is None or b is None:
                missing = it["a"] if a is None else it["b"]
                self.reject(dict(it, kind="M", name="M %s | %s" % (it["a"][:30], it["b"][:30])),
                            "'%s' is not a node and no sentence of the papers names it this way; use the name "
                            "of a node or the paper's own wording" % missing[:50])
                continue
            a, b = self._root(a), self._root(b)
            if it["verdict"] == "same":
                if a is b:
                    rec = next((m for m in self.merged if m["key"] == a["key"]), None)
                    if rec and it["basis"]:
                        rec["basis"].append("agent: " + it["basis"])
                    continue
                if not it["basis"].strip():
                    self.reject(dict(it, kind="M", name="M same %s | %s" % (it["a"][:30], it["b"][:30])),
                                "a merge needs a basis: say why the two names are the same thing")
                    continue
                if set(a["papers"]) & set(b["papers"]):
                    # two names of one thing inside one paper: one node, the other name becomes an alias
                    shared = self.by_label[sorted(set(a["papers"]) & set(b["papers"]))[0].lower()]
                    if "instance" in (a["scope"], b["scope"]) and self._distinct_arms(a["name"], b["name"], shared):
                        self._separate(a, b, "two different groups or samples of one paper (a control and a "
                                             "treated arm, or two arms named side by side in a comparison); agent "
                                             "note: %s" % it["basis"], "rule")
                        self.notes.append("M same %s / %s not merged: different arms of one paper" % (
                            a["name"][:30], b["name"][:30]))
                        continue
                    if a["type"] != b["type"] and "concept" not in (a["type"], b["type"]):
                        self.notes.append("M same %s / %s: different entity types (%s, %s) in one paper; kept as "
                                          "two nodes" % (a["name"][:30], b["name"][:30], a["type"], b["type"]))
                        continue
                    self._merge(a, b, "agent: " + it["basis"], "agent", within=True)  # the first name is kept
                    continue
                if a["scope"] != "concept" or b["scope"] != "concept":
                    self._separate(a, b, "instance-level entities (%s, %s) are not merged across papers; agent "
                                         "note: %s" % (a["type"], b["type"], it["basis"] or "none"), "rule")
                    continue
                first, second = (a, b) if sid_order[a["papers"][0]] <= sid_order[b["papers"][0]] else (b, a)
                refusal = self._merge_refusal(a, b)
                if refusal:
                    self._separate(a, b, refusal + "; agent note: %s" % it["basis"], "rule")
                    self.notes.append("M same %s / %s not merged: %s" % (a["name"][:30], b["name"][:30], refusal))
                    continue
                basis = "agent: " + it["basis"]
                pair = frozenset((a["key"], b["key"]))
                ruled = [r for r in self.kept_separate if frozenset((r["a_key"], r["b_key"])) == pair]
                if ruled:  # the rule had kept them apart; the agent's stated basis decides, and both are on record
                    basis += " (the script alone had kept them apart: %s)" % ruled[0]["reason"]
                    self.kept_separate = [r for r in self.kept_separate if r not in ruled]
                self._merge(first, second, basis, "agent")
            elif a is b:
                self.notes.append("M different %s / %s: both names are one node of the same paper" % (
                    it["a"][:30], it["b"][:30]))
            else:
                self._separate(a, b, it["basis"] or "stated as different by the agent", "agent")

        def root_key(key):
            n = self.nodes.get(key)
            return self._root(n)["key"] if n is not None else key
        self.kept_separate = [r for r in self.kept_separate if root_key(r["a_key"]) != root_key(r["b_key"])]
        self._near_misses(concept)

    def _m_name(self, raw):
        """(name, aliases, paper or None, type or None) of a name as written on an M line: 'control device
        (paper A)', 'A: control device' and 'metric: PCE' all carry a hint beside the name."""
        typ, name = split_typed(norm_text(raw or "").strip())
        hint = None
        m = re.search(r"\s*[\(（\[]\s*(?:in |of |from )?(?:paper|source|论文)?[\s\-_]*([A-Za-z0-9\-]{1,30})\s*[\)）\]]\s*$",
                      name, re.I)
        if m:
            p = self.by_label.get(m.group(1).lower()) or self.by_label.get("paper-" + m.group(1).lower())
            if p is not None:
                hint, name = p, name[:m.start()].strip()
        m = re.match(r"^(?:paper[\s\-_]*)?([A-Za-z0-9\-]{1,30})\s*[:：]\s*(\S.*)$", name, re.I)
        if m and m.group(1).lower() in self.by_label:
            hint, name = self.by_label[m.group(1).lower()], m.group(2).strip()
        name, aliases = split_alias(name)
        return name, aliases, hint, typ

    def _text_entity(self, name, aliases, papers, strict):
        """Something an alignment line names that is no node: found in the text of one of `papers`.
        strict: the name or alias must stand in one sentence (the entity can then become a node).
        otherwise: the sentence that holds most of the name's words is quoted for a kept-apart record."""
        probe = {"name": name, "aliases": aliases, "type": "concept"}
        for p in papers:
            for pid in p.pids:
                if mentioned(probe, p.text[pid]) == "name":
                    span = self._best_sentence(p, pid, [probe])
                    if span is not None and mentioned(probe, p.text[pid][span[0]:span[1]]) == "name":
                        return p, {"source_id": p.sid, "paragraph_id": pid, "quote": clip(p.text[pid], *span)}
        if strict:
            return None, None
        for p in papers:
            ev = self._sentence_stating(p, name, min_share=0.5)
            if ev is not None:
                return p, ev
        return None, None

    def pair(self, raw_a, raw_b, ground=None):
        """The two entities an M line speaks about: the first name in one paper, the second in another paper.
        The same wording in two papers ("bandgap" / "bandgap") therefore gives two nodes, not one twice.
        ground='same': a name that is no node but stands in a paper's text becomes a concept node there.
        ground='different': such a name is represented by the sentence that names it, without a new node."""
        pa, pb = self._m_name(raw_a), self._m_name(raw_b)

        def in_papers(parsed):
            name, aliases, hint, _ = parsed
            out = []
            for p in ([hint] if hint else self.papers):
                n = self.resolve(name, p)
                if n is None:
                    n = next((x for x in (self.resolve(a, p) for a in aliases) if x is not None), None)
                if n is not None and p.sid in n["papers"] and n not in out:
                    out.append(n)
            return out
        cands_a, cands_b = in_papers(pa), in_papers(pb)
        for disjoint in (True, False):
            for a in cands_a:
                for b in cands_b:
                    if a is not b and (not disjoint or not set(a["papers"]) & set(b["papers"])):
                        return a, b
        a = cands_a[0] if cands_a else (self.resolve(pa[0], None) if not pa[2] else None)
        b = cands_b[0] if cands_b else (self.resolve(pb[0], None) if not pb[2] else None)
        if a is not None and a is b and ground:
            b = None  # the same node twice: the second name is looked for in another paper's text
        if ground and (a is None or b is None):
            made = []
            for parsed, have, other in ((pa, a, b), (pb, b, a)):
                if have is not None:
                    made.append(have)
                    continue
                name, aliases, hint, typ = parsed
                taken = set(other["papers"]) if other is not None else {x for m in made if m for x in m["papers"]}
                # another paper first; then the paper of the other name, where the two may be one thing under
                # two names (but not when this name is just the other node's own name)
                papers = [hint] if hint else [p for p in self.papers if p.sid not in taken] + [
                    p for p in self.papers if p.sid in taken and (other is None or self.resolve(name, p) is not other)]
                p, ev = self._text_entity(name, aliases, papers, strict=(ground == "same"))
                if p is None:
                    made.append(None)
                elif ground == "same":
                    before = len(self.rejected)
                    made.append(self.add_node({"type": typ or (other or {}).get("type") or "concept", "name": name,
                                               "aliases": aliases, "ref": "%s:%s" % (p.label, ev["paragraph_id"]),
                                               "quote": ev["quote"], "opts": {}, "flags": set(),
                                               "at": "alignment line"}, origin="alignment line"))
                    del self.rejected[before:]
                else:
                    made.append({"key": "text|%s|%s" % (p.sid, norm_key(name)), "name": name, "aliases": aliases,
                                 "type": typ or "concept", "scope": "concept", "papers": [p.sid],
                                 "mentions": [dict(ev, attribution="author")], "not_a_node": True})
            a, b = made
        return a, b

    def _root(self, n):
        while n.get("merged_into"):
            n = self.nodes[n["merged_into"]]
        return n

    def _merge_refusal(self, a, b):
        """Why a stated cross-paper merge of a and b would be wrong, or None."""
        wa = {plural_key(t) for t in tokens(a["name"])} - _GENERIC
        wb = {plural_key(t) for t in tokens(b["name"])} - _GENERIC
        if wa and wb and wa != wb and (wa < wb or wb < wa) and not (
                is_abbreviation(a["name"]) or is_abbreviation(b["name"])):
            broad, narrow = (a, b) if wa < wb else (b, a)
            return "'%s' is broader than '%s'; the added words name a state, part or kind, so the two are not " \
                   "one concept" % (broad["name"], narrow["name"])
        for x, y in ((a, b), (b, a)):
            for k in self.order:
                n = self._root(self.nodes[k])
                if n is x or n is y or not set(n["papers"]) & set(x["papers"]) or set(n["papers"]) & set(y["papers"]):
                    continue
                if plural_key(n["name"]) == plural_key(y["name"]) and n["scope"] == "concept":
                    return "%s has its own node named '%s'; '%s' is a different node of that paper" % (
                        n["papers"][0], n["name"], x["name"])
        return None

    def _merge_basis(self, a, b):
        if frozenset((a["key"], b["key"])) in self.block_merge or \
                frozenset((plural_key(a["name"]), plural_key(b["name"]))) in self.block_merge:
            return None
        same_name = plural_key(a["name"]) == plural_key(b["name"])
        shared = (self._alias_keys(a) & self._alias_keys(b)) - {""}
        if not same_name and not shared:
            return None
        pa, pb = self.by_label[a["papers"][0].lower()], self.by_label[b["papers"][0].lower()]
        for short in {x for x in a["aliases"] + b["aliases"] + [a["name"], b["name"]] if is_abbreviation(x)}:
            da, db = self._definitions(pa).get(short), self._definitions(pb).get(short)
            if da and db and norm_key(da[0]) != norm_key(db[0]) and jaccard(da[0], db[0]) < 0.5:
                self._separate(a, b, "abbreviation %s is defined differently: '%s' (%s:%s) vs '%s' (%s:%s)" % (
                    short, da[0], pa.label, da[1], db[0], pb.label, db[1]), "rule")
                return None
        if a["type"] != b["type"] and "concept" not in (a["type"], b["type"]):
            self._separate(a, b, "same wording (%s) but different entity types (%s in %s, %s in %s)" % (
                ", ".join(sorted(shared))[:40] or a["name"], a["type"], a["papers"][0], b["type"], b["papers"][0]),
                "rule")
            return None
        if same_name:
            if len(tokens(a["name"])) < 2 and not is_abbreviation(a["name"]):
                # one common word ("bandgap", "stability") may be the same quantity of two different objects:
                # it is merged only on a stated basis
                self._separate(a, b, "the same single word '%s' in both papers; it may refer to different "
                                     "objects or quantities, so it is not merged without a stated basis"
                               % a["name"], "rule")
                return None
            return "same name after normalization (case, hyphens, spacing, plural): '%s' / '%s'" % (a["name"],
                                                                                                    b["name"])
        only_abbrev = all(is_abbreviation(x) for x in a["aliases"] + b["aliases"] + [a["name"], b["name"]]
                          if norm_key(x) in shared)
        if only_abbrev and jaccard(a["name"], b["name"]) < 0.5 and not (
                is_abbreviation(a["name"]) or is_abbreviation(b["name"])):
            self._separate(a, b, "only the abbreviation is shared and the long forms differ ('%s' vs '%s')" % (
                a["name"], b["name"]), "rule")
            return None
        return "shared name or alias: %s" % ", ".join(sorted(shared))[:80]

    def _merge(self, a, b, basis, by, within=False):
        b["merged_into"] = a["key"]
        for x in [b["name"]] + b["aliases"]:
            if norm_key(x) != norm_key(a["name"]) and x not in a["aliases"]:
                a["aliases"].append(x)
        a["papers"] = a["papers"] + [s for s in b["papers"] if s not in a["papers"]]
        a["mentions"] = a["mentions"] + b["mentions"]
        if a["type"] == "concept" and b["type"] != "concept":
            a["type"], a["scope"] = b["type"], b["scope"]
        for e in self.edges:
            for role in ("subject", "object"):
                if e[role] == b["key"]:
                    e[role] = a["key"]
        # the two nodes may have been linked to each other or to the same third node: no loop, no double edge
        kept = []
        for e in self.edges:
            if e["subject"] == e["object"]:
                continue
            twin = next((x for x in kept if (x["subject"], x["predicate"], x["object"], x["source_id"]) ==
                         (e["subject"], e["predicate"], e["object"], e["source_id"])), None)
            if twin is not None:
                twin["evidence"] += [v for v in e["evidence"] if v not in twin["evidence"]][:2]
                continue
            kept.append(e)
        self.edges = kept
        if within:
            self.same_paper_merges.append({
                "kept_name": a["name"], "alias_added": b["name"], "paper": a["papers"][0], "basis": basis,
                "decided_by": by, "evidence": [self._ev_of(a, a["papers"][0]), b["mentions"][0] and {
                    k: b["mentions"][0][k] for k in ("source_id", "paragraph_id", "quote")}]})
            return
        rec = next((m for m in self.merged if m["key"] == a["key"]), None)
        if rec is None:
            rec = {"key": a["key"], "names": [a["name"]], "papers": [], "basis": [], "decided_by": by,
                   "evidence": [self._ev_of(a, a["papers"][0])],
                   "scope_note": "the concept is the same; samples, instances, conditions and values of each "
                                 "paper stay separate"}
            self.merged.append(rec)
        rec["names"].append(b["name"])
        rec["papers"] = list(a["papers"])
        rec["basis"].append(basis)
        for side in (a, b):
            mine = [m for m in side["mentions"] if m["source_id"] == side["papers"][0]] if side is b else \
                [m for m in a["mentions"] if m["source_id"] == rec["evidence"][0]["source_id"]]
            if mine and all(m.get("attribution") == "cited" for m in mine):
                note = "in %s the term stands in a sentence about other work: the merge says the term is the " \
                       "same, not that %s reports a finding on it" % (mine[0]["source_id"], mine[0]["source_id"])
                if note not in rec["basis"]:
                    rec["basis"].append(note)
        rec["evidence"].append(self._ev_of(b, b["papers"][0]))
        if by == "agent":
            rec["decided_by"] = "agent"

    def _occurrences(self, node, sids):
        """How often the node's name or an alias is written in each of the given papers (a checkable fact)."""
        out = {}
        for sid in sids:
            p = self.by_label[sid.lower()]
            text = norm_text(" ".join(p.text[x] for x in p.pids))
            n = 0
            for s in dict.fromkeys([node["name"]] + node["aliases"]):
                s = norm_text(s)
                if len(s) < 2:
                    continue
                flags = 0 if (len(s) <= 4 or is_abbreviation(s)) else re.I
                n += len(re.findall(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", text, flags))
            out[sid] = n
        return out

    def _separate(self, a, b, reason, by):
        pair = frozenset((a["key"], b["key"]))
        if any(frozenset((r["a_key"], r["b_key"])) == pair for r in self.kept_separate):
            return
        self.kept_separate.append({"a_key": a["key"], "b_key": b["key"], "a": a["name"], "b": b["name"],
                                   "a_papers": list(a["papers"]), "b_papers": list(b["papers"]),
                                   "reason": reason, "decided_by": by,
                                   "term_occurrences": {"a_in_b_papers": self._occurrences(a, b["papers"]),
                                                        "b_in_a_papers": self._occurrences(b, a["papers"])},
                                   "evidence": [self._ev_of(a), self._ev_of(b)]})

    def _near_misses(self, concept):
        """Candidates that look alike but are not merged; kept as records so the decision can be reviewed."""
        live = [n for n in concept if not n.get("merged_into")]
        cands = []
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if set(a["papers"]) & set(b["papers"]):
                    continue
                ta, tb = set(tokens(a["name"])) - _GENERIC, set(tokens(b["name"])) - _GENERIC
                if not ta or not tb:
                    continue
                if ta < tb or tb < ta:
                    broad, narrow = (a, b) if ta < tb else (b, a)
                    cands.append((0.9, a, b, "'%s' is broader than '%s'; a broader and a narrower term are not "
                                             "merged" % (broad["name"], narrow["name"])))
                elif len(ta & tb) / float(len(ta | tb)) >= 0.5:
                    cands.append((len(ta & tb) / float(len(ta | tb)), a, b,
                                  "similar wording (%s) but no shared name or alias; not merged without a stated "
                                  "basis" % ", ".join(sorted(ta & tb))[:60]))
        for _, a, b, reason in sorted(cands, key=lambda c: -c[0])[:10]:
            self._separate(a, b, reason, "rule")
        self._instance_twins()

    def _instance_twins(self):
        """Samples, datasets and conditions worded alike in two papers: kept apart on record, because a shared
        wording ("control group", "37 °C") does not make them the same physical sample, cohort or setting."""
        stop = {"the", "a", "an", "of", "and", "in", "with", "for", "at", "on", "by"}
        live = [self.nodes[k] for k in self.order if not self.nodes[k].get("merged_into")
                and self.nodes[k]["type"] in ("sample", "dataset", "condition")]
        cands = []
        for i, a in enumerate(live):
            for b in live[i + 1:]:
                if set(a["papers"]) & set(b["papers"]):
                    continue
                ta = {plural_key(t) for t in tokens(a["name"])} - stop
                tb = {plural_key(t) for t in tokens(b["name"])} - stop
                if not ta or not tb:
                    continue
                share = len(ta & tb) / float(len(ta | tb))
                if plural_key(a["name"]) == plural_key(b["name"]) or share >= 0.5:
                    cands.append((share, a, b))
        for _, a, b in sorted(cands, key=lambda c: -c[0])[:8]:
            self._separate(a, b, "'%s' (%s) and '%s' (%s) are worded alike, but a %s belongs to its own paper: "
                                 "different physical samples, cohorts, datasets or settings, so they are not merged"
                           % (a["name"], a["papers"][0], b["name"], b["papers"][0], a["type"]), "rule")

    # ---- ids, conflicts ------------------------------------------------------------------------------------
    def finish(self):
        """Assign stable ids and return the graph dict."""
        reg = self.registry
        live = [self.nodes[k] for k in self.order if not self.nodes[k].get("merged_into")]
        used = set()
        n_script = 0
        for n in live:
            keys = [n["key"]] + [k for k in self.order if self._root(self.nodes[k]) is n and k != n["key"]]
            if all(self.nodes[k]["origin"] == "script" for k in keys):
                n_script += 1  # script seeds get temporary ids; permanent ids are for the agent's graph only
                n["id"] = "S%03d" % n_script
                continue
            nid = next((reg["nodes"][k] for k in keys if k in reg["nodes"] and reg["nodes"][k] not in used), None)
            if nid is None:
                nid = "N%04d" % reg["next_n"]
                reg["next_n"] += 1
            used.add(nid)
            for k in keys:
                reg["nodes"][k] = nid
            n["id"] = nid
        key_to_id = {k: self._root(self.nodes[k])["id"] for k in self.order}
        seen = set()
        for e in self.edges:
            e["subject"], e["object"] = key_to_id[e["subject"]], key_to_id[e["object"]]
            ek = "%s|%s|%s|%s|%s" % (e["source_id"], e["subject"], e["predicate"], e["object"],
                                     e["evidence"][0]["paragraph_id"])
            eid = reg["edges"].get(ek)
            if eid is None or eid in seen:
                eid = "E%04d" % reg["next_e"]
                reg["next_e"] += 1
                reg["edges"][ek] = eid
            seen.add(eid)
            e["id"] = eid
        by_id = {n["id"]: n for n in live}
        for e in self.edges:
            e["subject_name"], e["object_name"] = by_id[e["subject"]]["name"], by_id[e["object"]]["name"]
            first = ("id", "subject", "subject_name", "predicate", "predicate_class", "object", "object_name",
                     "source_id", "conditions", "value")
            ordered = {k: e[k] for k in first if k in e}
            ordered.update({k: v for k, v in e.items() if k not in ordered})
            e.clear()
            e.update(ordered)
        for rec in self.merged:
            rec["node_id"] = key_to_id.get(rec.pop("key"))
        for rec in self.kept_separate:
            rec["a_id"], rec["b_id"] = key_to_id.get(rec.pop("a_key")), key_to_id.get(rec.pop("b_key"))
            if rec["a_id"] is None or rec["b_id"] is None:
                rec["note"] = "a name without an id is not a node of the graph; the sentence that names it is " \
                              "quoted as evidence"
        for rec in self.same_paper_merges:
            rec["node_id"] = next((n["id"] for n in live if n["name"] == rec["kept_name"] and
                                   rec["paper"] in n["papers"]), None)
        self._auto_conflicts()
        degree = {}
        for e in self.edges:
            for r in ("subject", "object"):
                degree[e[r]] = degree.get(e[r], 0) + 1
        nodes = []
        for n in live:
            out = {"id": n["id"], "type": n["type"], "name": n["name"], "aliases": n["aliases"],
                   "scope": n["scope"], "papers": n["papers"], "degree": degree.get(n["id"], 0),
                   "evidence": n["mentions"], "origin": n["origin"]}
            for k in ("type_as_written", "value", "unit", "auto_created"):
                if n.get(k):
                    out[k] = n[k]
            nodes.append(out)
        return {"nodes": nodes, "edges": self.edges, "merged": self.merged, "kept_separate": self.kept_separate,
                "same_paper_merges": self.same_paper_merges,
                "conflicts": self.conflicts, "not_reported": self.not_reported, "rejected": self.rejected,
                "repairs": self.repairs, "notes": self.notes}

    def add_conflict(self, it):
        evs, papers_of = [], []
        for v in it["evidence"]:
            ev, why = self.evidence(v["ref"], v["quote"])
            if ev is None:
                return self.reject(it, why)
            evs.append({k: ev[k] for k in ("source_id", "paragraph_id", "quote")})
            papers_of.append(ev["_paper"])
        desc = norm_text(it["description"])
        # every number of the description must stand in one of the two quoted sentences. When a cited
        # sentence holds none of them, the sentence of that paper that does is cited instead (a wrong
        # sentence number is the usual cause); a number found nowhere means the line is refused.
        nums = claim_numbers(desc)
        lost = [n for n in nums if not any(has_number(v["quote"], n) for v in evs)]
        if lost:
            for i, v in enumerate(evs):
                if any(has_number(v["quote"], n) for n in nums):
                    continue
                paper = papers_of[i]
                better, best_hits = None, 0
                for pid in [v["paragraph_id"]] + [p for p in paper.pids if p != v["paragraph_id"]]:
                    text = paper.text[pid]
                    for s, e in cues.sentences(text):
                        hits = sum(1 for n in lost if has_number(text[s:e], n))
                        if hits > best_hits and not any(x["paragraph_id"] == pid and x["quote"] == clip(text, s, e)
                                                        for x in evs):
                            better, best_hits = {"source_id": paper.sid, "paragraph_id": pid,
                                                 "quote": clip(text, s, e)}, hits
                if better is not None:
                    self.repairs.append({"at": it.get("at"), "item": desc[:60],
                                         "repair": "evidence moved from %s to %s, the sentence that holds the "
                                                   "numbers of the description" % (v["paragraph_id"],
                                                                                   better["paragraph_id"])})
                    evs[i] = better
                    lost = [n for n in lost if not has_number(better["quote"], n)]
        lost = [n for n in lost if not supported_number(n, [v["quote"] for v in evs])]
        words = [w for w in tokens(desc) if len(w) > 3 and w not in _GENERIC]
        for n in list(lost)[:2]:
            # a number of the description that neither sentence holds: the sentence of the same papers that
            # states it is quoted as a further piece of evidence
            if n not in lost:
                continue
            best, best_score = None, -1
            for paper in dict.fromkeys(papers_of):
                for pid in paper.pids:
                    text = paper.text[pid]
                    if not has_number(text, n):
                        continue
                    for s, e in cues.sentences(text):
                        if has_number(text[s:e], n):
                            low = text[s:e].lower()
                            score = sum(1 for w in words if w in low) + 2 * sum(
                                1 for x in nums if x != n and has_number(text[s:e], x))
                            if score > best_score:
                                best, best_score = {"source_id": paper.sid, "paragraph_id": pid,
                                                    "quote": clip(text, s, e),
                                                    "role": "holds the value %s of the description" % n}, score
            if best is not None and len(evs) < 4:
                evs.append(best)
                lost = [x for x in lost if not has_number(best["quote"], x)]
        if lost:
            return self.reject(it, "number %s of the description is in no sentence of the cited papers; cite "
                                   "the sentences that state the two sides" % ", ".join(lost[:4]))
        if len(evs) >= 2 and all(v == evs[0] for v in evs[1:]):
            return self.reject(it, "both references give the same sentence; a conflict needs the two "
                                   "statements that disagree")
        keys = {(v["source_id"], v["paragraph_id"], v["quote"]) for v in evs}
        for old in self.conflicts:
            if {(v["source_id"], v["paragraph_id"], v["quote"]) for v in old["evidence"]} == keys or \
                    jaccard(old["description"], desc) >= 0.7:
                return old  # the same conflict written twice (for example in a repair file) is one record
        papers = sorted({v["source_id"] for v in evs})
        rec = {"kind": "stated by the agent", "description": desc,
               "papers": papers, "same_paper": len(papers) == 1, "evidence": evs,
               "handling": "both statements are kept; neither is merged or averaged"}
        self.conflicts.append(rec)
        return rec

    def _auto_conflicts(self):
        seen = [{(v["source_id"], v["paragraph_id"], v["quote"]) for v in c["evidence"]} for c in self.conflicts]
        for i, a in enumerate(self.edges):
            for b in self.edges[i + 1:]:
                same = (a["subject"], a["object"]) == (b["subject"], b["object"])
                swap = (a["subject"], a["object"]) == (b["object"], b["subject"])
                kind = None
                if same and OPPOSITE.get(a["predicate_class"]) == b["predicate_class"] and a["negated"] == b["negated"]:
                    kind = "opposite effects"
                elif same and a["predicate"] == b["predicate"] and a["negated"] != b["negated"]:
                    kind = "asserted and negated"
                elif swap and a["predicate_class"] == b["predicate_class"] == "outperforms":
                    kind = "ranking reversed"
                if kind:
                    key = {(v["source_id"], v["paragraph_id"], v["quote"]) for v in (a["evidence"][0],
                                                                                    b["evidence"][0])}
                    if key in seen or len(key) < 2:
                        continue  # already stated by the agent, or one sentence read two ways
                    seen.append(key)
                    papers = sorted({a["source_id"], b["source_id"]})
                    self.conflicts.append({
                        "kind": kind, "edges": [a["id"], b["id"]], "papers": papers, "same_paper": len(papers) == 1,
                        "description": "%s %s %s vs %s %s %s" % (a["subject_name"], a["predicate"], a["object_name"],
                                                                 b["subject_name"], b["predicate"], b["object_name"]),
                        "conditions": [a["conditions"], b["conditions"]],
                        "evidence": [a["evidence"][0], b["evidence"][0]],
                        "handling": "both edges are kept; check whether the conditions differ before reading it as "
                                    "a contradiction"})

    def add_not_reported(self, it):
        scope = (it.get("scope") or "*").strip()
        paper = self.by_label.get(scope.lower())
        note, kept, evs = norm_text(it.get("note") or ""), [], []
        # what the note says the paper does report must be checkable like any other statement: a sentence
        # of the note whose numbers stand in no cited paragraph (or, without a reference, nowhere in the
        # paper) is left out; the item itself, which names what is missing, stays
        for claim in split_claims(note):
            refs = [self.sentence_of(m.group(0)) for m in _REF_IN_TEXT.finditer(claim)]
            refs = [r for r in refs if r[0] is not None]
            pool = [p.text[pid] for p, pid, _ in refs] or [
                p.text[pid] for p in ([paper] if paper else self.papers) for pid in p.pids]
            lost = [n for n in claim_numbers(claim) if not supported_number(n, pool)]
            if lost:
                self.repairs.append({"at": it.get("at"), "item": "X %s" % norm_text(it["what"])[:50],
                                     "repair": "a sentence of the note was left out: a number in it is not in "
                                               "the text it points to"})
                continue
            kept.append(claim)
            for p, pid, sent in refs:
                ev = {"source_id": p.sid, "paragraph_id": pid, "quote": sent or clip(p.text[pid], *(
                    cues.sentences(p.text[pid]) or [(0, len(p.text[pid]))])[0])}
                if ev not in evs and len(evs) < 4:
                    evs.append(ev)
        note = _REF_IN_TEXT.sub(lambda m: "%s:%s" % (self.paragraph_of(m.group(0))[0].sid,
                                                    self.paragraph_of(m.group(0))[1])
                                if self.paragraph_of(m.group(0))[0] else m.group(0), "".join(kept).strip())
        rec = {"scope": paper.sid if paper else "all papers", "item": norm_text(it["what"]), "checked": note}
        if evs:
            rec["evidence"] = evs
        if not any(x["scope"] == rec["scope"] and jaccard(x["item"], rec["item"]) >= 0.7 for x in self.not_reported):
            self.not_reported.append(rec)


def similar_names(nodes, limit=8):
    """Pairs of nodes of one paper whose names differ only by general words or by one added word: they may be
    one thing under two names. Shown to the agent for a decision; never merged by rule."""
    live = [n for n in nodes if n.get("origin") != "script" and len(n["papers"]) == 1 and
            n["type"] not in ("result", "conclusion", "condition")]
    out = []
    for i, a in enumerate(live):
        ta = set(tokens(a["name"])) - _GENERIC
        for b in live[i + 1:]:
            if a["papers"] != b["papers"] or (a["type"] != b["type"] and "concept" not in (a["type"], b["type"])):
                continue
            tb = set(tokens(b["name"])) - _GENERIC
            if not ta or not tb:
                continue
            if ta == tb:
                out.append((0, a["name"], b["name"]))
            elif (ta < tb or tb < ta) and len(ta ^ tb) == 1:
                out.append((1, a["name"], b["name"]))
    out.sort(key=lambda x: x[0])
    return ["%s / %s" % (a[:40], b[:40]) for _, a, b in out[:limit]]


def seed_items(paper, limit=12):
    """Script-only starting nodes for a paper nobody has extracted yet: abbreviations the text itself defines
    and uses again. They are marked origin=script and disappear once the agent writes fragments for the paper."""
    counts, out = {}, []
    for pid in paper.pids:
        for d in cues.find_definitions(paper.text[pid]):
            short, long_form = d["short"], d["long"]
            if short in counts or len(long_form) < 6:
                continue
            uses = sum(len(re.findall(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(short), paper.text[p]))
                       for p in paper.pids)
            counts[short] = uses
            s, e = d.get("start", 0), d.get("end", 0)
            quote = paper.text[pid][max(0, s):e] if e > s else "%s (%s)" % (long_form, short)
            out.append((uses, {"kind": "N", "type": "concept", "name": long_form, "aliases": [short],
                               "ref": "%s:%s" % (paper.label, pid), "quote": quote, "opts": {}, "flags": set(),
                               "at": "script"}))
    return [it for uses, it in sorted(out, key=lambda x: -x[0]) if uses >= 3][:limit]


# ==== query =======================================================================================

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
    """An edge inside a query result: its first quote only; the full edge with all quotes is in the graph."""
    view = {k: e[k] for k in ("id", "subject", "subject_name", "predicate", "object", "object_name", "source_id",
                              "attribution", "negated", "evidence_strength")}
    if e.get("conditions"):
        view["conditions"] = e["conditions"]
    view["evidence"] = [{k: v for k, v in x.items() if k in ("source_id", "paragraph_id", "quote")}
                        for x in e["evidence"][:1]]
    if len(e["evidence"]) > 1:
        view["more_quotes_in_graph"] = len(e["evidence"]) - 1
    return view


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
        if answer and not graph["merged"] and re.search(
                r"(?i)\bshared?\b|\bboth papers\b|\bin common\b|共享|共同使用|两篇都|两篇均", answer):
            checks.append("the answer speaks of a concept shared by the papers, but the graph has no merge record: "
                          "write  M same | name in one paper | name in the other | basis  for it, or drop the claim")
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
