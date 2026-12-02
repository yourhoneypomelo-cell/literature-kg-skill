"""Graph preview: an editable SVG and a PNG of the same layout.

Layout: one lane per paper with its samples, results and conditions on the outside and its concepts on the
inside, and the concepts shared by papers in the middle. Edges are curves between boxes with an arrowhead and
the relation name; hedged or cited edges are dashed. The PNG is rendered by an SVG converter when one is
installed (cairosvg, rsvg-convert, inkscape, ImageMagick), otherwise drawn here in pure Python.
"""
import os
import shutil
import struct
import subprocess
import zlib
from xml.sax.saxutils import escape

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
