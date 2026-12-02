"""Text normalization and statement cues.

textnorm:
    Text normalization, alias keys and verbatim quote location.

cues:
    Sentence spans, abbreviation definitions (Schwartz-Hearst) and lexical cues.
"""

from difflib import SequenceMatcher
import re
import unicodedata


# ==== textnorm ====================================================================================

_DASHES = "‐‑‒–—―−⁃﹣－"
_SINGLE_QUOTES = "‘’‚‛′´`"
_DOUBLE_QUOTES = "“”„‟″«»"
_INVISIBLE = "­​‌‍⁠﻿"

_TRANS = {}
for _c in _DASHES:
    _TRANS[ord(_c)] = "-"
for _c in _SINGLE_QUOTES:
    _TRANS[ord(_c)] = "'"
for _c in _DOUBLE_QUOTES:
    _TRANS[ord(_c)] = '"'
for _c in _INVISIBLE:
    _TRANS[ord(_c)] = None

_GREEK = {
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta",
    "ε": "epsilon", "ζ": "zeta", "η": "eta", "θ": "theta",
    "κ": "kappa", "λ": "lambda", "μ": "mu", "ν": "nu",
    "π": "pi", "ρ": "rho", "σ": "sigma", "τ": "tau",
    "φ": "phi", "χ": "chi", "ψ": "psi", "ω": "omega",
}


