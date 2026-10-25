"""Layout helpers shared, unchanged, by the tagged and untagged converters."""
import collections
import re

from ..model import Document, Fmt, Para, Run, image_data

BULLET_CHARS = set("•▪▫■□●○◦❖➢✓✔∙·⁃-–—o➤►→♦◆*")


def _fmt(span, underline=False, vert=None):
    f = span.font
    return Fmt(f.family, round(span.size * 2) / 2, f.bold, f.italic,
               span.color if span.color and span.color != "000000" else None, underline, vert)


def _lines(spans):
    """Content-ordered spans -> visual lines (list of span lists). A span is compared with the
    line's main baseline (its largest span), so a raised 'th' or a footnote mark neither starts a
    line of its own nor cuts the rest of the line off."""
    lines = []
    for s in spans:
        if lines and (s.angle or lines[-1][-1].angle):
            # sideways text never joins a horizontal line; its pieces join along their column
            last = lines[-1][-1]
            if s.angle == last.angle and s.page == last.page and abs(s.x0 - last.x0) < 0.5 * s.size \
                    and s.box[1] - last.box[3] < s.size and last.box[1] - s.box[3] < s.size:
                lines[-1].append(s)
            else:
                lines.append([s])
            continue
        if lines:
            last = lines[-1][-1]
            base = max(lines[-1], key=lambda t: t.size)
            small = s.size < 0.85 * base.size  # superscript/subscript size
            tol = 0.6 * base.size if small else max(2.0, 0.45 * min(s.size, base.size))
            if s.page == last.page and abs(s.y - base.y) <= tol and s.x0 >= last.x0 - 2:
                lines[-1].append(s)
                continue
        lines.append([s])
    return lines


