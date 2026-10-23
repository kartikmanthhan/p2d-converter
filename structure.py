"""Logical structure (PDF32000 §14.7-14.8, Tagged PDF) -> document block model.

Tagged files: the StructTreeRoot says what every piece of content *is*
(H1, P, Table/TR/TD, L/LI/Lbl/LBody, Figure ...) and MCIDs tie it to the glyphs
the content interpreter positioned. Untagged files fall back to geometry.
"""
import bisect
import collections
import re
import struct
import unicodedata
import zlib

from pdf_parser import Stream, Ref, decode_filters
from content import Interpreter

STANDARD = {
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption", "TOC", "TOCI", "Index",
    "NonStruct", "Private", "P", "H", "H1", "H2", "H3", "H4", "H5", "H6", "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot", "Span", "Quote", "Note", "Reference",
    "BibEntry", "Code", "Link", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
    "Figure", "Formula", "Form", "Title", "Aside", "FENote", "Sub", "Em", "Strong",
}
PARA_TAGS = {"P", "H", "H1", "H2", "H3", "H4", "H5", "H6", "Caption", "TOCI", "Note", "BibEntry",
             "Formula", "Form", "Title", "FENote", "Code", "Quote"}
INLINE_TAGS = {"Span", "Link", "Reference", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
               "Sub", "Em", "Strong", "Lbl", "LBody"}
BULLET_CHARS = set("•▪▫■□●○◦❖➢✓✔∙·⁃-–—o➤►→♦◆*")


# ------------------------------------------------------------------ block model

class Run:
    __slots__ = ("text", "fmt", "kind", "extra")

    def __init__(self, text="", fmt=None, kind="t", extra=None):
        self.text, self.fmt, self.kind, self.extra = text, fmt, kind, extra


Fmt = collections.namedtuple("Fmt", "font size bold italic color underline vert link", defaults=(None,))


class Para:
    def __init__(self, runs, style="Normal"):
        self.runs, self.style = runs, style
        self.align = None
        self.left = self.first = 0.0
        self.tabs = []
        self.before = 0.0
        self.line = None
        self.num = None
        self.page_break = False
        self.top = self.bottom = 0.0
        self.y_first = self.y_last = None   # baselines, for baseline-to-baseline spacing
        self.x0 = self.x1 = None
        self.fl = self.fw = None   # frame (page text area or table cell) left edge and width
        self.float = False   # image paragraph positioned absolutely on the page
        self.group = None    # (box, items): picture with shapes/text boxes drawn over it
        self.rule = None     # (color, thickness): a stand-alone horizontal line
        self.rtab = None     # right-aligned dot-leader tab position (table of contents)
        self.right = 0.0
        self.page0 = self.page1 = 0

    def text(self):
        return "".join(r.text for r in self.runs if r.kind == "t")


class Cell:
    def __init__(self, blocks, span=1, vmerge=None, header=False):
        self.blocks, self.span, self.vmerge, self.header = blocks, span, vmerge, header
        self.shade = None


class Table:
    def __init__(self, rows, widths, header_rows, indent, borders):
        self.rows, self.widths, self.header_rows, self.indent, self.borders = rows, widths, header_rows, indent, borders
        self.pad = 5.4
        self.border_color, self.border_w = "000000", 0.5
        self.x0 = self.x1 = None
        self.float = False
        self.before = 0.0
        self.page_break = False
        self.top = self.bottom = 0.0
        self.page0 = self.page1 = 0


class Section:
    """A run of PDF pages sharing page size, header/footer and page numbering."""

    def __init__(self, start, end, w, h):
        self.start, self.end, self.w, self.h = start, end, w, h
        self.margins = (72.0, 72.0, 72.0, 72.0)  # top, right, bottom, left
        self.header_dist = self.footer_dist = 36.0
        self.header, self.footer = [], []
        self.first_header = self.first_footer = None   # set -> different first page (titlePg)
        self.pg_start = None                          # page-number restart value


class Document:
    def __init__(self):
        self.blocks = []
        self.sections = []
        self.page_section = []   # page index -> section index
        self.bullets = {}  # bullet char -> numId
        self.normal = Fmt("Calibri", 11.0, False, False, None, False, None)

    def sec(self, page):
        return self.sections[self.page_section[min(max(page, 0), len(self.page_section) - 1)]]

    def frame(self, page):
        s = self.sec(page)
        return s.margins[3], s.w - s.margins[1]


# ------------------------------------------------------------------ images (§8.9)

def _png(w, h, color_type, bit_depth, raw_rows, row_bytes, palette=None, trns=None):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    lines = bytearray()
    for r in range(h):
        lines.append(0)
        lines += raw_rows[r * row_bytes:(r + 1) * row_bytes]
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, bit_depth, color_type, 0, 0, 0))
    if palette:
        out += chunk(b"PLTE", palette)
    if trns:
        out += chunk(b"tRNS", trns)
    return out + chunk(b"IDAT", zlib.compress(bytes(lines), 6)) + chunk(b"IEND", b"")