def norm_text(s):
    """Unicode-normalize, unify dashes and quotes, collapse whitespace."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s)).translate(_TRANS)
    return re.sub(r"\s+", " ", s).strip()


def norm_key(s):
    """Alias key: case-folded, greek spelled out, punctuation and spaces removed."""
    s = norm_text(s).casefold()
    s = "".join(_GREEK.get(ch, ch) for ch in s)
    return re.sub(r"[\W_]+", "", s)


def singular(word):
    w = word
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def plural_key(s):
    """Alias key with the last word singularized (efficiencies -> efficiency)."""
    parts = [p for p in re.split(r"[\W_]+", norm_text(s).casefold()) if p]
    if not parts:
        return ""
    if not parts[-1].isupper() and parts[-1].isalpha():
        parts[-1] = singular(parts[-1])
    return norm_key(" ".join(parts))


def tokens(s):
    return [t for t in re.split(r"[\W_]+", norm_text(s).casefold()) if t]


def jaccard(a, b):
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / float(len(ta | tb))


def is_abbreviation(s):
    s = norm_text(s)
    return 2 <= len(s) <= 12 and " " not in s and sum(1 for c in s if c.isupper()) >= 2


def _alnum_map(text):
    """Case-folded alphanumeric projection of text with a map back to original indices."""
    chars, idx = [], []
    for i, ch in enumerate(text):
        if ch.isalnum():
            for c in ch.casefold():
                chars.append(c)
                idx.append(i)
    return "".join(chars), idx


def _span_from_alnum(text, idx, a, b):
    start = idx[a]
    end = idx[b - 1] + 1
    while start > 0 and text[start - 1].isalnum():
        start -= 1
    while end < len(text) and text[end].isalnum():
        end += 1
    return start, end


def locate_quote(quote, text, allow_approximate=True):
    """Find a quote inside a paragraph.

    Returns a dict {match, start, end, verbatim, ratio} or None. `verbatim` is always the exact
    substring of `text`, so a stored quote can be checked by a plain substring test later.
    match is one of exact, normalized, ellipsis, approximate.
    """
    if not quote or not text:
        return None
    q = str(quote).strip().strip('"').strip()
    if not q:
        return None
    pos = text.find(q)
    if pos >= 0:
        return {"match": "exact", "start": pos, "end": pos + len(q), "verbatim": q, "ratio": 1.0}

    tn, tidx = _alnum_map(text)
    if not tn:
        return None

    parts = [p for p in re.split(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*", q) if p.strip()]
    if len(parts) > 1:
        cursor, first, last = 0, None, None
        for p in parts:
            pn, _ = _alnum_map(p)
            if len(pn) < 4:
                continue
            k = tn.find(pn, cursor)
            if k < 0:
                first = None
                break
            if first is None:
                first = k
            last = k + len(pn)
            cursor = last
        if first is not None and last is not None:
            s, e = _span_from_alnum(text, tidx, first, last)
            return {"match": "ellipsis", "start": s, "end": e, "verbatim": text[s:e], "ratio": 1.0}

    qn, _ = _alnum_map(q)
    if len(qn) < 3:
        return None
    k = tn.find(qn)
    if k >= 0:
        s, e = _span_from_alnum(text, tidx, k, k + len(qn))
        return {"match": "normalized", "start": s, "end": e, "verbatim": text[s:e], "ratio": 1.0}

    if not allow_approximate or len(qn) < 12:
        return None
    sm = SequenceMatcher(None, tn, qn, autojunk=False)
    m = sm.find_longest_match(0, len(tn), 0, len(qn))
    if m.size < max(8, int(0.4 * len(qn))):
        return None
    start = max(0, m.a - m.b)
    end = min(len(tn), start + len(qn))
    ratio = SequenceMatcher(None, tn[start:end], qn, autojunk=False).ratio()
    if ratio < 0.85:
        return None
    s, e = _span_from_alnum(text, tidx, start, end)
    return {"match": "approximate", "start": s, "end": e, "verbatim": text[s:e], "ratio": round(ratio, 3)}


def sentence_around(text, start, end, max_len=300):
    """Expand a span to the enclosing sentence, capped at max_len characters."""
    left = max(text.rfind(". ", 0, start), text.rfind("; ", 0, start))
    s = 0 if left < 0 else left + 2
    right = text.find(". ", end)
    e = len(text) if right < 0 else right + 1
    if e - s > max_len:
        s = max(s, start - (max_len - (end - start)) // 2)
        e = min(len(text), s + max_len)
    return text[s:e].strip()


# ==== cues ========================================================================================

_SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+(?=[A-Z(\[\"“\u4e00-\u9fff])|(?<=[。！？；])\s*(?=\S)")
_NO_BREAK = re.compile(r"(?:\bet al|\be\.g|\bi\.e|\bFigs?|\bEqs?|\bRefs?|\bvs|\bca|\bapprox|\bNo|\bDr|\bProf|\bSec|"
                       r"\bTab|\bvol|\bcf|\bresp|\bSuppl?|\betc)\.$", re.I)
_PAREN = re.compile(r"\(([^()]{1,16})\)")

CITATION = re.compile(
    r"\[\d+(?:\s*[,–-]\s*\d+)*\]|\bet al\.|\b(?:previous(?:ly)?|prior|earlier) "
    r"(?:stud|work|report)|\bha(?:s|ve) been (?:reported|shown|demonstrated)|\breported (?:by|in)\b",
    re.I)
OWN_WORK = re.compile(r"\b(?:we|our|this (?:work|study|paper)|in this (?:work|study|paper)|herein|here,|the present "
                      r"(?:work|study|results)|our results|the results (?:show|indicate|demonstrate))\b", re.I)
INTRO_SECTION = re.compile(r"introduc|background|related work|literature", re.I)


def attribution_of(sentence, section="", prev_sentence=""):
    """'cited' when the sentence reports someone else's finding, 'author' otherwise.

    A trailing citation on a results sentence that states the authors' own observation stays 'author'.
    In the Introduction, a sentence that follows a cited sentence and continues it ("Similarly", "Additionally",
    "In addition", "Moreover") is cited even without its own bracket.
    """
    s = sentence or ""
    if OWN_WORK.search(s):
        return "author"
    intro = bool(INTRO_SECTION.search(section or ""))
    if re.search(r"\bet al\.|\breported (?:by|in)\b|\bha(?:s|ve) been (?:reported|shown|demonstrated)\b", s, re.I):
        return "cited"
    if CITATION.search(s):
        return "cited" if intro else "author"
    if intro and re.match(r"\s*(?:similarly|additionally|in addition|moreover|likewise|also|meanwhile)\b", s, re.I) \
            and CITATION.search(prev_sentence or ""):
        return "cited"
    return "author"
HEDGE = re.compile(
    r"\b(?:may|might|could (?:be|possibly|potentially)|possibly|presumably|likely|unlikely|"
    r"suggest(?:s|ed|ing)?|appear(?:s|ed)? to|"
    r"seem(?:s|ed)? to|speculat\w*|tentativ\w*|hypothes\w*|probabl\w*|perhaps|anticipat\w*|expected to|"
    r"can be attributed|is attributed|we attribute|may be associated|is believed|are believed)\b|"
    r"可能|或许|推测|有望", re.I)
# a difference that the sentence itself calls not significant is no improvement, reduction or ranking
NOT_SIGNIFICANT = re.compile(
    r"\b(?:not (?:statistically )?significant|no (?:statistically )?significant|non-?significant|insignificant|"
    r"without (?:statistical )?significan\w+|did not (?:differ|reach (?:statistical )?significance)|"
    r"no (?:obvious |marked |clear |notable )?differences?\b)|"
    r"[Pp]\s*[>＞≥]\s*0?\.0?5|无显著|不显著|无统计学|没有显著", re.I)
DISCUSSION_ONLY = re.compile(r"discussion|讨论", re.I)
RESULT_SECTION = re.compile(r"result|finding|结果", re.I)
# a design rationale or an intention: stated outright by the authors, yet not something this paper measured
RATIONALE = re.compile(
    r"\b(?:(?:is|are|was|were) based on (?:its|their|the)|(?:selection|choice) of\b[^.]{0,60}\bbased on|"
    r"intended to|designed to|aim(?:s|ed)? to|with the (?:aim|goal) of|in principle|theoretically|"
    r"is proposed to|are proposed to)\b|旨在|预期|设计思路", re.I)
SELF = re.compile(r"\b(?:we|our|this (?:work|study|paper)|in this (?:work|study|paper)|herein)\b", re.I)
NEGATION = re.compile(r"\b(?:no|not|neither|nor|never|none|without|fail(?:ed|s)? to|did not|does not|"
                      r"no longer|lack(?:s|ed)?)\b", re.I)


def sentences(text):
    """Return (start, end) spans of the sentences in text."""
    spans, pos = [], 0
    for m in _SENT_SPLIT.finditer(text):
        # "Chavan et al. [59] achieved ..." and "Fig. 2 shows" are one sentence, not two
        if _NO_BREAK.search(text[max(pos, m.start() - 10):m.start()]) or m.start() - pos < 12:
            continue
        head = text[pos:m.start()]
        if head.count("(") > head.count(")") or head.count("[") > head.count("]"):
            continue  # "(CB: -4.4 eV; VB: -8.4 eV)" stays inside its sentence
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


def sentence_of(text, index):
    for s, e in sentences(text):
        if s <= index <= e:
            return s, e
    return 0, len(text)


def _best_long_form(short, long_text):
    s_idx, l_idx = len(short) - 1, len(long_text) - 1
    while s_idx >= 0:
        c = short[s_idx].lower()
        if not c.isalnum():
            s_idx -= 1
            continue
        while (l_idx >= 0 and long_text[l_idx].lower() != c) or (
                s_idx == 0 and l_idx > 0 and long_text[l_idx - 1].isalnum()):
            l_idx -= 1
        if l_idx < 0:
            return None
        l_idx -= 1
        s_idx -= 1
    l_idx = long_text.rfind(" ", 0, l_idx + 1) + 1
    return long_text[l_idx:]


def find_definitions(text):
    """Find 'long form (SHORT)' abbreviation definitions with their character spans."""
    out = []
    for m in _PAREN.finditer(text):
        short = re.split(r"[;,]", m.group(1))[0].strip()
        if not (2 <= len(short) <= 12) or not short[0].isalnum():
            continue
        if len(short.split()) > 2 or not any(c.isupper() for c in short):
            continue
        pre = text[:m.start()].rstrip()
        words = pre.split()
        max_words = min(len(short) + 5, len(short) * 2)
        cand = " ".join(words[-max_words:])
        lf = _best_long_form(short, cand)
        if not lf:
            continue
        lf = lf.strip(" ,;:")
        # a long form never spans another parenthesised definition or a structure separator
        if ")" in lf:
            lf = lf.rsplit(")", 1)[1].strip(" ,;:/")
        if "/" in lf and short.lower() not in ("".join(w[0] for w in re.split(r"[\s/\-]+", lf) if w).lower(),):
            lf = lf.rsplit("/", 1)[1].strip()
        lf = re.sub(r"^(?:the|a|an|and|or|of|by|with|using|via|in|on)\s+", "", lf, flags=re.I)
        if not lf or len(lf) <= len(short) or len(lf.split()) > max_words:
            continue
        if lf[0].islower() and short[0].isupper() and lf[0] != short[0].lower():
            continue
        if lf.lower() == short.lower():
            continue
        pos = pre.rfind(lf)
        if pos < 0:
            continue
        out.append({"short": short, "long": lf, "start": pos, "end": m.end()})
    return out


def citation_marked(s):
    return bool(CITATION.search(s or ""))


def hedged(s):
    return bool(HEDGE.search(s or ""))


def self_claim(s):
    return bool(SELF.search(s or ""))
