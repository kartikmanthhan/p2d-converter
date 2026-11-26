"""Tagged PDFs (PDF32000 §14.7-14.8): the StructTreeRoot says what every piece of content
is (H1, P, Table/TR/TD, L/LI, Figure ...) and MCIDs tie it to the glyphs the content
interpreter positioned. Used only for tagged PDFs; untagged ones go to untagged.py."""
import bisect
import collections
import itertools
import re
import unicodedata
import warnings

from ..model import Cell, Document, Fmt, Para, Run, Section, Table, image_data
from ..pdf import Ref
from .common import (
    BULLET_CHARS,
    Builder,
    _column_margins,
    _column_order,
    _columns,
    _inked,
    _lines,
    _lone_line,
    _lstrip_runs,
    _merge_tabs,
    _pdf_text,
    _percentile,
    _side_by_side,
    _spacing,
    _text_right,
    _tilted,
)
from .headers import _PAGE_NO, _split_numbers, fill_headers
from .roles import INLINE_TAGS, PARA_TAGS, STANDARD
from .tagged_tables import TablesMixin, _drop_inner_blanks, _join_split_tables
from .untagged import UntaggedConverter, _repeated_hf


class TaggedConverter(TablesMixin, Builder):
    def __init__(self, pdf, out, page_contents, pages):
        super().__init__(pdf, out, page_contents)
        self.page_idx = {p.num: i for i, p in enumerate(pages)}
        st = pdf.r(pdf.catalog, "StructTreeRoot")
        self.root = st
        self.rolemap = pdf.r(st, "RoleMap", {}) or {}
        self.hoisted = []
        self.notes = []   # footnotes found inside a paragraph's text: (element, page), written after it
        self.used_mc = set()   # (page, MCID) pairs the structure tree points to
        self.tagged_pages = {i for i, pc in enumerate(page_contents) if _has_tags(pc)}
        claimed = set()
        for pc in page_contents:
            claimed |= self._claim_overlays(pc)
        self.vfigs = []
        cell_mcids = self.cell_mcids = self._cell_mcids()
        for i, pc in enumerate(page_contents):
            if i in self.tagged_pages:  # untagged pages are converted from their layout (build_document)
                claimed |= self._claim_vector_figures(i, pc, cell_mcids, claimed)
        self.mc = collections.defaultdict(list)
        for i, pc in enumerate(page_contents):
            for s in pc.spans:
                if s.mcid is not None and s.art is None and id(s) not in claimed:
                    self.mc[(i, s.mcid)].append(s)
            for im in pc.images:
                if im.mcid is not None and im.art is None:
                    self.mc[(i, im.mcid)].append(im)

    def _geometry(self, p, spans, frame, body_x=None):
        cols = self.out.columns.get(spans[0].page) if frame is None else None
        runs_on = False
        if cols:   # running on into the next column or page: placed and indented by its first part
            g = (cols[1] + cols[2]) / 2

            def col(ln):
                ink = [s for s in ln if s.text.strip()] or ln
                return ln[0].page, (0 if max(s.ix1 for s in ink) <= g + 2 else 1 if min(s.ix0 for s in ink) >= g - 2 else None)
            lines = _lines(spans)
            first = col(lines[0])
            if first[1] is not None:
                part = [s for ln in itertools.takewhile(lambda ln: col(ln) == first, lines) for s in ln]
                runs_on, spans = len(part) < len(spans), part
        ink = [s for s in spans if s.text.strip()] or spans
        fl, fr = frame or self.out.frame(spans[0].page, min(s.ix0 for s in ink), max(s.ix1 for s in ink))
        lines = _lines(spans)
        p.top = min(s.top for s in lines[0])
        p.bottom = max(s.bottom for s in lines[-1])
        p.page0, p.page1 = spans[0].page, spans[-1].page
        p.y_first, p.y_last = max(s.y for s in lines[0]), max(s.y for s in lines[-1])
        lefts_ink = [next((s.ix0 for s in ln if self._inked(s)), ln[0].x0) for ln in lines]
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
        tabbed = any(r.kind == "tab" and isinstance(r.extra, (int, float)) for r in p.runs)
        if all(abs(m - center) < max(6, width * 0.02) for m in mids) and min(lefts_ink) - fl > 15 \
                and not tabbed:
            p.align, p.left, p.first, p.tabs = "center", 0.0, 0.0, []
        elif len(lines) == 1 and abs(rights[0] - fr) < 12 and lefts_ink[0] - fl > width * 0.3:
            p.align, p.left, p.first = "right", 0.0, 0.0
        elif len(lines) > 2 and all(abs(r - fr) < 4 for r in (rights if runs_on else rights[:-1])):
            p.align = "both"
        elif len(lines) == 2 and abs(rights[0] - fr) < 3 and rights[1] < fr - 20:
            p.align = "both"
        if p.align == "both":   # justified: a wide gap inside a line is a stretched space, only the label's tab is real
            prev = None
            for r, nxt in zip(p.runs, p.runs[1:] + [None]):
                if r.kind == "tab" and isinstance(r.extra, (int, float)) and abs(r.extra - fl - p.left) > 3 \
                        and not (r.fmt and r.fmt.underline):   # an underlined tab is a form's blank to fill in
                    spaced = (prev and prev.text[-1:].isspace()) or (nxt and nxt.kind == "t" and nxt.text[:1].isspace())
                    r.kind, r.text, r.fmt, r.extra = "t", "" if spaced else " ", prev.fmt if prev else None, None
                if r.kind == "t":
                    prev = r
            blanks = [r.extra - fl for r in p.runs if r.kind == "tab" and r.fmt and r.fmt.underline]
            p.tabs = [t for t in p.tabs if abs(t - p.left) <= 3 or any(abs(t - b) <= 1 for b in blanks)]
        if len(lines) > 1:
            ys = [ln[0].y for ln in lines if ln[0].page == lines[0][0].page]
            gaps = sorted(b - a for a, b in zip(ys, ys[1:]) if b > a)
            if gaps:
                p.line = gaps[len(gaps) // 2]

    def _is_underlined(self, s):
        rules, ys = self._underlines(s.page)
        if not s.text.strip():
            return False
        lo = bisect.bisect_left(ys, s.y + 0.03 * s.size)
        hi = bisect.bisect_right(ys, s.y + 0.22 * s.size)
        ink = s.ix1 - s.ix0
        covered = sum(max(0.0, min(x1, s.ix1) - max(x0, s.ix0)) for _, x0, x1 in rules[lo:hi])
        return ink > 0 and covered >= 0.6 * ink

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
                self.used_mc.add((page, kr))
            elif isinstance(kr, dict):
                t = kr.get("Type")
                if t == "MCR":
                    pp = self.pg(kr, page)
                    out += self.mc.get((pp, kr.get("MCID")), [])
                    self.used_mc.add((pp, kr.get("MCID")))
                elif t == "OBJR":
                    continue
                elif "S" in kr and self.role(kr) in ("Note", "FENote"):
                    self.notes.append((kr, page))   # a footnote tagged inside its reference mark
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
        blocks += self._orphans()
        blocks = self._ruled_columns(blocks)
        vf = [self.group(None, None, v, None) for v in self.vfigs]
        return _drop_inner_blanks(_join_split_tables(_reading_order(blocks + vf + self._rules(blocks), side_tables=True, columns=self.out.columns)))

    def _orphans(self):
        """Marked content no structure element points to (broken tags, e.g. in a PDF put together
        from several documents) would be lost: one paragraph per line group, placed by position."""
        out = []
        by_page = collections.defaultdict(list)
        for (pg, mcid), items in self.mc.items():
            if (pg, mcid) not in self.used_mc and any(not hasattr(i, "text") or i.text.strip() for i in items):
                by_page[pg].append(items)
        for pg, groups in sorted(by_page.items()):
            groups.sort(key=lambda g: min(i.seq for i in g))
            merged = []   # marked-content runs on one line (a list label and its text) make one paragraph
            for g in groups:
                ys = {round(i.y) for i in g if hasattr(i, "text")}
                prev = merged[-1] if merged else None
                if prev is not None and ys and any(abs(y - round(i.y)) <= 2 for y in ys for i in prev if hasattr(i, "text")):
                    prev += g
                else:
                    merged.append(list(g))
            for g in merged:
                self.emit_items(sorted(g, key=lambda i: i.seq), out, None, "Normal")
        # pictures a tagged page draws outside any marked content; one repeated on several pages
        # is a letterhead or footer logo left untagged, not content
        loose = collections.defaultdict(list)
        for pg in sorted(self.tagged_pages):
            for im in self.pc[pg].images:
                if im.mcid is None and im.art is None and (im.x1 - im.x0) * (im.y1 - im.y0) >= 100:
                    loose[id(im.stream)].append(im)
        for ims in loose.values():
            if len({im.page for im in ims}) < 3:
                for im in ims:
                    self.images([im], out, None)
        return out

    def _ruled_columns(self, blocks):
        """Forms drawn as columns of vertical lines with no horizontal ones, whose rows the tags
        give as plain paragraphs ('1 <tab> Sl No'): a table with those columns, one row per line,
        sideways text merged down the rows it spans, and the drawn lines as cell sides."""
        pages = collections.defaultdict(list)
        for b in blocks:
            pages[b.page0].append(b)
        out = list(blocks)
        for pg, bl in pages.items():
            if pg >= len(self.pc) or any(isinstance(b, Table) for b in bl):
                continue
            rects = self.pc[pg].rects
            vs = [((x0 + x1) / 2, y0, y1) for x0, y0, x1, y1, c, _ in rects
                  if x1 - x0 <= 2.5 and y1 - y0 >= 60 and (c or "000000") != "FFFFFF"]
            xs = []
            for x, y0, y1 in sorted(vs):
                if xs and x - xs[-1][0] <= 3:
                    xs[-1][1:] = [min(xs[-1][1], y0), max(xs[-1][2], y1)]
                else:
                    xs.append([x, y0, y1])
            if len(xs) < 3:
                continue
            X0, X1 = xs[0][0], xs[-1][0]
            Y0, Y1 = min(v[1] for v in xs), max(v[2] for v in xs)
            if any(y1 - y0 <= 2.5 and x1 - x0 > 20 and Y0 + 2 < (y0 + y1) / 2 < Y1 - 2 and x0 < X1 and x1 > X0
                   for x0, y0, x1, y1, _, _ in rects):
                continue   # horizontal lines inside: a ruled grid, not this kind of form
            box = lambda b: b.vbox or (b.x0, b.top, b.x1, b.bottom)
            members = [b for b in bl if isinstance(b, Para) and _inked(b) and b.x0 is not None and b.page1 == pg
                       and not (b.float or b.group or b.rule) and X0 - 2 <= box(b)[0] and box(b)[2] <= X1 + 2
                       and Y0 - 4 <= box(b)[1] and box(b)[3] <= Y1 + 4]
            flat = [b for b in members if not b.vert]
            if len(flat) < 3:
                continue
            cols = [v[0] for v in xs]
            col_of = lambda x: max(0, min(len(cols) - 2, max(k for k, c in enumerate(cols) if c <= x + 2) if x + 2 >= cols[0] else 0))
            rows = []   # [top, bottom, {col: runs}]
            for b in sorted(flat, key=lambda b: b.top):
                segs, x, cur = [], b.x0, []
                for r in b.runs:
                    if r.kind == "tab" and isinstance(r.extra, (int, float)):
                        segs.append((x, cur))
                        x, cur = r.extra, []
                    else:
                        cur.append(r)
                segs.append((x, cur))
                if rows and b.top < rows[-1][1] - 2:
                    row = rows[-1]
                    row[1] = max(row[1], b.bottom)
                else:
                    row = [b.top, b.bottom, {}]
                    rows.append(row)
                for x, runs in segs:
                    runs = _lstrip_runs(runs)
                    if runs:
                        row[2].setdefault(col_of(x), []).append((b, runs))
            ncol = len(cols) - 1
            grid = [[None] * ncol for _ in rows]
            for r, (top, bottom, cells) in enumerate(rows):
                for c, parts in cells.items():
                    paras = []
                    for src, runs in parts:
                        q = Para(runs, src.style)
                        q.fl, q.fw = cols[c] + 2, cols[c + 1] - cols[c] - 4
                        q.top, q.bottom, q.x0, q.x1, q.page0, q.page1 = src.top, src.bottom, cols[c] + 2, cols[c + 1] - 2, pg, pg
                        q.line, q.y_first, q.y_last = src.line, src.y_first, src.y_last
                        paras.append(q)
                    grid[r][c] = Cell(paras, 1)
            for b in members:   # sideways text: merged down the rows it covers
                if not b.vert:
                    continue
                x0, y0, x1, y1 = b.vbox
                c = col_of((x0 + x1) / 2)
                span = [r for r, row in enumerate(rows) if y0 - 2 <= (row[0] + row[1]) / 2 <= y1 + 2]
                if not span or any(grid[r][c] for r in span):
                    continue
                b.fl, b.fw, b.left, b.first = cols[c] + 2, cols[c + 1] - cols[c] - 4, 0.0, 0.0
                grid[span[0]][c] = Cell([b], 1, "restart" if len(span) > 1 else None)
                for r in span[1:]:
                    grid[r][c] = Cell([], 1, "continue")
            used = {id(p) for row in grid for cell in row if cell for p in cell.blocks if p.vert} | {id(b) for b in flat}
            line = (lambda c, w: (c or "000000", max(w, 0.5)))
            for r, (top, bottom, _) in enumerate(rows):
                mid = (top + bottom) / 2
                for c in range(ncol):
                    cell = grid[r][c] = grid[r][c] or Cell([], 1)
                    side = lambda x: next((line(col, x1 - x0) for x0, y0, x1, y1, col, _ in rects if x1 - x0 <= 2.5
                                           and abs((x0 + x1) / 2 - x) < 3 and y0 - 2 <= mid <= y1 + 2), None)
                    cell.borders = {"left": side(cols[c]), "right": side(cols[c + 1])}
            fl = self.out.frame(pg)[0]
            t = Table(grid, [cols[k + 1] - cols[k] for k in range(ncol)], 0, max(0.0, cols[0] - fl), set())
            t.pad, t.page_left = 2.0, fl
            t.row_h = [rows[k + 1][0] - rows[k][0] if k + 1 < len(rows) else rows[k][1] - rows[k][0] + 4 for k in range(len(rows))]
            t.top, t.bottom, t.x0, t.x1 = rows[0][0], max(Y1, rows[-1][1]), cols[0], cols[-1]
            t.page0 = t.page1 = pg
            first = min(out.index(b) for b in members if id(b) in used)
            out = [b for b in out if id(b) not in used]
            out.insert(min(first, len(out)), t)
        return out

    # -- block-level walk
    def block(self, el, out, page, frame, depth):
        size = len(out)
        try:
            self._block(el, out, page, frame, depth)
        except (IndexError, KeyError) as error:  # a malformed element must not fail the whole PDF
            warnings.warn("p2d: element %r not converted as structure (%r); keeping its text" % (self.role(el), error))
            del out[size:]
            self.hoisted = []
            self._flatten(el, out, self.pg(el, page), frame, depth)
        while self.notes:
            note, pg = self.notes.pop(0)
            self._block(note, out, pg, frame, depth)

    def _block(self, el, out, page, frame, depth):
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
            self._flatten(el, out, page, frame, depth)

    def _flatten(self, el, out, page, frame, depth):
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
        groups = _blank_line_groups(spans, imgs) if not label else [spans]
        if len(groups) == 1 and not imgs:
            spans = groups[0]   # blank lines before/after the text print nothing and must not place it
        if len(groups) > 1 or (imgs and groups and sum(map(len, groups)) < len(spans)):
            # one tagged paragraph made of lines set apart by blank lines (Word: line breaks), with
            # pictures between them (a signature block): one paragraph per group, pictures in place
            entries =[((g[0].page, min(s.top for s in g)), "p", g) for g in groups] + \
                [((im.page, im.y0), "i", im) for im in imgs]
            p = None
            for _, kind, obj in sorted(entries, key=lambda e: e[0]):
                if kind == "i":
                    self.images([obj], out, frame)
                    continue
                q = self.para_from_spans(obj, style, frame)
                if q and (q.text().strip() or style == "Normal"):
                    out.append(q)
                    p = p or q
            return p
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
            if pi not in self.tagged_pages:   # untagged pages draw their own (UntaggedConverter)
                continue
            fl, fr = self.out.frame(pi)
            seen = []
            pieces = [((q.y0 + q.y1) / 2, q.x0, q.x1) for q in pc.paths if q.y1 - q.y0 <= 3]
            for p in pc.paths:
                w, h = p.x1 - p.x0, p.y1 - p.y0
                if h > 3 or id(p) in claimed or str(p.art) in ("Header", "Footer") \
                        or not _lone_line(pc.spans, pieces, ((p.y0 + p.y1) / 2, p.x0, p.x1), fr - fl):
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

    def images(self, imgs, out, frame):
        fl, fr = frame or self.out.frame(imgs[0].page)
        if any(id(im) in self.regions for im in imgs):
            for im in imgs:
                res = image_data(self.pdf, im.stream, im.inline, im.fill)
                if id(im) in self.regions:  # the overlays stay even when the picture itself shows nothing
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
            res = image_data(self.pdf, im.stream, im.inline, im.fill)
            if not res:
                continue
            fw, fh = im.x1 - im.x0, im.y1 - im.y0
            crop = ((vx0 - im.x0) / fw, (vy0 - im.y0) / fh, (im.x1 - vx1) / fw, (im.y1 - vy1) / fh)
            orient = im.orient
            if len(orient) > 2:   # tilted: crop in the picture's own coordinates
                tilt = _tilted(im, crop)
                if tilt is None:
                    continue
                (vx0, vy0, vx1, vy1), crop, orient = tilt
                crop = crop or (0, 0, 0, 0)
            w, h = vx1 - vx0, vy1 - vy0
            if w > fr - fl:
                h, w = h * (fr - fl) / w, fr - fl
            sec = self.out.sec(im.page)
            tall = sec.h - sec.margins[0] - sec.margins[2] - 2  # never taller than the text area
            if h > tall:
                w, h = w * tall / h, tall
            runs.append(Run(kind="img", extra=(res[0], res[1], w, h, (vx0, vy0),
                                                crop if max(crop) > 0.005 else None, orient)))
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
            if first is not None and frame and label and first.x0 is not None and label[0].x0 < frame[1] < first.x0:
                # Word files a table row as one list item: the label ("i.") in the first cell, its body
                # in a later cell. The label stays in its cell; the body is moved to its own cell later
                first = None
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
                    fl = first.fl if first.fl is not None else (frame or self.out.frame(label[0].page))[0]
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
        fl = para.fl if para.fl is not None else (frame or self.out.frame(label[0].page))[0]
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


def _on_edges(x, t):
    edges = [t.page_left + t.indent]
    for w in t.widths:
        edges.append(edges[-1] + w)
    return any(abs(x - e) < 6 for e in edges)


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
    taken = set()   # ids of paragraphs already placed in a table built here
    for members in comps.values():
        if len(members) < 2:
            continue
        # pull in paragraphs lying inside the component's vertical band (e.g. 'Name:' lines),
        # but none another side-by-side table already holds (bands can overlap)
        top, bottom = min(b.top for b in members), max(b.bottom for b in members)
        members = [b for b in flow if id(b) not in taken and (b in members or (top - 1 <= b.top and b.bottom <= bottom + 1))]
        if len(members) < 2:
            continue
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
        taken.update(id(b) for b in members)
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


def _reading_order(blocks, side_tables=False, columns=None):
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
        if columns and pg in columns:
            out += _column_order(bl, columns[pg])
            continue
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


def _tree_pages(pdf, pages):
    """Indexes of the pages the structure tree points into, or None for a tree too large to walk.
    A PDF put together from several documents can keep the marked content of the later ones with
    no tag pointing to it: those pages are read from their layout, like untagged ones (their
    marked content alone knows nothing of table cells, headers or footers)."""
    idx = {p.num: i for i, p in enumerate(pages)}
    out, stack, steps = set(), [(pdf.r(pdf.r(pdf.catalog, "StructTreeRoot"), "K"), None)], 0
    while stack:
        steps += 1
        if steps > 2000000:   # bound a malformed tree that loops
            return None
        k, pg = stack.pop()
        k = pdf.resolve(k)
        if isinstance(k, list):
            stack += [(x, pg) for x in k]
        elif isinstance(k, dict):
            p = k.get("Pg")
            pg = idx.get(p.num, pg) if isinstance(p, Ref) else pg
            if k.get("Type") == "MCR":
                out.add(pg)
            elif "S" in k:
                stack.append((k.get("K"), pg))
        elif isinstance(k, int):
            out.add(pg)
    return out


def _has_tags(pc):
    return any(s.mcid is not None for s in pc.spans) or any(im.mcid is not None for im in pc.images)


def _has_content(pc):
    return any(s.art is None and s.text.strip() for s in pc.spans) or any(im.art is None for im in pc.images)


def _by_page(blocks, extra):
    """Merge the blocks of untagged pages into the tagged ones (both in page order)."""
    if not extra:
        return blocks
    out, i = [], 0
    for b in blocks:
        while i < len(extra) and extra[i].page0 < b.page0:
            out.append(extra[i])
            i += 1
        out.append(b)
    return out + extra[i:]


def build_document(pdf, pcs, pages):
    """Tagged PDF -> Document. pcs: interpreted pages (content.Interpreter)."""
    out = Document()
    tree = _tree_pages(pdf, pages)
    for i, pc in enumerate(pcs):
        if tree is not None and i not in tree:
            for o in pc.spans + pc.images:
                o.mcid = None
    body = [s for pc in pcs for s in pc.spans if s.art is None and s.text.strip()]
    if body:
        weight = lambda sp: max(1, len(sp.text) // 8)
        sizes = collections.Counter(round(s.size * 2) / 2 for s in body for _ in range(weight(s)))
        fams = collections.Counter(s.font.family for s in body for _ in range(weight(s)))
        out.normal = Fmt(fams.most_common(1)[0][0], sizes.most_common(1)[0][0], False, False, None, False, None)
    # pages without any tags (scans or other documents merged into a tagged PDF) are invisible to
    # the structure tree: they are converted from their layout, as an untagged PDF would be --
    # lines repeated on most of them become header and footer, and the pages are converted before
    # the tagged converter claims picture overlays on every page
    plain = sorted(i for i, pc in enumerate(pcs) if not _has_tags(pc) and _has_content(pc))
    bands = dict(zip(plain, _repeated_hf([pcs[i] for i in plain], [pages[i] for i in plain], written=False))) if plain else {}
    hf = _sections(out, pcs, pages)
    out.hf_bands = [bands.get(i, (0.0, pg.height)) for i, pg in enumerate(pages)]
    extra = UntaggedConverter(pdf, out, pcs).convert(only=set(plain)) if plain else []
    conv = TaggedConverter(pdf, out, pcs, pages)
    out.columns = _columns(out, pcs, lambda i, s: (i, s.mcid) in conv.cell_mcids)
    _column_margins(out)
    fill_headers(conv, out, hf, len(pages), _hf_blocks)
    out.blocks = _by_page(conv.convert(), extra)
    _spacing(out)
    out.tagged = True
    info = pdf.r(pdf.trailer, "Info", {}) or {}  # document information dictionary (§14.3.3)
    out.title = _pdf_text(info.get("Title")) if isinstance(info.get("Title"), bytes) else ""
    out.author = _pdf_text(info.get("Author")) if isinstance(info.get("Author"), bytes) else ""
    return out


class _PageHF:
    __slots__ = ("h", "f", "hi", "fi", "hsig", "fsig", "shown", "total")


def _sections(out, pcs, pages):
    """Split pages into DOCX sections wherever page size, header text or page
    numbering (restart, e.g. 'Page 1 of 20' per part) changes."""
    n = len(pcs)

    def norm(spans):
        return re.sub(r"\d+", "#", re.sub(r"\s+", " ", "".join(s.text for s in spans))).strip()

    info = []
    for pi, (pc, pg) in enumerate(zip(pcs, pages)):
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
            if z:
                getattr(x, z + ("" if hasattr(o, "text") else "i")).append(o)
        x.hsig, x.fsig = norm(x.h), norm(x.f)
        info.append(x)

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
        if all(pcs[i].drawing for i in range(st, en + 1)):
            sec.margins = (0.0,) * 4   # the drawing fills its sheet
        elif len(body) > 20:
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


def _blank_line_groups(spans, imgs=()):
    """A paragraph's spans -> groups of lines: a new group starts at a blank line (a gap of a line
    or more, or a line of nothing but spaces) or where a picture sits between two lines."""
    lines = _lines(spans)
    if len(lines) < 2:
        return [spans]
    groups, blank, prev = [[]], False, None
    for ln in lines:
        if not any(s.text.strip() for s in ln):   # a typed blank line: only marks the break (its
            blank = blank or prev is not None      # height then shows as space before the next group)
            continue
        if prev is not None and ln[0].page == prev[0].page:   # a page break is no gap
            bottom, top = max(s.bottom for s in prev), min(s.top for s in ln)
            between = any(im.page == ln[0].page and im.y0 >= bottom - 2 and im.y1 <= top + 2 for im in imgs)
            if blank or top - bottom > max(s.size for s in ln) or between:
                groups.append([])
        groups[-1] += ln
        prev, blank = ln, False
    return [g for g in groups if g]
