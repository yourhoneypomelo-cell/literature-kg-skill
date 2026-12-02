"""Text normalization, alias keys and verbatim quote location."""
import re
import unicodedata
from difflib import SequenceMatcher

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