def _cmyk_to_rgb(buf):
    out = bytearray(len(buf) // 4 * 3)
    j = 0
    for i in range(0, len(buf) - 3, 4):
        c, m, y, k = buf[i], buf[i + 1], buf[i + 2], buf[i + 3]
        out[j] = 255 - min(255, c + k)
        out[j + 1] = 255 - min(255, m + k)
        out[j + 2] = 255 - min(255, y + k)
        j += 3
    return bytes(out)


_INLINE_ABBR = {"W": "Width", "H": "Height", "BPC": "BitsPerComponent", "CS": "ColorSpace", "F": "Filter",
                "DP": "DecodeParms", "D": "Decode", "IM": "ImageMask", "I": "Interpolate"}
_CS_ABBR = {"G": "DeviceGray", "RGB": "DeviceRGB", "CMYK": "DeviceCMYK", "I": "Indexed"}


def image_data(doc, stream, inline=False):
    """Image XObject -> (ext, bytes) in a format Word can embed, or None.

    ponytail: JPX/JBIG2/CCITT images are skipped, SMask alpha only for 8-bit non-indexed
    images, Lab/DeviceN treated as gray/RGB by component count.
    """
    d = {(_INLINE_ABBR.get(k, k) if inline else k): v for k, v in stream.dict.items()}
    r = lambda k, dflt=None: doc.resolve(d.get(k, dflt))
    w, h = int(r("Width", 0) or 0), int(r("Height", 0) or 0)
    if w <= 0 or h <= 0:
        return None
    filters = r("Filter")
    if isinstance(filters, list):
        filters = [doc.resolve(f) for f in filters]
    parms = r("DecodeParms")
    data, img_filter = decode_filters(stream.raw, filters, parms)
    if img_filter in ("DCTDecode", "DCT"):
        return "jpeg", data
    if img_filter:
        return None
    bpc = int(r("BitsPerComponent", 8) or 8)
    cs = r("ColorSpace", "DeviceGray")
    if inline and isinstance(cs, str):
        cs = _CS_ABBR.get(cs, cs)
        if cs not in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Indexed"):
            cs = doc.r(doc.r({}, "ColorSpace", {}), cs, "DeviceRGB")
    decode = r("Decode")
    palette = None
    ncomp, invert = 1, False
    kind = cs[0] if isinstance(cs, list) and cs else cs
    kind = doc.resolve(kind)
    if kind == "Indexed" and isinstance(cs, list) and len(cs) >= 4:
        base = doc.resolve(cs[1])
        base_kind = doc.resolve(base[0]) if isinstance(base, list) else base
        bn = 3
        if base_kind in ("DeviceGray", "CalGray", "G"):
            bn = 1
        elif base_kind in ("DeviceCMYK", "CMYK"):
            bn = 4
        elif base_kind == "ICCBased":
            bn = doc.r(doc.resolve(base[1]), "N", 3)
        look = doc.resolve(cs[3])
        look = doc.stream_data(look) if isinstance(look, Stream) else (look or b"")
        hival = int(doc.resolve(cs[2]) or 0)
        look = look[:(hival + 1) * bn]
        if bn == 4:
            look = _cmyk_to_rgb(look)
        elif bn == 1:
            look = bytes(b for g in look for b in (g, g, g))
        palette = look or b"\0\0\0"
    elif kind in ("DeviceRGB", "CalRGB", "Lab", "RGB"):
        ncomp = 3
    elif kind in ("DeviceCMYK", "CMYK"):
        ncomp = 4
    elif kind == "ICCBased":
        ncomp = doc.r(doc.resolve(cs[1]), "N", 3)
    elif kind in ("Separation",):
        ncomp, invert = 1, True
    elif kind == "DeviceN" and isinstance(cs, list):
        ncomp = len(doc.resolve(cs[1]) or [1])
        if ncomp not in (1, 3, 4):
            return None
    if isinstance(decode, list) and len(decode) >= 2 and decode[0] == 1 and decode[1] == 0:
        invert = not invert
    if palette is not None:
        row_bytes = (w * bpc + 7) // 8
        if bpc not in (1, 2, 4, 8):
            return None
        return "png", _png(w, h, 3, bpc, data, row_bytes, palette=palette)
    row_bytes = (w * ncomp * bpc + 7) // 8
    if len(data) < row_bytes * h:
        data = data + b"\0" * (row_bytes * h - len(data))
    data = data[:row_bytes * h]
    if invert:
        data = bytes(255 - b for b in data)
    if ncomp == 4:
        if bpc != 8:
            return None
        data, ncomp = _cmyk_to_rgb(data), 3
        row_bytes = w * 3
    if bpc not in (1, 2, 4, 8, 16) or (ncomp == 3 and bpc < 8):
        return None
    color_type = 0 if ncomp == 1 else 2
    smask = doc.resolve(d.get("SMask"))
    if isinstance(smask, Stream) and bpc == 8 and not inline:
        sw, sh = doc.r(smask, "Width", 0), doc.r(smask, "Height", 0)
        sdata, sf = decode_filters(smask.raw, doc.r(smask, "Filter"), doc.r(smask, "DecodeParms"))
        if not sf and sw == w and sh == h and doc.r(smask, "BitsPerComponent", 8) == 8 and len(sdata) >= w * h:
            merged = bytearray()
            for y in range(h):
                row = data[y * row_bytes:(y + 1) * row_bytes]
                arow = sdata[y * w:(y + 1) * w]
                for x in range(w):
                    merged += row[x * ncomp:(x + 1) * ncomp]
                    merged.append(arow[x])
            return "png", _png(w, h, 4 if ncomp == 1 else 6, 8, bytes(merged), w * (ncomp + 1))
    return "png", _png(w, h, color_type, bpc, data, row_bytes)


# ------------------------------------------------------------------ text assembly

def _fmt(span, underline=False, vert=None):
    f = span.font
    return Fmt(f.family, round(span.size * 2) / 2, f.bold, f.italic,
               span.color if span.color and span.color != "000000" else None, underline, vert)


def _lines(spans):
    """Content-ordered spans -> visual lines (list of span lists)."""
    lines = []
    for s in spans:
        if lines:
            last = lines[-1][-1]
            tol = max(2.0, 0.45 * min(s.size, last.size))
            if s.page == last.page and abs(s.y - last.y) <= tol and s.x0 >= last.x0 - 2:
                lines[-1].append(s)
                continue
        lines.append([s])
    return lines


class Builder:
    def __init__(self, doc_pdf, out: Document, page_contents):
        self.pdf = doc_pdf
        self.out = out
        self.pc = page_contents
        self._ul = {}
        self.regions = {}   # id(image placement) -> overlay region drawn on top of it

    # -- underline detection: thin painted rule just below a span's baseline
    def _underlines(self, page):
        idx = self._ul.get(page)
        if idx is None:
            rules = []
            for x0, y0, x1, y1, _, _ in self.pc[page].rects:
                if y1 - y0 <= 1.6 and x1 - x0 > 2:
                    rules.append((y0, x0, x1))
            rules.sort()
            idx = self._ul[page] = (rules, [r[0] for r in rules])
        return idx

    def _link(self, s):
        """URI of the link annotation covering this span, if any."""
        if not s.text.strip():
            return None
        cx, cy = (s.ix0 + s.ix1) / 2, s.y - s.size * 0.3
        for x0, y0, x1, y1, uri in self.pc[s.page].links:
            if x0 - 1 <= cx <= x1 + 1 and y0 - 1 <= cy <= y1 + 1:
                return uri
        return None

    def _is_underlined(self, s):
        rules, ys = self._underlines(s.page)
        if not s.text.strip():
            return False
        lo = bisect.bisect_left(ys, s.y + 0.03 * s.size)
        hi = bisect.bisect_right(ys, s.y + 0.22 * s.size)
        ink = s.ix1 - s.ix0
        covered = sum(max(0.0, min(x1, s.ix1) - max(x0, s.ix0)) for _, x0, x1 in rules[lo:hi])
        return ink > 0 and covered >= 0.6 * ink

    def runs_from_spans(self, spans):
        runs = []
        lines = _lines(spans)

        def add(text, fmt):
            if runs and runs[-1].kind == "t" and runs[-1].fmt == fmt:
                runs[-1].text += text
            else:
                runs.append(Run(text, fmt))

        for li, line in enumerate(lines):
            base_size = max(s.size for s in line)
            base_y = max(line, key=lambda s: s.size).y
            if li and runs:
                prev = runs[-1].text if runs[-1].kind == "t" else " "
                if prev and not prev[-1].isspace() and not prev.endswith(("-", "‐", "/")):
                    add(" ", runs[-1].fmt if runs[-1].kind == "t" else None)
            prev_s = None
            for s in line:
                vert = None
                if s.size < base_size * 0.85:
                    if s.y < base_y - 0.15 * base_size:
                        vert = "superscript"
                    elif s.y > base_y + 0.1 * base_size:
                        vert = "subscript"
                fmt = _fmt(s, self._is_underlined(s), vert)._replace(link=self._link(s))
                if prev_s is not None:
                    gap = s.x0 - prev_s.x1
                    sw = max(prev_s.space_w, 1.0)
                    if not prev_s.text[-1:].isspace() and not s.text[:1].isspace():
                        if gap > max(4 * sw, 12):
                            runs.append(Run(kind="tab", extra=s.ix0))
                        elif gap > max(0.3 * sw, 0.8):
                            add(" ", fmt)
                    elif gap > max(3 * sw, 10) and s.text.strip():
                        runs.append(Run(kind="tab", extra=s.ix0))
                add(s.text, fmt)
                prev_s = s
        return runs

    def para_from_spans(self, spans, style="Normal", frame=None, label=None):
        """label: (label_spans) for list items -- prepended as literal text + tab."""
        spans = [s for s in spans if s.text]
        all_spans = (label or []) + spans
        if not all_spans:
            return None
        runs, leader = _dot_leader(_lstrip_runs(self.runs_from_spans(spans)))
        if label:
            lruns = self.runs_from_spans(label)
            while lruns and lruns[-1].kind == "t" and not lruns[-1].text.strip():
                lruns.pop()
            if lruns and lruns[-1].kind == "t":
                lruns[-1].text = lruns[-1].text.rstrip()
            runs = lruns + [Run(kind="tab")] + runs
        p = Para(runs, style)
        self._geometry(p, all_spans, frame, body_x=(spans[0].x0 if label and spans else None))
        if leader:  # table-of-contents line: right tab with dot leader at the right margin
            p.rtab = p.fw
            if p.align == "both":
                p.align = None
        return p

    def _geometry(self, p, spans, frame, body_x=None):
        fl, fr = frame or self.out.frame(spans[0].page)
        lines = _lines(spans)
        p.top = min(s.top for s in lines[0])
        p.bottom = max(s.bottom for s in lines[-1])
        p.page0, p.page1 = spans[0].page, spans[-1].page
        p.y_first, p.y_last = max(s.y for s in lines[0]), max(s.y for s in lines[-1])
        lefts_ink = [next((s.ix0 for s in ln if s.text.strip()), ln[0].x0) for ln in lines]
        firsts = lefts_ink
        rights = [max(s.ix1 for s in ln if s.text.strip()) if any(s.text.strip() for s in ln) else ln[-1].x1
                  for ln in lines]
        p.x0, p.x1 = min(lefts_ink), max(rights)
        p.fl, p.fw = fl, fr - fl
        first_x = firsts[0]
        if len(lines) > 1:
            left = min(firsts[1:])
        else:
            left = body_x if body_x is not None else first_x
        p.left = max(0.0, left - fl)
        p.first = first_x - left
        if body_x is not None:
            p.tabs = [max(0.0, body_x - fl)]
        # a tab stop wherever the PDF has text after a wide gap, so columns line up
        p.tabs = _merge_tabs(p.tabs + [r.extra - fl for r in p.runs
                                       if r.kind == "tab" and isinstance(r.extra, (int, float))])
        width = fr - fl
        mids = [(a + b) / 2 for a, b in zip(lefts_ink, rights)]
        center = (fl + fr) / 2
        if all(abs(m - center) < max(6, width * 0.02) for m in mids) and min(lefts_ink) - fl > 15:
            p.align, p.left, p.first, p.tabs = "center", 0.0, 0.0, []
        elif len(lines) == 1 and abs(rights[0] - fr) < 12 and lefts_ink[0] - fl > width * 0.3:
            p.align, p.left, p.first = "right", 0.0, 0.0
        elif len(lines) > 2 and all(abs(r - fr) < 4 for r in rights[:-1]):
            p.align = "both"
        elif len(lines) == 2 and abs(rights[0] - fr) < 3 and rights[1] < fr - 20:
            p.align = "both"
        if len(lines) > 1:
            ys = [ln[0].y for ln in lines if ln[0].page == lines[0][0].page]
            gaps = sorted(b - a for a, b in zip(ys, ys[1:]) if b > a)
            if gaps:
                p.line = gaps[len(gaps) // 2]


# ------------------------------------------------------------------ tagged path

class TaggedConverter(Builder):
    def __init__(self, pdf, out, page_contents, pages):
        super().__init__(pdf, out, page_contents)
        self.page_idx = {p.num: i for i, p in enumerate(pages)}
        st = pdf.r(pdf.catalog, "StructTreeRoot")
        self.root = st
        self.rolemap = pdf.r(st, "RoleMap", {}) or {}
        self.hoisted = []
        claimed = set()
        for pc in page_contents:
            claimed |= self._claim_overlays(pc)
        self.vfigs = []
        cell_mcids = self._cell_mcids()
        for i, pc in enumerate(page_contents):
            claimed |= self._claim_vector_figures(i, pc, cell_mcids, claimed)
        self.mc = collections.defaultdict(list)
        for i, pc in enumerate(page_contents):
            for s in pc.spans:
                if s.mcid is not None and s.art is None and id(s) not in claimed:
                    self.mc[(i, s.mcid)].append(s)
            for im in pc.images:
                if im.mcid is not None and im.art is None:
                    self.mc[(i, im.mcid)].append(im)

    def role(self, el):
        s = el.get("S")
        seen = 0
        while s not in STANDARD and s in self.rolemap and seen < 10:
            s = self.pdf.resolve(self.rolemap[s])
            seen += 1
        if s == "Title":
            return "H1"
        return s if s in STANDARD else "Span"  # unknown custom tag: treat as inline

    def attrs(self, el):
        a = self.pdf.resolve(el.get("A"))
        out = {}
        for d in (a if isinstance(a, list) else [a]):
            d = self.pdf.resolve(d)
            if isinstance(d, dict):
                for k, v in d.items():
                    out[k] = self.pdf.resolve(v)
        return out

    def kids(self, el):
        k = self.pdf.resolve(el.get("K"))
        return k if isinstance(k, list) else ([] if k is None else [k])

    def pg(self, el, inherited):
        p = el.get("Pg")
        return self.page_idx.get(p.num, inherited) if isinstance(p, Ref) else inherited

    def content(self, el, page):
        """All spans/images under el, in logical order. Honors /ActualText."""
        out = []
        page = self.pg(el, page)
        for k in self.kids(el):
            kr = self.pdf.resolve(k)
            if isinstance(kr, int):
                out += self.mc.get((page, kr), [])
            elif isinstance(kr, dict):
                t = kr.get("Type")
                if t == "MCR":
                    pp = self.pg(kr, page)
                    out += self.mc.get((pp, kr.get("MCID")), [])
                elif t == "OBJR":
                    continue
                elif "S" in kr:
                    sub = self.content(kr, page)
                    at = kr.get("ActualText")
                    if isinstance(at, bytes) and sub:
                        txt = _pdf_text(at)
                        texts = [x for x in sub if hasattr(x, "text")]
                        if texts:
                            first = texts[0]
                            clone = first.__class__(**{k2: getattr(first, k2) for k2 in first.__slots__ if k2 != "underline"})
                            clone.text = txt
                            clone.x1 = texts[-1].x1 if texts[-1].page == first.page and texts[-1].y == first.y else first.x1
                            sub = [clone] + [x for x in sub if not hasattr(x, "text")]
                    out += sub
        return out

    def convert(self):
        blocks = []
        root_k = self.pdf.r(self.root, "K")
        roots = root_k if isinstance(root_k, list) else [root_k]
        for k in roots:
            el = self.pdf.resolve(k)
            if isinstance(el, dict):
                self.block(el, blocks, 0, None, 0)
        vf = [self.group(None, None, v, None) for v in self.vfigs]
        return _reading_order(blocks + vf + self._rules(blocks), side_tables=True)

    # -- block-level walk
    def block(self, el, out, page, frame, depth):
        tag = self.role(el)
        page = self.pg(el, page)
        if tag in PARA_TAGS:
            style = "Heading%s" % (tag[1] if tag[1:] else "1") if tag[0] == "H" and tag[1:].isdigit() or tag == "H" else "Normal"
            self.paragraph(el, out, page, frame, style)
        elif tag == "Table":
            t = self.table(el, page)
            if t:
                out.append(t)
            out += self.hoisted
            self.hoisted = []
        elif tag == "L":
            self.list(el, out, page, frame, depth)
        elif tag == "Figure":
            self.figure(el, out, page, frame)
        elif tag in INLINE_TAGS:
            # stray inline content at block level -> its own paragraph
            self.paragraph(el, out, page, frame, "Normal")
        else:  # grouping element: Document, Sect, Div, Part, Art, TOC, BlockQuote, ...
            for k in self.kids(el):
                kr = self.pdf.resolve(k)
                if isinstance(kr, dict) and "S" in kr:
                    self.block(kr, out, page, frame, depth)
                elif isinstance(kr, (int, dict)):
                    items = self.content({"K": [k], "Pg": el.get("Pg")}, page)
                    self.emit_items(items, out, frame, "Normal")

    def paragraph(self, el, out, page, frame, style):
        """Paragraph element; nested block elements (tables, lists, figures) split it."""
        buf = []
        for k in self.kids(el):
            kr = self.pdf.resolve(k)
            if isinstance(kr, dict) and "S" in kr and self.role(kr) in {"Table", "L", "Figure"} | PARA_TAGS:
                self.emit_items(buf, out, frame, style)
                buf = []
                self.block(kr, out, self.pg(el, page), frame, 0)
            else:
                buf += self.content({"K": [k], "Pg": el.get("Pg")}, self.pg(el, page))
        self.emit_items(buf, out, frame, style)

    def emit_items(self, items, out, frame, style, label=None):
        spans = [i for i in items if hasattr(i, "text")]
        imgs = [i for i in items if not hasattr(i, "text")]
        p = self.para_from_spans(spans, style, frame, label) if spans or label else None
        if p and (p.text().strip() or style == "Normal"):
            out.append(p)
        if imgs:
            self.images(imgs, out, frame)
        return p

    def _rules(self, blocks):
        """Stand-alone horizontal lines (e.g. under a letterhead) -> bordered empty paragraphs.
        Lines that are table borders, text underlines or picture callouts are skipped."""
        claimed = {id(p) for box, paths, texts in self.regions.values() for p in paths}
        claimed |= {id(p) for v in self.vfigs for p in v[1]}
        tables = [b for b in blocks if isinstance(b, Table)]
        out = []
        for pi, pc in enumerate(self.pc):
            fl, fr = self.out.frame(pi)
            seen = []
            for p in pc.paths:
                w, h = p.x1 - p.x0, p.y1 - p.y0
                if h > 3 or w < 0.35 * (fr - fl) or id(p) in claimed or str(p.art) in ("Header", "Footer"):
                    continue
                y = (p.y0 + p.y1) / 2
                if any(t.page0 <= pi <= t.page1 and (t.page0 < pi or t.top - 14 <= y)
                       and (t.page1 > pi or y <= t.bottom + 14) for t in tables):
                    continue
                if any(im.x0 - 2 <= p.x0 and p.x1 <= im.x1 + 2 and im.y0 - 2 <= y <= im.y1 + 2 for im in pc.images):
                    continue  # drawn over a picture
                if any(t.page0 <= pi <= t.page1 and (t.page0 < pi or t.top - 40 <= y)
                       and (t.page1 > pi or y <= t.bottom + 60)
                       and _on_edges(p.x0, t) and _on_edges(p.x1, t) for t in tables):
                    continue  # ends on a table's column edges: a border row below its last text
                if any(s.text.strip() and s.y - 1 <= y <= s.y + 0.45 * s.size
                       and min(s.ix1, p.x1) - max(s.ix0, p.x0) > 0.3 * min(w, s.ix1 - s.ix0) for s in pc.spans):
                    continue  # underline
                if any(abs(y - sy) < 2 and min(p.x1, sx1) - max(p.x0, sx0) > 0 for sy, sx0, sx1 in seen):
                    continue
                seen.append((y, p.x0, p.x1))
                r = Para([])
                r.rule = (p.fill or p.stroke or "000000", max(h, p.lw if p.stroke else h, 0.5))
                r.top, r.bottom, r.x0, r.x1 = p.y0, p.y1, p.x0, p.x1
                r.page0 = r.page1 = pi
                r.fl, r.fw = fl, fr - fl
                r.left = max(0.0, p.x0 - fl)
                r.right = max(0.0, fr - p.x1)
                out.append(r)
        return out

    def _cell_mcids(self):
        """(page, MCID) of everything tagged inside a table cell."""
        out = set()
        stack = [(self.pdf.r(self.root, "K"), None, False)]
        while stack:
            k, pg, in_cell = stack.pop()
            k = self.pdf.resolve(k)
            if isinstance(k, list):
                stack += [(x, pg, in_cell) for x in k]
            elif isinstance(k, dict) and "S" in k:
                pg = self.pg(k, pg)
                stack.append((k.get("K"), pg, in_cell or self.role(k) in ("TD", "TH")))
            elif isinstance(k, dict) and k.get("Type") == "MCR":
                if in_cell:
                    out.add((self.pg(k, pg), k.get("MCID")))
            elif isinstance(k, int) and in_cell:
                out.add((pg, k))
        return out

    def _claim_vector_figures(self, page, pc, cell_mcids, claimed):
        """Charts/forms drawn with vector shapes (e.g. an embedded spreadsheet): a cluster of
        filled shapes holding text that is not tagged as table cells. Re-drawn as shapes +
        text boxes instead of being flattened into loose paragraphs."""
        taken = {id(p) for r in self.regions.values() for p in r[1]}
        cands = [p for p in pc.paths if str(p.art) not in ("Header", "Footer") and id(p) not in taken
                 and p.x1 - p.x0 < pc.page.width * 0.9
                 and ((p.x1 - p.x0) * (p.y1 - p.y0) >= 30 or max(p.x1 - p.x0, p.y1 - p.y0) > 20)]
        clusters = []
        for p in cands:
            box = [p.x0, p.y0, p.x1, p.y1]
            members = [p]
            for c in [c for c in clusters if c[0][0] - 6 <= box[2] and box[0] <= c[0][2] + 6
                      and c[0][1] - 6 <= box[3] and box[1] <= c[0][3] + 6]:
                clusters.remove(c)
                members += c[1]
                box = [min(box[0], c[0][0]), min(box[1], c[0][1]), max(box[2], c[0][2]), max(box[3], c[0][3])]
            clusters.append((box, members))
        cell_spans = [s for s in pc.spans if (page, s.mcid) in cell_mcids]
        new = set()
        for box, members in clusters:
            nfill = sum(1 for p in members if p.fill and p.fill != "FFFFFF" and (p.x1 - p.x0) * (p.y1 - p.y0) >= 30)
            if nfill < 3 or (box[2] - box[0]) * (box[3] - box[1]) < 4000:
                continue
            if any(box[0] - 10 <= (s.ix0 + s.ix1) / 2 <= box[2] + 10 and box[1] - 10 <= s.y <= box[3] + 10
                   for s in cell_spans):
                continue  # shading/borders of a tagged table
            texts = [s for s in pc.spans if s.art is None and id(s) not in claimed and s.text.strip()
                     and box[0] - 2 <= (s.ix0 + s.ix1) / 2 <= box[2] + 2 and box[1] - 2 <= s.y - s.size * 0.3 <= box[3] + 2]
            if texts and sum((page, s.mcid) in cell_mcids for s in texts) > 0.3 * len(texts):
                continue  # shaded table cells: the Table element handles them
            paths = [p for p in pc.paths if p.x0 >= box[0] - 3 and p.x1 <= box[2] + 3
                     and p.y0 >= box[1] - 3 and p.y1 <= box[3] + 3]
            for s in texts:
                new.add(id(s))
                box = [min(box[0], s.ix0), min(box[1], s.top), max(box[2], s.ix1), max(box[3], s.bottom)]
            self.vfigs.append((tuple(box), paths, texts, page))
        return new

    def _claim_overlays(self, pc):
        """Vector shapes and text drawn over a picture (callouts, arrows, highlight boxes)
        belong to the picture, not the text flow. Returns ids of claimed spans."""
        claimed = set()
        for im in pc.images:
            if im.art is not None or (im.x1 - im.x0) * (im.y1 - im.y0) < 900:
                continue
            x0, y0, x1, y1 = im.x0, im.y0, im.x1, im.y1
            if im.clip:
                x0, y0, x1, y1 = max(x0, im.clip[0]), max(y0, im.clip[1]), min(x1, im.clip[2]), min(y1, im.clip[3])
            if x1 - x0 < 30 or y1 - y0 < 30:
                continue
            ex = (x0 - 12, y0 - 12, x1 + 12, y1 + 12)
            paths = []
            for p in pc.paths:
                if p.art in ("Header", "Footer") or p.x1 - p.x0 > x1 - x0 + 40:
                    continue
                def inside(a0, a1, b0, b1):  # a good part of [a0, a1] lies in [b0, b1]
                    if a1 - a0 < 1:
                        return b0 <= a0 <= b1
                    return min(a1, b1) - max(a0, b0) >= 0.3 * (a1 - a0)
                if p.x1 - p.x0 < 3 or p.y1 - p.y0 < 3:  # thin rules: only if drawn inside the picture
                    if x0 - 2 <= p.x0 and p.x1 <= x1 + 2 and y0 - 2 <= p.y0 and p.y1 <= y1 + 2:
                        paths.append(p)
                elif inside(p.x0, p.x1, ex[0], ex[2]) and inside(p.y0, p.y1, ex[1], ex[3]):
                    paths.append(p)
            box = [x0, y0, x1, y1]
            for p in paths:
                box = [min(box[0], p.x0), min(box[1], p.y0), max(box[2], p.x1), max(box[3], p.y1)]
            texts = [sp for sp in pc.spans if sp.art is None and sp.text.strip() and id(sp) not in claimed
                     and box[0] <= (sp.ix0 + sp.ix1) / 2 <= box[2] and box[1] <= sp.y - sp.size * 0.3 <= box[3]]
            if not paths and not texts:
                continue
            for sp in texts:
                claimed.add(id(sp))
                box = [min(box[0], sp.ix0), min(box[1], sp.top), max(box[2], sp.ix1), max(box[3], sp.bottom)]
            self.regions[id(im)] = (tuple(box), paths, texts)
        return claimed

    def group(self, im, res, region, frame):
        """Picture + overlays -> one fixed-height paragraph with anchored objects."""
        box, paths, texts = region[:3]
        items = []
        if im is None:  # vector-only figure
            return self._group_para(box, items, paths, texts, region[3])
        vx0, vy0 = max(im.x0, (im.clip or (-1e9,) * 4)[0]), max(im.y0, (im.clip or (-1e9,) * 4)[1])
        vx1, vy1 = min(im.x1, (im.clip or (1e9,) * 4)[2]), min(im.y1, (im.clip or (1e9,) * 4)[3])
        fw, fh = im.x1 - im.x0, im.y1 - im.y0
        crop = ((vx0 - im.x0) / fw, (vy0 - im.y0) / fh, (im.x1 - vx1) / fw, (im.y1 - vy1) / fh)
        items.append(("img", vx0, vy0, vx1 - vx0, vy1 - vy0, 0,
                      (res[0], res[1], crop if max(crop) > 0.005 else None)))
        return self._group_para(box, items, paths, texts, im.page)

    def _group_para(self, box, items, paths, texts, page):
        for p in sorted(paths, key=lambda p: p.seq):
            items.append(("path", p.x0, p.y0, max(p.x1 - p.x0, 0.5), max(p.y1 - p.y0, 0.5), p.seq, p))
        chunks = []
        for ln in _lines(sorted(texts, key=lambda t: (round(t.y), t.x0))):
            cur = [ln[0]]
            for t in ln[1:]:  # separate cells/columns get their own text box
                if t.ix0 - cur[-1].ix1 > max(3 * cur[-1].space_w, 8):
                    chunks.append(cur)
                    cur = []
                cur.append(t)
            chunks.append(cur)
        for ln in chunks:
            if not any(t.text.strip() for t in ln):
                continue
            size = max(t.size for t in ln)
            lx0, lx1 = min(t.ix0 for t in ln), max(t.ix1 for t in ln)
            runs = _lstrip_runs(self.runs_from_spans(ln))
            for r in runs:  # fixed-position text: never larger than the original (half-point grid)
                if r.fmt:
                    r.fmt = r.fmt._replace(size=int(min(t.size for t in ln if t.text.strip()) * 2) / 2
                                           if r.fmt.size and not r.fmt.vert else r.fmt.size)
            items.append(("text", lx0, min(t.y for t in ln) - size * 0.95, lx1 - lx0 + size, size * 1.35,
                          100000 + max(t.seq for t in ln), runs))
        p = Para([Run(kind="group")])
        p.group = (box, items)
        p.top, p.bottom = box[1], box[3]
        p.x0, p.x1 = box[0], box[2]
        p.page0 = p.page1 = page
        return p

    def images(self, imgs, out, frame):
        fl, fr = frame or self.out.frame(imgs[0].page)
        if any(id(im) in self.regions for im in imgs):
            for im in imgs:
                res = image_data(self.pdf, im.stream, im.inline)
                if res and id(im) in self.regions:
                    out.append(self.group(im, res, self.regions[id(im)], frame))
                elif res:
                    self.images([im], out, frame)
            return
        runs = []
        for im in imgs:
            # visible part after the clipping path (Word exports cropped pictures this way)
            vx0, vy0, vx1, vy1 = im.x0, im.y0, im.x1, im.y1
            if im.clip:
                vx0, vy0 = max(vx0, im.clip[0]), max(vy0, im.clip[1])
                vx1, vy1 = min(vx1, im.clip[2]), min(vy1, im.clip[3])
            if vx1 - vx0 < 1 or vy1 - vy0 < 1:
                continue
            res = image_data(self.pdf, im.stream, im.inline)
            if not res:
                continue
            fw, fh = im.x1 - im.x0, im.y1 - im.y0
            crop = ((vx0 - im.x0) / fw, (vy0 - im.y0) / fh, (im.x1 - vx1) / fw, (im.y1 - vy1) / fh)
            w, h = vx1 - vx0, vy1 - vy0
            if w > fr - fl:
                h, w = h * (fr - fl) / w, fr - fl
            runs.append(Run(kind="img", extra=(res[0], res[1], w, h, (vx0, vy0),
                                                crop if max(crop) > 0.005 else None)))
        if not runs:
            return
        p = Para(runs)
        first = imgs[0]
        p.top, p.bottom = min(i.y0 for i in imgs), max(i.y1 for i in imgs)
        p.page0 = p.page1 = first.page
        x0, x1 = min(i.x0 for i in imgs), max(i.x1 for i in imgs)
        p.x0, p.x1 = x0, x1
        if abs((x0 + x1) / 2 - (fl + fr) / 2) < 8 and x0 - fl > 10:
            p.align = "center"
        elif abs(x1 - fr) < 8 and x0 - fl > 20:
            p.align = "right"
        else:
            p.left = max(0.0, x0 - fl)
        out.append(p)

    def figure(self, el, out, page, frame):
        items = self.content(el, page)
        imgs = [i for i in items if not hasattr(i, "text")]
        spans = [i for i in items if hasattr(i, "text")]
        if imgs:
            self.images(imgs, out, frame)
        if spans:  # text drawn inside a figure / text box
            self.emit_items(spans, out, frame, "Normal")

    def list(self, el, out, page, frame, depth):
        page = self.pg(el, page)
        numbering = self.attrs(el).get("ListNumbering")
        for k in self.kids(el):
            li = self.pdf.resolve(k)
            if not isinstance(li, dict) or "S" not in li:
                continue
            tag = self.role(li)
            if tag == "L":
                self.list(li, out, page, frame, depth + 1)
                continue
            if tag != "LI":
                self.block(li, out, page, frame, depth)
                continue
            lpage = self.pg(li, page)
            label, body = [], []
            for kk in self.kids(li):
                c = self.pdf.resolve(kk)
                if isinstance(c, dict) and "S" in c and self.role(c) == "Lbl":
                    label += [s for s in self.content(c, lpage) if hasattr(s, "text")]
                else:
                    body.append(kk)
            label_text = "".join(s.text for s in label).strip()
            is_bullet = bool(label_text) and (len(label_text) == 1 and (
                label_text in BULLET_CHARS or unicodedata.category(label_text)[0] in "S")) or \
                numbering in ("Disc", "Circle", "Square") and not label_text[:1].isalnum()
            blocks = []
            for kk in body:
                c = self.pdf.resolve(kk)
                if isinstance(c, dict) and "S" in c and self.role(c) == "LBody":
                    self.list_body(c, blocks, lpage, frame, depth)
                elif isinstance(c, dict) and "S" in c:
                    self.block(c, blocks, lpage, frame, depth + 1)
                else:
                    items = self.content({"K": [kk], "Pg": li.get("Pg")}, lpage)
                    self.emit_items(items, blocks, frame, "Normal")
            first = next((b for b in blocks if isinstance(b, Para) and b.runs and b.runs[0].kind != "img"), None)
            if first is None:
                if label:
                    p = self.para_from_spans([], "Normal", frame, label)
                    if p:
                        out.append(p)
                out += blocks
                continue
            if is_bullet:
                ch = label_text if label_text else "•"
                num_id = self.out.bullets.setdefault(ch, len(self.out.bullets) + 1)
                first.num = (num_id, min(depth, 8))
                lx = label[0].x0 if label else None
                if lx is not None:
                    fl = (frame or self.out.frame(label[0].page))[0]
                    body_x = first.left + fl + (first.first if first.first > 0 else 0)
                    # hanging indent: wrapped lines at body_x, bullet at lx
                    cont_left = first.left + fl
                    first.first = lx - cont_left
                    first.tabs = _merge_tabs(([max(0.0, body_x - fl)] if body_x > lx else [])
                                             + [t for t in first.tabs if t > body_x - fl + 2])
            else:
                # ponytail: ordered-list labels are kept as literal text ("3.5", "(iii)") rather than
                # Word auto-numbering -- exact text fidelity, but Word won't renumber on edit.
                i = blocks.index(first)
                p = self._relabel(first, label, frame)
                blocks[i] = p
            out += blocks

    def _relabel(self, para, label, frame):
        if not label:
            return para
        lruns = self.runs_from_spans(label)
        while lruns and lruns[-1].kind == "t" and not lruns[-1].text.strip():
            lruns.pop()
        if lruns and lruns[-1].kind == "t":
            lruns[-1].text = lruns[-1].text.rstrip()
        para.runs = _lstrip_runs(para.runs)
        fl = (frame or self.out.frame(label[0].page))[0]
        body_x = para.left + fl + max(para.first, 0.0)
        lx = label[0].x0
        cont = para.left + fl
        para.runs = lruns + [Run(kind="tab")] + para.runs
        para.first = lx - cont
        para.tabs = _merge_tabs(([max(0.0, body_x - fl)] if body_x > lx + 1 else [])
                                + [t for t in para.tabs if t > body_x - fl + 2])
        if para.align == "center":
            para.align = None
        para.top = min(para.top, min(s.top for s in label))
        return para

    def list_body(self, lbody, out, page, frame, depth):
        page = self.pg(lbody, page)
        buf = []
        for k in self.kids(lbody):
            kr = self.pdf.resolve(k)
            if isinstance(kr, dict) and "S" in kr and self.role(kr) not in INLINE_TAGS:
                self.emit_items(buf, out, frame, "Normal")
                buf = []
                self.block(kr, out, page, frame, depth + 1)
            else:
                buf += self.content({"K": [k], "Pg": lbody.get("Pg")}, page)
        self.emit_items(buf, out, frame, "Normal")

    # -- tables
    def table(self, el, page):
        page = self.pg(el, page)
        rows = []   # list of (is_header, [(cell_el, page, colspan, rowspan, header)])

        def collect(node, header_ctx, pg):
            for k in self.kids(node):
                c = self.pdf.resolve(k)
                if not isinstance(c, dict) or "S" not in c:
                    continue
                t = self.role(c)
                cpg = self.pg(c, pg)
                if t == "TR":
                    cells = []
                    for kk in self.kids(c):
                        cell = self.pdf.resolve(kk)
                        if isinstance(cell, dict) and "S" in cell and self.role(cell) in ("TD", "TH"):
                            a = self.attrs(cell)
                            cells.append((cell, self.pg(cell, cpg), int(a.get("ColSpan", 1) or 1),
                                          int(a.get("RowSpan", 1) or 1), self.role(cell) == "TH"))
                    rows.append((header_ctx, cells))
                elif t in ("THead", "TBody", "TFoot"):
                    collect(c, t == "THead", cpg)
                elif t == "Table":
                    collect(c, header_ctx, cpg)
        collect(el, False, page)
        if not rows:
            items = self.content(el, page)
            tmp = []
            self.emit_items(items, tmp, None, "Normal")
            return tmp[0] if tmp else None

        items_rc = [[self.content(x[0], x[1]) for x in cells] for _, cells in rows]
        # header rows Word re-tagged on every page: drop them, tblHeader repeats the first ones
        sig = ["|".join("".join(i.text for i in its if hasattr(i, "text")).strip() for its in row)
               for row in items_rc]
        is_head = lambda row: row[0] or (row[1] and all(c[4] for c in row[1]))
        lead = 0
        while lead < len(rows) and is_head(rows[lead]):
            lead += 1
        head_sigs = {s for s in sig[:lead] if s.strip("|")}
        first_seen = {}
        for r in range(lead):
            first_seen.setdefault(sig[r], r)
        # copies of a header row (Word tags the repeat on every page) collapse to the first one
        keep = [r for r in range(len(rows))
                if (r < lead and first_seen[sig[r]] == r) or (r >= lead and sig[r] not in head_sigs)]
        lead = sum(1 for r in keep if r < lead)
        repeated = len(keep) < len(rows)
        rows = [(True, rows[r][1]) if i < lead and repeated else rows[r] for i, r in enumerate(keep)]
        items_rc = [items_rc[r] for r in keep]
        nrows = len(rows)

        def ink(items):
            xs = [(i.ix0, i.ix1) for i in items if not hasattr(i, "text") or i.text.strip()]
            return (min(x for x, _ in xs), max(x for _, x in xs)) if xs else None

        def place(geo):
            """Occupancy grid honoring RowSpan/ColSpan; geo[r] overrides (col, span) per cell."""
            placed, occupied = [], set()
            for r, (_, cells) in enumerate(rows):
                c = 0
                for j, x in enumerate(cells):
                    cs, rs = x[2], x[3]
                    if r in geo:
                        c, cs = geo[r][j]
                    while (r, c) in occupied:
                        c += 1
                    placed.append([r, c, cs, rs, x[0], x[1], items_rc[r][j]])
                    for dr in range(rs):
                        for dc in range(cs):
                            occupied.add((r + dr, c + dc))
                    c += cs
            return placed, occupied

        placed, occupied = place({})
        ncols = max((c for _, c in occupied), default=0) + 1
        full = {r for r in range(nrows) if all((r, c) in occupied for c in range(ncols))}

        def col_extents(placed, rows_ok):
            x0s, x1s = [None] * ncols, [None] * ncols
            for p in placed:
                e = ink(p[6])
                if e is None or p[0] not in rows_ok:
                    continue
                c0, c1 = p[1], min(p[1] + p[2], ncols) - 1
                x0s[c0] = e[0] if x0s[c0] is None else min(x0s[c0], e[0])
                x1s[c1] = e[1] if x1s[c1] is None else max(x1s[c1], e[1])
            return x0s, x1s

        col_x0, col_x1 = col_extents(placed, full or set(range(nrows)))
        if None in col_x0 or None in col_x1:  # columns no complete row covers: use every row
            ax0, ax1 = col_extents(placed, set(range(nrows)))
            col_x0 = [a if a is not None else b for a, b in zip(col_x0, ax0)]
            col_x1 = [a if a is not None else b for a, b in zip(col_x1, ax1)]
        all_items = [i for p in placed for i in p[6]]
        first_page = next((i.page for i in all_items), page)
        t_top = min((i.top if hasattr(i, "text") else i.y0) for i in all_items if i.page == first_page) \
            if all_items else 0
        bounds = self._table_bounds(first_page, t_top, col_x0, col_x1, ncols, all_items)
        widths = [max(bounds[i + 1] - bounds[i], 8.0) for i in range(ncols)]
        borders = self._has_borders(first_page, bounds, t_top, all_items)

        # Word usually omits /ColSpan and /RowSpan. In an under-filled row, put each
        # cell in the column where its text starts and let it span up to the next cell.
        geo = {}
        for r in range(nrows):
            if r in full:
                continue
            cells = rows[r][1]
            starts, prev = [], 0
            for j in range(len(cells)):
                e = ink(items_rc[r][j])
                st = prev
                if e is not None and j > 0:  # a row's first cell always starts the row
                    st = max([k for k in range(ncols) if bounds[k] <= e[0] + 2] or [0])
                st = max(st, prev)
                starts.append(st)
                prev = st + 1
            if not starts or starts[-1] >= ncols:
                continue
            geo[r] = [(st, (starts[j + 1] if j + 1 < len(starts) else ncols) - st) for j, st in enumerate(starts)]
        if geo:
            placed, occupied = place(geo)
            col_x0, _ = col_extents(placed, set(range(nrows)))

        # Word also files a split row's continuation text under the wrong cell: if a
        # cell's text sits inside another column whose cell is empty, swap contents.
        at_rc = {(p[0], p[1]): p for p in placed}
        for p in placed:
            e = ink(p[6])
            if e is None:
                continue
            mid = (e[0] + e[1]) / 2
            c, cs = p[1], p[2]
            if bounds[c] - 2 <= mid <= bounds[min(c + cs, ncols)] + 2:
                continue
            k = max([j for j in range(ncols) if bounds[j] <= mid] or [0])
            q = at_rc.get((p[0], k))
            if q is not None and ink(q[6]) is None and bounds[k] - 4 <= e[0] and e[1] <= bounds[min(k + q[2], ncols)] + 4:
                p[4:7], q[4:7] = q[4:7], p[4:7]

        # vertical merges: an empty cell under a filled one with no rule drawn between them
        if "insideH" in borders:
            row_top = {}
            for p in placed:
                for i in p[6]:
                    if hasattr(i, "text") and i.text.strip():
                        k = (p[0], i.page)
                        row_top[k] = min(row_top.get(k, 1e9), i.top)
            cover = {}
            for p in placed:
                for dr in range(p[3]):
                    cover[(p[0] + dr, p[1])] = p
            for p in list(placed):
                r, c, cs = p[0], p[1], p[2]
                if r == 0 or ink(p[6]) is not None or p[3] != 1:
                    continue
                q = cover.get((r - 1, c))
                if q is None or q[2] != cs or ink(q[6]) is None:
                    continue
                qt = [i for i in q[6] if hasattr(i, "text") and i.text.strip()]
                pg_ = qt[-1].page
                top = row_top.get((r, pg_))
                if top is None:
                    continue
                bottom = max(i.bottom for i in qt if i.page == pg_)
                mid = (bounds[c] + bounds[min(c + cs, ncols)]) / 2
                ruled = any(ry1 - ry0 <= 2.5 and rx0 <= mid <= rx1 and bottom - 1 <= ry0 <= top + 1
                            for rx0, ry0, rx1, ry1, _, _ in self.pc[pg_].rects)
                if not ruled:
                    q[3] += 1
                    cover[(r, c)] = q
                    placed.remove(p)

        # text running into empty neighbour cells of its row = an unmarked merged cell
        start_at = {(p[0], p[1]): p for p in placed}
        for p in sorted(placed, key=lambda p: (p[0], p[1])):
            e = ink(p[6])
            if e is None or p[3] != 1 or p not in placed:
                continue
            while p[1] + p[2] < ncols and e[1] > bounds[p[1] + p[2]] + 4:
                q = start_at.get((p[0], p[1] + p[2]))
                if q is None or q not in placed or q[3] != 1 or ink(q[6]) is not None:
                    break
                p[2] += q[2]
                placed.remove(q)
            while p[1] > 0 and e[0] < bounds[p[1]] - 4:
                q = next((o for o in placed if o[0] == p[0] and o[1] + o[2] == p[1]), None)
                if q is None or q[3] != 1 or ink(q[6]) is not None:
                    break
                p[1], p[2] = q[1], p[2] + q[2]
                placed.remove(q)
            start_at[(p[0], p[1])] = p

        # cell padding actually used by this table (text inset from the column edge)
        insets = [col_x0[i] - bounds[i] for i in range(ncols) if col_x0[i] is not None]
        pad = min(max(min(insets), 0.0), 5.4) if insets else 5.4
        out_rows = [[None] * ncols for _ in range(nrows)]
        built = {}
        for p in placed:
            r, c, cs, rs, cell_el, cpg, items = p
            frame = (bounds[c] + pad, bounds[min(c + cs, ncols)] - pad)
            blocks = []
            # cells usually wrap P elements; walk them so lists/nested tables survive
            has_struct = any(isinstance(self.pdf.resolve(k), dict) and "S" in self.pdf.resolve(k)
                             and self.role(self.pdf.resolve(k)) not in INLINE_TAGS for k in self.kids(cell_el))
            if has_struct:
                self.list_body(cell_el, blocks, cpg, frame, 0)
            else:
                self.emit_items(items, blocks, frame, "Normal")
            built[id(p)] = blocks

        # Blocks outside their cell's columns were filed under the wrong cell: move them to
        # the cell of the same row that holds them, or (content after the table, filed
        # under its last cell) lift them out of the table.
        fits = lambda b, q: bounds[q[1]] - 10 <= b.x0 and b.x1 <= bounds[min(q[1] + q[2], ncols)] + 10
        for p in placed:
            for b in list(built[id(p)]):
                if not isinstance(b, Para) or b.x0 is None or fits(b, p):
                    continue
                built[id(p)].remove(b)
                home = next((q for q in placed if q[0] == p[0] and q is not p and fits(b, q)), None)
                if home is not None and b.text().strip():
                    new_fl = bounds[home[1]] + pad
                    if b.fl is not None:  # keep absolute positions in the new cell's frame
                        delta = b.fl - new_fl
                        b.left += delta
                        b.tabs = [t + delta for t in b.tabs]
                    b.fl, b.fw = new_fl, bounds[min(home[1] + home[2], ncols)] - pad - new_fl
                    built[id(home)].append(b)
                    built[id(home)].sort(key=lambda x: (x.page0, x.top))
                elif b.text().strip() or b.group or b.float:
                    fl, fr = self.out.frame(b.page0)
                    if b.fl is not None:  # back in the page's text area: re-base the indents
                        b.left += b.fl - fl
                        b.tabs = [t + b.fl - fl for t in b.tabs]
                    b.fl, b.fw = fl, fr - fl
                    self.hoisted.append(b)

        for p in placed:
            r, c, cs, rs, cell_el, cpg, items = p
            blocks = built[id(p)]
            while len(blocks) > 1 and not _inked(blocks[-1]):  # the PDF's spacer lines add row height
                blocks.pop()
            while len(blocks) > 1 and not _inked(blocks[0]):
                blocks.pop(0)
            for b in blocks:
                if isinstance(b, Para):
                    b.before = 0.0
            out_rows[r][c] = Cell(blocks, cs, "restart" if rs > 1 else None, rows[r][0])
            out_rows[r][c].shade = self._shade(items, bounds[c], bounds[min(c + cs, ncols)])
            for dr in range(1, rs):
                if r + dr < nrows:
                    out_rows[r + dr][c] = Cell([], cs, "continue")
            for dc in range(1, cs):
                for dr in range(rs):
                    if r + dr < nrows:
                        out_rows[r + dr][c + dc] = "skip"
        final_rows = []
        for row in out_rows:
            cells = []
            for cell in row:
                if cell == "skip":
                    continue
                cells.append(cell if cell is not None else Cell([], 1))
            final_rows.append(cells)
        header_rows = 0
        for hdr, _ in rows:
            if not hdr:
                break
            header_rows += 1
        last_page = max((i.page for i in all_items), default=first_page)
        if header_rows and not (repeated or self._header_repeats(sig[:header_rows], first_page, last_page)):
            header_rows = 0
        t = Table(final_rows, widths, header_rows, max(0.0, bounds[0] - self.out.frame(first_page)[0]), borders)
        t.pad = pad
        t.page_left = self.out.frame(first_page)[0]
        t.border_color, t.border_w = self._border_style
        first_ink = [i for i in all_items if i.page == first_page and (not hasattr(i, "text") or i.text.strip())]
        t.x0 = min((i.ix0 for i in first_ink), default=bounds[0])
        t.x1 = max((i.ix1 for i in first_ink), default=bounds[-1])
        if all_items:
            t.top = t_top
            last_page = all_items[-1].page
            t.bottom = max((i.bottom if hasattr(i, "text") else i.y1) for i in all_items if i.page == last_page)
            t.page0, t.page1 = first_page, last_page
        return t

    def _table_bounds(self, page, top, col_x0, col_x1, ncols, items):
        # prefer real vertical rules drawn for the table (exact column edges)
        ys = [(i.top if hasattr(i, "text") else i.y0) for i in items if i.page == page]
        ye = [(i.bottom if hasattr(i, "text") else i.y1) for i in items if i.page == page]
        if ys:
            y0, y1 = min(ys), max(ye)
            xs = []
            for rx0, ry0, rx1, ry1, _, _ in self.pc[page].rects:
                if rx1 - rx0 <= 2.5 and ry1 - ry0 > 4 and ry1 > y0 - 4 and ry0 < y1 + 4:
                    xs.append((rx0 + rx1) / 2)
            xs.sort()
            cl = []
            for x in xs:
                if cl and x - cl[-1][-1] < 3:
                    cl[-1].append(x)
                else:
                    cl.append([x])
            edges = [sum(c) / len(c) for c in cl]
            if len(edges) == ncols + 1:
                return edges
            # extra rules (neighbouring tables, double borders, merged cells): snap each
            # column's left edge to the rule just left of where its text starts; columns
            # with no text of their own take the next rule
            ink = [i for i in items if i.page == page and (not hasattr(i, "text") or i.text.strip())]
            if edges and ink:
                lefts = [e for e in edges if e <= min(i.ix0 for i in ink) + 1]
                rights = [e for e in edges if e >= max(i.ix1 for i in ink) - 1]
                if lefts and rights:
                    b = [lefts[-1]]
                    for i in range(1, ncols):
                        inner = [e for e in edges if b[-1] + 2 < e < rights[0] - 2]
                        cx = col_x0[i]
                        cand = [e for e in inner if e <= cx + 1] if cx is not None else inner[:1]
                        if not cand:
                            break
                        b.append(cand[-1] if cx is not None else cand[0])
                    else:
                        return b + [rights[0]]
        # fall back to content extents (+ Word's default 5.4pt cell padding)
        ink = [i.ix0 for i in items if i.page == page and (not hasattr(i, "text") or i.text.strip())]
        known = [x for x in col_x0 if x is not None]
        left = min(ink + known or [self.out.frame(page)[0] + 5.4]) - 5.4
        b = [left]
        for i in range(1, ncols):
            x = col_x0[i]
            if x is None:
                x = b[-1] + 30 + 5.4
            b.append(max(x - 5.4, b[-1] + 8))
        right = max([x for x in col_x1 if x is not None] + [b[-1] + 30]) + 5.4
        b.append(max(right, b[-1] + 8))
        return b

    def _header_repeats(self, head_sigs, first_page, last_page):
        """Did the source repeat the header rows on the table's continuation page?
        (Word draws repeated header rows as untagged artifacts.)"""
        if last_page <= first_page:
            return False
        norm = lambda t: re.sub(r"\s+", "", t)
        art = norm("".join(s.text for s in self.pc[first_page + 1].spans if s.art is not None))
        want = norm("".join(head_sigs).replace("|", ""))
        return bool(want) and want in art

    def _shade(self, items, x0, x1):
        """Fill colour of the painted rectangle behind a cell's first text, if any."""
        s = next((i for i in items if hasattr(i, "text") and i.text.strip()), None)
        if s is None:
            return None
        best = None
        px, py = s.x0 + 0.5, s.y - s.size * 0.3
        for rx0, ry0, rx1, ry1, color, filled in self.pc[s.page].rects:
            if not filled or not color or color == "FFFFFF" or rx1 - rx0 < 4 or ry1 - ry0 < 4:
                continue
            if rx0 <= px <= rx1 and ry0 <= py <= ry1 and rx1 - rx0 <= (x1 - x0) * 3 + 10:
                area = (rx1 - rx0) * (ry1 - ry0)
                if best is None or area < best[0]:
                    best = (area, color)
        return best[1] if best else None

    def _has_borders(self, page, bounds, top, items):
        """Which table edges are actually ruled: subset of top/bottom/left/right/insideH/insideV."""
        on_page = [i for i in items if i.page == page]
        if not on_page:
            return set()
        y1 = max((i.bottom if hasattr(i, "text") else i.y1) for i in on_page)
        x0, x1 = bounds[0], bounds[-1]
        tw = x1 - x0
        sides = set()
        style = collections.Counter()
        for rx0, ry0, rx1, ry1, color, _ in self.pc[page].rects:
            w, h = rx1 - rx0, ry1 - ry0
            before = len(sides)
            if w <= 2.5 and h > 4 and ry1 > top - 4 and ry0 < y1 + 4:      # vertical rule
                style[(color or "000000", round(max(w, 0.25) * 4) / 4)] += 1
                x = (rx0 + rx1) / 2
                if abs(x - x0) < 4:
                    sides.add("left")
                elif abs(x - x1) < 4:
                    sides.add("right")
                elif x0 < x < x1 and any(abs(x - bx) < 4 for bx in bounds[1:-1]):
                    sides.add("insideV")
            elif h <= 2.5 and w > 4 and rx0 < x1 - 2 and rx1 > x0 + 2 and w > min(tw, 40) * 0.3:  # horizontal
                style[(color or "000000", round(max(h, 0.25) * 4) / 4)] += 1
                y = (ry0 + ry1) / 2
                if top - 8 <= y <= top + 2:
                    sides.add("top")
                elif y1 - 2 <= y <= y1 + 10:
                    sides.add("bottom")
                elif top < y < y1:
                    sides.add("insideH")
        if "insideH" in sides and sides & {"left", "right"}:
            sides |= {"top", "bottom"}   # boxed grid; the closing rule may sit on a later page
        self._border_style = style.most_common(1)[0][0] if style else ("000000", 0.5)
        return sides


def _on_edges(x, t):
    edges = [t.page_left + t.indent]
    for w in t.widths:
        edges.append(edges[-1] + w)
    return any(abs(x - e) < 6 for e in edges)


def _side_by_side(a, b):
    """Blocks on the same page that overlap vertically but not horizontally."""
    if a.x0 is None or b.x0 is None:
        return False
    a_bot = a.bottom if a.page1 == a.page0 else 1e9
    b_bot = b.bottom if b.page1 == b.page0 else 1e9
    return b.top < a_bot - 2 and a.top < b_bot - 2 and (b.x0 >= a.x1 - 2 or b.x1 <= a.x0 + 2)


def _inked(b):
    return not isinstance(b, Para) or b.float or b.group or b.rule or any(r.kind in ("img", "group") for r in b.runs) \
        or b.text().strip()


def _side_tables(bl):
    """Paragraphs laid out side by side (signature blocks, 'Name: / Name:' columns) ->
    a borderless table, one column per text column and one row per vertical band."""
    flow = [b for b in bl if isinstance(b, Para) and _inked(b) and not (b.float or b.group or b.rule)
            and b.x0 is not None and b.fl is not None and b.page0 == b.page1]
    parent = list(range(len(flow)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, a in enumerate(flow):
        for j in range(i + 1, len(flow)):
            if _side_by_side(a, flow[j]):
                parent[find(i)] = find(j)
    comps = collections.defaultdict(list)
    for i, b in enumerate(flow):
        comps[find(i)].append(b)
    for members in comps.values():
        if len(members) < 2:
            continue
        # pull in paragraphs lying inside the component's vertical band (e.g. 'Name:' lines)
        top, bottom = min(b.top for b in members), max(b.bottom for b in members)
        members = [b for b in flow if b in members or (top - 1 <= b.top and b.bottom <= bottom + 1)]
        cols = []
        for b in sorted(members, key=lambda b: b.x0):
            c = next((c for c in cols if b.x0 < c[1] - 2 and b.x1 > c[0] + 2), None)
            if c is None:
                cols.append([b.x0, b.x1, [b]])
            else:
                c[0], c[1] = min(c[0], b.x0), max(c[1], b.x1)
                c[2].append(b)
        if len(cols) < 2:
            continue
        cols.sort(key=lambda c: c[0])
        rows = []
        for b in sorted(members, key=lambda b: b.top):
            if rows and b.top < rows[-1][1] - 2:
                rows[-1][1] = max(rows[-1][1], b.bottom)
                rows[-1][2].append(b)
            else:
                rows.append([b.top, b.bottom, [b]])
        fl, fw = members[0].fl, members[0].fw
        edges = [c[0] for c in cols] + [max(cols[-1][1] + 6, fl + fw)]
        widths = [max(edges[i + 1] - edges[i], 12.0) for i in range(len(cols))]
        trows, prev_bottom = [], top
        for rtop, rbot, rblocks in rows:
            cells = []
            for ci, c in enumerate(cols):
                cb = sorted((b for b in rblocks if b in c[2]), key=lambda b: b.top)
                last = None
                for b in cb:
                    delta = b.fl - edges[ci]
                    b.left = max(0.0, b.left + delta)
                    b.tabs = [t + delta for t in b.tabs if t + delta > 0]
                    b.fl, b.fw = edges[ci], widths[ci]
                    b.page_break = False
                    b.before = max(0.0, b.top - (last.bottom if last else prev_bottom))
                    last = b
                cells.append(Cell(cb, 1))
            trows.append(cells)
            prev_bottom = rbot
        t = Table(trows, widths, 0, max(0.0, edges[0] - fl), set())
        t.pad, t.page_left, t.side, t.edges = 0.0, fl, True, edges
        t.top, t.bottom, t.x0, t.x1 = top, bottom, edges[0], edges[-1]
        t.page0 = t.page1 = members[0].page0
        first = min(bl.index(b) for b in members)
        t.page_break = any(b.page_break for b in members)
        rest = [b for b in bl if b not in members]
        rest.insert(min(first, len(rest)), t)
        bl = rest
    # consecutive side-by-side tables with the same columns -> one table
    out = []
    for b in bl:
        p = out[-1] if out else None
        if (isinstance(b, Table) and getattr(b, "side", False) and isinstance(p, Table) and getattr(p, "side", False)
                and len(b.edges) == len(p.edges) and all(abs(x - y) < 10 for x, y in zip(b.edges, p.edges))):
            gap = max(0.0, b.top - p.bottom)
            for c in b.rows[0]:
                if c.blocks:
                    c.blocks[0].before += gap
            p.rows += b.rows
            p.bottom = max(p.bottom, b.bottom)
            continue
        out.append(b)
    return out


def _reading_order(blocks, side_tables=False):
    """Tree order is mostly right, but Word sometimes hangs a nested list item before
    the sibling heading that precedes it. Single-column pages are re-sorted top to
    bottom; pages with side-by-side content keep tree order. Images sitting beside
    other content become floating (anchored at their page position)."""
    by_page = collections.OrderedDict()
    for b in blocks:
        by_page.setdefault(b.page0, []).append(b)
    out = []
    for pg in sorted(by_page):
        bl = by_page[pg]
        # empty paragraphs lying under a (floating) table or picture take no space in the PDF
        solid = [b for b in bl if (isinstance(b, Table) or b.float or b.group or any(r.kind == "img" for r in b.runs))
                 and b.page1 == b.page0]
        bl = [b for b in bl if _inked(b) or not any(o.top - 2 <= b.top and b.bottom <= o.bottom + 2 for o in solid)]
        inked = [b for b in bl if _inked(b)]
        for b in inked:
            if isinstance(b, Para) and b.runs and all(r.kind == "img" for r in b.runs):
                if any(o is not b and _side_by_side(b, o) for o in inked):
                    b.float = True
        flow = [b for b in inked if not b.float]
        multi = any(_side_by_side(a, b) for i, a in enumerate(flow) for b in flow[i + 1:])
        if multi and side_tables:
            bl = _side_tables(bl)
            flow = [b for b in bl if _inked(b) and not b.float]
            multi = any(_side_by_side(a, b) for i, a in enumerate(flow) for b in flow[i + 1:])
        floats = [b for b in bl if b.float]
        bl = [b for b in bl if not b.float]
        if not multi:
            bl.sort(key=lambda b: b.top)
        for f in floats:  # anchor right before the first block that reaches its top
            i = next((k for k, b in enumerate(bl) if (b.bottom if b.page1 == b.page0 else 1e9) > f.top), len(bl))
            bl.insert(i, f)
        out += bl
    return out


def _merge_tabs(tabs):
    out = []
    for t in sorted(t for t in tabs if t > 0):
        if not out or t - out[-1] > 3:
            out.append(t)
    return out


_LEADER = re.compile(r"[.\u2026\u00b7_]{4,}")


def _dot_leader(runs):
    """'Introduction ........ 100' -> text, tab, '100' (the dots become a tab leader)."""
    texts = "".join(r.text if r.kind == "t" else "\t" for r in runs)
    m = _LEADER.search(texts)
    if not m or not re.fullmatch(r"[\s.\u2026\u00b7_\t]*([\divxlcIVXLC]+|\d+-\d+)\s*", texts[m.start():]):
        return runs, False
    out, pos, cut = [], 0, m.start()
    for r in runs:
        n = len(r.text) if r.kind == "t" else 1
        if pos + n <= cut:
            out.append(r)
        elif pos < cut:
            out.append(Run(r.text[:cut - pos].rstrip(), r.fmt))
        pos += n
    tail = texts[m.start():]
    num = re.search(r"([\divxlcIVXLC]+|\d+-\d+)\s*$", tail).group(1)
    fmt = next((r.fmt for r in reversed(runs) if r.kind == "t" and r.fmt), None)
    return out + [Run(kind="tab", extra="leader"), Run(num, fmt)], True


def _lstrip_runs(runs):
    while runs and (runs[0].kind == "tab" or runs[0].kind == "t" and not runs[0].text.strip()):
        runs.pop(0)
    if runs and runs[0].kind == "t":
        runs[0].text = runs[0].text.lstrip()
    return runs


def _pdf_text(b):
    if b.startswith(b"\xfe\xff"):
        return b[2:].decode("utf-16-be", "replace")
    if b.startswith(b"\xef\xbb\xbf"):
        return b[3:].decode("utf-8", "replace")
    return b.decode("latin-1")


# ------------------------------------------------------------------ untagged fallback

class GeometryConverter(Builder):
    """ponytail: untagged PDFs get line/paragraph/heading/bullet recovery only;
    no table detection. Upgrade: grid from ruling lines in PageContent.rects."""

    def convert(self):
        blocks = []
        body_size = self.out.normal.size
        for pc in self.pc:
            claimed = TaggedConverter._claim_overlays(self, pc)
            items = [s for s in pc.spans if s.art is None and s.text and id(s) not in claimed]
            lines = _lines(items)
            imgs = sorted((i for i in pc.images if i.art is None), key=lambda i: i.y0)
            paras, cur = [], []
            for ln in lines:
                if cur:
                    prev = cur[-1]
                    gap = ln[0].y - prev[0].y
                    pitch = max(s.size for s in prev) * 1.6
                    starts_item = ln[0].text.strip()[:1] in BULLET_CHARS
                    if gap > pitch or gap < 0 or starts_item or abs(ln[0].x0 - prev[0].x0) > 40 \
                            or max(s.size for s in ln) != max(s.size for s in prev):
                        paras.append(cur)
                        cur = []
                cur.append(ln)
            if cur:
                paras.append(cur)
            entries = [(p[0][0].y, "p", p) for p in paras] + [(i.y0, "i", i) for i in imgs]
            entries.sort(key=lambda e: e[0])
            for _, kind, obj in entries:
                if kind == "i":
                    TaggedConverter.images(self, [obj], blocks, None)
                    continue
                spans = [s for ln in obj for s in ln]
                text = "".join(s.text for s in spans).strip()
                size = max(s.size for s in spans)
                style = "Normal"
                if size >= body_size * 1.15 and len(text) < 120:
                    style = "Heading1" if size >= body_size * 1.5 else "Heading2"
                bullet = text[:1] in BULLET_CHARS and len(text) > 2
                if bullet:
                    first = spans[0]
                    first.text = first.text.lstrip()[1:].lstrip()
                    spans = [s for s in spans if s.text] or spans
                p = self.para_from_spans(spans, style)
                if p:
                    if bullet:
                        p.num = (self.out.bullets.setdefault(text[0], len(self.out.bullets) + 1), 0)
                    blocks.append(p)
        return blocks


# ------------------------------------------------------------------ driver

def _text_right(spans, page_w):
    """Right edge of the text area: justified lines all end there, so it is the most
    common line end. (A percentile is pulled outwards by tables wider than the text.)"""
    ends = {}
    for sp in spans:
        k = (sp.page, round(sp.y))
        ends[k] = max(ends.get(k, 0.0), sp.ix1)
    hist = collections.Counter(round(e) for e in ends.values() if e > page_w * 0.5)
    if hist:
        mode, n = max(hist.items(), key=lambda kv: (sum(hist.get(kv[0] + d, 0) for d in (-1, 0, 1)), kv[0]))
        near = [e for e in ends.values() if abs(e - mode) <= 1.5]
        if len(near) >= 10:
            return max(near)
    return _percentile([sp.ix1 for sp in spans], 0.98)


def _percentile(vals, q):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[min(len(vals) - 1, max(0, int(len(vals) * q)))]


def build_document(pdf, progress=None):
    pages = pdf.pages()
    if not pages:
        raise ValueError("PDF has no pages")
    interp = Interpreter(pdf)
    pcs = []
    for i, p in enumerate(pages):
        pcs.append(interp.run_page(p, i))
        if progress:
            progress(i + 1, len(pages))
    out = Document()
    body = [s for pc in pcs for s in pc.spans if s.art is None and s.text.strip()]
    if body:
        weight = lambda sp: max(1, len(sp.text) // 8)
        sizes = collections.Counter(round(s.size * 2) / 2 for s in body for _ in range(weight(s)))
        fams = collections.Counter(s.font.family for s in body for _ in range(weight(s)))
        out.normal = Fmt(fams.most_common(1)[0][0], sizes.most_common(1)[0][0], False, False, None, False, None)

    tagged = pdf.r(pdf.catalog, "StructTreeRoot") is not None and any(
        s.mcid is not None for pc in pcs for s in pc.spans)
    hf = _sections(out, pcs, pages, tagged)
    conv = TaggedConverter(pdf, out, pcs, pages) if tagged else GeometryConverter(pdf, out, pcs)
    _fill_headers(conv, out, hf, len(pages))
    out.blocks = conv.convert()
    _spacing(out)
    out.tagged = tagged
    info = pdf.r(pdf.trailer, "Info", {}) or {}  # document information dictionary (§14.3.3)
    out.title = _pdf_text(info.get("Title")) if isinstance(info.get("Title"), bytes) else ""
    out.author = _pdf_text(info.get("Author")) if isinstance(info.get("Author"), bytes) else ""
    return out


_PAGE_NO = re.compile(r"(?i)page\s*(\d+)\s*(?:of|/)\s*(\d+)|page\s*(\d+)|^\W*(\d+)\W*$")


class _PageHF:
    __slots__ = ("h", "f", "hi", "fi", "hsig", "fsig", "shown", "total")


def _sections(out, pcs, pages, tagged):
    """Split pages into DOCX sections wherever page size, header text or page
    numbering (restart, e.g. 'Page 1 of 20' per part) changes."""
    n = len(pcs)

    def norm(spans):
        return re.sub(r"\d+", "#", re.sub(r"\s+", " ", "".join(s.text for s in spans))).strip()

    info = []
    for pc, pg in zip(pcs, pages):
        H = pg.height
        x = _PageHF()
        x.h, x.f, x.hi, x.fi = [], [], [], []
        for o in pc.spans + pc.images:
            y0, y1 = (o.top, o.bottom) if hasattr(o, "text") else (o.y0, o.y1)
            z = None
            if o.art is not None:
                a = str(o.art)
                z = "h" if a == "Header" else "f" if a == "Footer" else \
                    ("h" if y1 < H * 0.12 else "f" if y0 > H * 0.88 else None) \
                    if a in ("Pagination", "Artifact", "Layout") else None
            elif not tagged:
                z = "h" if y1 < H * 0.08 else "f" if y0 > H * 0.92 else None
            if z:
                getattr(x, z + ("" if hasattr(o, "text") else "i")).append(o)
        x.hsig, x.fsig = norm(x.h), norm(x.f)
        info.append(x)

    if not tagged:  # untagged: only text repeated on several pages is header/footer
        for attr in ("h", "f"):
            cnt = collections.Counter(getattr(x, attr + "sig") for x in info)
            for x in info:
                if n > 1 and cnt[getattr(x, attr + "sig")] < 2:
                    setattr(x, attr, [])
                    setattr(x, attr + "i", [])
                    setattr(x, attr + "sig", "")
                for o in getattr(x, attr) + getattr(x, attr + "i"):
                    o.art = "hf"

    for x in info:
        txt = re.sub(r"(?<=\d)\s+(?=\d)", "", " ".join(s.text for s in sorted(x.f + x.h, key=lambda s: (round(s.y), s.x0))))
        x.shown = x.total = None
        for part in (txt, " ".join(s.text for s in x.f).strip()):
            m = _PAGE_NO.search(part.strip())
            if m:
                g = m.groups()
                x.shown = int(g[0] or g[2] or g[3])
                x.total = int(g[1]) if g[1] else None
                break

    # boundaries
    starts = {0}
    last_num = None   # (page, shown) of the last numbered page in the current section
    for i in range(1, n):
        a, b = pages[i - 1], pages[i]
        if (round(a.width), round(a.height)) != (round(b.width), round(b.height)):
            starts.add(i)
        elif info[i].hsig and info[i - 1].hsig and info[i].hsig != info[i - 1].hsig:
            starts.add(i)
        if info[i].shown is not None:
            if last_num and info[i].shown != last_num[1] + (i - last_num[0]):
                # numbering restarted; unnumbered pages just before belong to the new part
                starts.add(max(last_num[0] + 1, i - (info[i].shown - 1)))
            last_num = (i, info[i].shown)
        if i in starts and info[i].shown is None:
            last_num = None
        elif i in starts:
            last_num = (i, info[i].shown)
    starts = sorted(starts)

    hf = []   # per section: (page whose header/footer is the default, first-page page or None)
    prev_last_shown = 0
    for k, st in enumerate(starts):
        en = (starts[k + 1] if k + 1 < len(starts) else n) - 1
        pg = pages[st]
        sec = Section(st, en, pg.width, pg.height)
        body = [s for i in range(st, en + 1) for s in pcs[i].spans if s.art is None and s.text.strip()]
        if len(body) > 20:
            ml = _percentile([s.x0 for s in body], 0.03)
            mr = sec.w - _text_right(body, sec.w)
            mt = _percentile([s.top for s in body], 0.01)
            mb = sec.h - max(s.bottom for s in body) - 1.0
            sec.margins = tuple(max(18.0, min(v, 144.0)) for v in (mt, mr, mb, ml))
        elif out.sections:
            sec.margins = out.sections[-1].margins
        rng = range(st, en + 1)
        common = collections.Counter((info[i].hsig, info[i].fsig) for i in rng).most_common(1)[0][0]
        dflt = next(i for i in rng if (info[i].hsig, info[i].fsig) == common)
        first = st if en > st and (info[st].hsig, info[st].fsig) != common else None
        hf.append((dflt, first))
        hs = [s.top for s in info[dflt].h] + [im.y0 for im in info[dflt].hi]
        fs = [s.bottom for s in info[dflt].f] + [im.y1 for im in info[dflt].fi]
        sec.header_dist = max(10.0, min(hs)) if hs else min(36.0, sec.margins[0])
        sec.footer_dist = max(10.0, sec.h - max(fs)) if fs else min(36.0, sec.margins[2])
        numbered = next((i for i in rng if info[i].shown is not None), None)
        if numbered is not None:
            start_no = info[numbered].shown - (numbered - st)
            if start_no != prev_last_shown + 1 and start_no >= 0:
                sec.pg_start = start_no
            prev_last_shown = start_no + (en - st)
        else:
            prev_last_shown += en - st + 1
        out.sections.append(sec)
        out.page_section += [len(out.sections) - 1] * (en - st + 1)
    out.hf_info = info
    return hf


def _fill_headers(conv, out, hf, npages):
    info = out.hf_info
    for sec, (dflt, first) in zip(out.sections, hf):
        sec_len = sec.end - sec.start + 1
        sec.header = _hf_blocks(conv, info[dflt], "h", dflt, npages, sec_len)
        sec.footer = _hf_blocks(conv, info[dflt], "f", dflt, npages, sec_len)
        if first is not None:
            sec.first_header = _hf_blocks(conv, info[first], "h", first, npages, sec_len)
            sec.first_footer = _hf_blocks(conv, info[first], "f", first, npages, sec_len)
    del out.hf_info


def _hf_blocks(conv, x, z, page, npages, sec_len):
    spans, imgs = getattr(x, z), getattr(x, z + "i")
    total_kind = None
    if x.total is not None:
        total_kind = "NUMPAGES" if x.total == npages else "SECTIONPAGES" if x.total == sec_len else None
    blocks = []
    for ln in _lines(sorted(spans, key=lambda s: (round(s.y), s.x0))):
        p = conv.para_from_spans(ln)
        if not p:
            continue
        if x.shown is not None:
            _split_numbers(p, x.shown, x.total, total_kind)
        blocks.append(p)
    if imgs:
        TaggedConverter.images(conv, imgs, blocks, None)
    for b in blocks:
        b.page0 = b.page1 = page
    blocks = _reading_order(blocks)
    while blocks and not _inked(blocks[-1]):
        blocks.pop()
    while blocks and not _inked(blocks[0]):
        blocks.pop(0)
    return blocks


def _split_numbers(p, shown, total, total_kind):
    """'Page 3 of 40' -> text + PAGE / SECTIONPAGES|NUMPAGES field runs.
    A total that matches neither the document nor the section stays literal text."""
    new = []
    nums = {str(shown)} | ({str(total)} if total is not None and total_kind else set())
    pat = re.compile(r"(?<![\d.])(\d+)(?![\d.])")
    seen_page = False
    for r in p.runs:
        if r.kind != "t":
            new.append(r)
            continue
        pos = 0
        for m in pat.finditer(r.text):
            v = m.group()
            if v not in nums:
                continue
            if not seen_page and v == str(shown):
                kind = "PAGE"
                seen_page = True
            elif seen_page and total is not None and v == str(total) and total_kind:
                kind = total_kind
            else:
                continue
            if m.start() > pos:
                new.append(Run(r.text[pos:m.start()], r.fmt))
            new.append(Run(v, r.fmt, "field", kind))
            pos = m.end()
        if pos < len(r.text):
            new.append(Run(r.text[pos:], r.fmt))
    p.runs = new


def _spacing(out):
    """Vertical whitespace between consecutive blocks -> space-before; page breaks
    where the PDF page ended early (an explicit break in the source)."""
    # line pitch / font size ratio of this document's multi-line paragraphs; single-line
    # paragraphs get the same pitch so Word's line boxes match the PDF's.
    ratios = sorted(b.line / _size(b) for b in out.blocks if isinstance(b, Para) and b.line and _size(b))
    ratio = ratios[len(ratios) // 2] if ratios else 1.2
    ratio = min(max(ratio, 1.0), 2.0)
    out.line_ratio = ratio

    def fill_lines(blocks):
        for b in blocks:
            if isinstance(b, Para):
                if not b.line and b.y_first is not None:
                    b.line = round(_size(b) * ratio, 2)
            else:
                for row in b.rows:
                    for c in row:
                        fill_lines(c.blocks)
    fill_lines(out.blocks)

    prev = last_ink = None
    for b in out.blocks:
        if prev is not None:
            if b.page0 == prev.page1:
                if isinstance(b, Para) and isinstance(prev, Para) and b.y_first is not None \
                        and prev.y_last is not None:
                    b.before = max(0.0, min(b.y_first - prev.y_last - b.line, 72.0))
                else:
                    b.before = max(0.0, min(b.top - prev.bottom, 72.0))
            else:
                b.before = 0.0
                # >~3 lines of the page left without visible content (empty spacer lines
                # don't count): the source broke the page on purpose
                ref = last_ink if last_ink is not None and last_ink.page1 == prev.page1 else prev
                ps = out.sec(ref.page1)
                content_bottom = ps.h - ps.margins[2]
                if content_bottom - ref.bottom > 40:
                    b.page_break = True
                    b.before = max(0.0, min(b.top - out.sec(b.page0).margins[0], 72.0))
        prev = b
        if _inked(b):
            last_ink = b

    # empty spacer paragraphs at a PDF page's end or start turn into stray blank lines once
    # the text reflows (the page-break decisions above already used them)
    bl = out.blocks
    inked = [_inked(b) for b in bl]
    keep, carry = [], False
    for i, b in enumerate(bl):
        if not inked[i]:
            nxt = next((bl[j] for j in range(i + 1, len(bl)) if inked[j]), None)
            prv = next((bl[j] for j in range(i - 1, -1, -1) if inked[j]), None)
            if (nxt is None or nxt.page0 > b.page1) or (prv is None or prv.page1 < b.page0):
                carry = carry or b.page_break
                continue
        if carry and not b.page_break:
            b.page_break, b.before = True, 0.0
        carry = False
        keep.append(b)
    out.blocks = keep


def _size(p):
    sizes = [r.fmt.size for r in p.runs if r.kind == "t" and r.fmt]
    return max(sizes) if sizes else 11.0