class Builder:
    """Shared base of both converters: spans -> runs/paragraphs, overlay groups, images.
    Subclasses provide _geometry() and _is_underlined(), which are tuned per converter."""

    def __init__(self, doc_pdf, out: Document, page_contents):
        self.pdf = doc_pdf
        self.out = out
        self.pc = page_contents
        self._ul = {}
        self.regions = {}   # id(image placement) -> overlay region drawn on top of it
        self.stacked = {}   # id(image placement) -> pictures drawn on top of it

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
                if prev_s is not None and s.angle:   # next piece down/up the same sideways line
                    gap = s.box[1] - prev_s.box[3] if s.angle == 90 else prev_s.box[1] - s.box[3]
                    if gap > 0.2 * s.size and not prev_s.text[-1:].isspace() and not s.text[:1].isspace():
                        add(" ", fmt)
                elif prev_s is not None:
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
        ink = [s for s in all_spans if s.text.strip()]
        if ink and all(s.angle == ink[0].angle for s in ink) and ink[0].angle in (90, 270):
            p.vert = "tbRl" if ink[0].angle == 90 else "btLr"
            p.vbox = tuple(f(s.box[k] for s in ink) for k, f in enumerate((min, min, max, max)))
        if leader:  # table-of-contents line: right tab with dot leader at the right margin
            p.rtab = p.fw
            if p.align == "both":
                p.align = None
        return p

    def _stack_images(self, pc):
        """Pictures drawn over most of an earlier one at least as large (the layers of a
        mixed-raster scan, a logo on a photo) are taken out of pc.images and drawn with it.
        A picture an opaque one is drawn right over is hidden and dropped."""
        def opaque(im):
            d = im.stream.dict
            return not any(k in d for k in ("SMask", "Mask", "ImageMask", "IM"))

        keep, base_of, hidden = [], {}, set()
        for im in sorted(pc.images, key=lambda i: i.seq):
            area = (im.x1 - im.x0) * (im.y1 - im.y0)
            if opaque(im) and im.clip is None:
                for b in keep:
                    if im.x0 - 1 <= b.x0 and b.x1 <= im.x1 + 1 and im.y0 - 1 <= b.y0 and b.y1 <= im.y1 + 1:
                        hidden.add(id(b))
                        hidden.update(id(o) for o in self.stacked.pop(id(b), []))
                keep = [b for b in keep if id(b) not in hidden]
            for b in reversed(keep):
                if b.art is not None or im.art is not None or (b.x1 - b.x0) * (b.y1 - b.y0) < 0.95 * area:
                    continue
                w = min(im.x1, b.x1) - max(im.x0, b.x0)
                h = min(im.y1, b.y1) - max(im.y0, b.y0)
                if w > 0 and h > 0 and w * h >= 0.9 * area:
                    root = base_of.get(id(b), b)
                    base_of[id(im)] = root
                    self.stacked.setdefault(id(root), []).append(im)
                    break
            else:
                keep.append(im)
        pc.images = [im for im in pc.images if id(im) not in base_of and id(im) not in hidden]

    def _claim_overlays(self, pc):
        """Vector shapes and text drawn over a picture (callouts, arrows, highlight boxes)
        belong to the picture, not the text flow. Returns ids of claimed spans."""
        claimed = set()
        self._stack_images(pc)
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
            if not paths and not texts and id(im) not in self.stacked:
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
        layers = [(im, res, 0)] if res else []
        for ov in self.stacked.get(id(im), []):
            ov_res = image_data(self.pdf, ov.stream, ov.inline, ov.fill)
            if ov_res:
                layers.append((ov, ov_res, ov.seq))
        for pic, data, z in layers:
            vx0, vy0 = max(pic.x0, (pic.clip or (-1e9,) * 4)[0]), max(pic.y0, (pic.clip or (-1e9,) * 4)[1])
            vx1, vy1 = min(pic.x1, (pic.clip or (1e9,) * 4)[2]), min(pic.y1, (pic.clip or (1e9,) * 4)[3])
            if vx1 - vx0 < 1 or vy1 - vy0 < 1:
                continue
            fw, fh = pic.x1 - pic.x0, pic.y1 - pic.y0
            crop = ((vx0 - pic.x0) / fw, (vy0 - pic.y0) / fh, (pic.x1 - vx1) / fw, (pic.y1 - vy1) / fh)
            items.append(("img", vx0, vy0, vx1 - vx0, vy1 - vy0, z,
                          (data[0], data[1], crop if max(crop) > 0.005 else None, pic.orient)))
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
        sec = self.out.sec(page)
        body = sec.h - sec.margins[0] - sec.margins[2]
        if box[3] - box[1] > body:  # a full-page scan: placed on the page as drawn, not in the text area
            p.pinned = body
        p.top, p.bottom = box[1], box[3]
        p.x0, p.x1 = box[0], box[2]
        p.page0 = p.page1 = page
        return p


def _side_by_side(a, b):
    """Blocks on the same page that overlap vertically but not horizontally."""
    if a.x0 is None or b.x0 is None:
        return False
    a_bot = a.bottom if a.page1 == a.page0 else 1e9
    b_bot = b.bottom if b.page1 == b.page0 else 1e9
    return b.top < a_bot - 2 and a.top < b_bot - 2 and (b.x0 >= a.x1 - 2 or b.x1 <= a.x0 + 2)


def _inked(b):
    return not isinstance(b, Para) or b.float or b.group or b.rule or b.frames \
        or any(r.kind in ("img", "group") for r in b.runs) \
        or b.text().strip()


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
                # each PDF page starts a new page, so pages keep the PDF's content (a paragraph
                # running across the boundary is one block and is not split) -- except after a page
                # filled to its bottom: Word may need a line or two more there, and a forced break
                # would leave those lines alone on a page of their own. (Empty spacer lines at the
                # page's end don't count as content.)
                ref = last_ink if last_ink is not None and last_ink.page1 == prev.page1 else prev
                ps = out.sec(ref.page1)
                if ps.h - ps.margins[2] - ref.bottom > 24:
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
