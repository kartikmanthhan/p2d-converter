"""Layout helpers shared, unchanged, by the tagged and untagged converters."""
import bisect
import collections
import math
import re

from ..model import Document, Fmt, Para, Run, Table, image_data

BULLET_CHARS = set("•▪▫■□●○◦❖➢✓✔∙·⁃-–—o➤►→♦◆*")


def _fmt(span, underline=False, vert=None):
    f = span.font
    return Fmt(f.family, round(span.size * 2) / 2, f.bold, f.italic,
               span.color if span.color and span.color != "000000" else None, underline, vert, mark=span.mark)


def _lines(spans):
    """Content-ordered spans -> visual lines (list of span lists). A span is compared with the
    line's main baseline (its largest span), so a raised 'th' or a footnote mark neither starts a
    line of its own nor cuts the rest of the line off."""
    lines = []
    for s in spans:
        if lines and (s.angle or lines[-1][-1].angle):
            # sideways text never joins a horizontal line; its pieces join along their column
            last = lines[-1][-1]
            if s.angle == last.angle and s.page == last.page and (
                    (s.angle in (90, 270) and abs(s.x0 - last.x0) < 0.5 * s.size
                     and s.box[1] - last.box[3] < s.size and last.box[1] - s.box[3] < s.size)
                    or (s.angle not in (90, 270) and _along_gap(last, s) < 1.5 * s.size)):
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
        self._vlines = {}   # page -> vertical rules (x, y0, y1)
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

    def _line_between(self, a, b):
        """A vertical line drawn between two spans of a line: they sit in different columns."""
        if a.page != b.page or b.x0 - a.x1 < 1:
            return False
        y = a.y - 0.3 * a.size
        return any(a.x1 - 1 <= x <= b.x0 + 1 and y0 <= y <= y1 for x, y0, y1 in self._vrules(a.page))

    def _vrules(self, page):
        """Vertical lines drawn on a page: (x, y0, y1)."""
        vs = self._vlines.get(page)
        if vs is None:
            vs = self._vlines[page] = [((x0 + x1) / 2, y0, y1) for x0, y0, x1, y1, _, _ in self.pc[page].rects
                                       if x1 - x0 <= 2.5 and y1 - y0 > 4]
        return vs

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
            ink_end, blanks, blank_chars = None, 0, 0
            line_start = len(runs)
            for s in line:
                vert = None
                if s.size < base_size * 0.85:
                    if s.y < base_y - 0.15 * base_size:
                        vert = "superscript"
                    elif s.y > base_y + 0.1 * base_size:
                        vert = "subscript"
                fmt = _fmt(s, self._is_underlined(s), vert)._replace(link=self._link(s))
                if prev_s is not None and s.angle:   # next piece along the same sideways/turned line
                    gap = (s.box[1] - prev_s.box[3] if s.angle == 90 else prev_s.box[1] - s.box[3]
                           if s.angle == 270 else _along_gap(prev_s, s))
                    if gap > 0.2 * s.size and not prev_s.text[-1:].isspace() and not s.text[:1].isspace():
                        add(" ", fmt)
                elif prev_s is not None and blanks and ink_end is not None and s.text.strip() and s.ix0 - ink_end > max(
                        4 * max(prev_s.space_w, 1.0), 12) + 1.5 * blank_chars * max(prev_s.space_w, 1.0):
                    while runs and runs[-1].kind == "t" and not runs[-1].text.strip():
                        runs.pop()
                    if runs and runs[-1].kind == "t":
                        runs[-1].text = runs[-1].text.rstrip()
                    tab_ends = [r.extra for r in runs[line_start:] if r.kind == "tab" and isinstance(r.extra, (int, float))]
                    runs.append(self._tab(s, max([ink_end] + tab_ends), base_y, fmt))
                elif prev_s is not None:
                    gap = s.x0 - prev_s.x1
                    sw = max(prev_s.space_w, 1.0)
                    if not prev_s.text[-1:].isspace() and not s.text[:1].isspace():
                        if gap > max(4 * sw, 12) or self._line_between(prev_s, s):
                            runs.append(self._tab(s, prev_s.ix1, base_y, fmt))
                        elif gap > max(0.3 * sw, 0.8):
                            add(" ", fmt)
                    elif (gap > max(3 * sw, 10) or self._line_between(prev_s, s)) and (
                            s.text.strip() or self._ruled(s.page, prev_s.x1, s.x0, base_y, s.size)):
                        runs.append(self._tab(s, prev_s.ix1 if prev_s.text.strip() else prev_s.x0, base_y, fmt))
                add(s.text, fmt)
                prev_s = s
                if s.text.strip():   # where the visible text ends, and the blank pieces after it
                    ink_end, blanks, blank_chars = s.ix1, 0, len(s.text) - len(s.text.rstrip())
                else:
                    blanks, blank_chars = blanks + 1, blank_chars + len(s.text)
            end = self._trailing_rule(prev_s, ink_end, base_y) if prev_s is not None and not prev_s.angle else None
            reached = end is not None and any(
                r.kind == "tab" and isinstance(r.extra, (int, float)) and r.extra >= end - 2 for r in runs[line_start:])
            if end and not reached and runs and runs[-1].kind == "t":
                # 'Place: ______' -- a fill-in line drawn after the line's last words
                fmt = runs[-1].fmt
                runs[-1].text = runs[-1].text.rstrip()
                runs.append(Run(kind="tab", extra=end, fmt=fmt._replace(underline=True, link=None, vert=None)))
        return runs

    def _trailing_rule(self, s, ink_end, base_y):
        """Right end of a thin rule drawn from just after the line's last text, or None."""
        if ink_end is None:
            return None
        rules, ys = self._underlines(s.page)
        lo = bisect.bisect_left(ys, base_y - 0.1 * s.size)
        hi = bisect.bisect_right(ys, base_y + 0.36 * s.size)
        ends = [x1 for y, x0, x1 in rules[lo:hi]
                if ink_end - 2 <= x0 <= ink_end + 2 * s.size and x1 - x0 >= 3 * s.size
                and y <= base_y + 0.18 * s.size]
        return max(ends) if ends else None

    def _tab(self, s, gap_start, base_y, fmt):
        """A tab up to span s; underlined when a thin rule is drawn under the gap it spans, as
        Word prints an underlined tab or run of spaces (the blanks of a form to fill in)."""
        underlined = self._ruled(s.page, gap_start, s.ix0, base_y, s.size)
        return Run(kind="tab", extra=s.ix0,
                   fmt=fmt._replace(underline=True, link=None, vert=None) if underlined else None)

    def _ruled(self, page, x0, x1, base_y, size):
        """A thin rule is drawn under most of x0..x1 just below the baseline (rules further down
        only count when they hug the gap, not a table border under the row)."""
        rules, ys = self._underlines(page)
        lo = bisect.bisect_left(ys, base_y - 0.1 * size)
        hi = bisect.bisect_right(ys, base_y + 0.36 * size)
        width = x1 - x0
        covered = sum(max(0.0, min(rx1, x1) - max(rx0, x0)) for y, rx0, rx1 in rules[lo:hi]
                      if y <= base_y + 0.18 * size or rx1 - rx0 <= width + 4 * size)
        return width > 0 and covered >= 0.6 * width

    def _inked(self, s):
        """Visible text, or a blank drawn underlined (the start of a form's fill-in line)."""
        return bool(s.text.strip()) or self._ruled(s.page, s.x0, s.x1, s.y, s.size)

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
        if ink and all(s.angle == ink[0].angle for s in ink) and ink[0].angle:
            p.vbox = tuple(f(s.box[k] for s in ink) for k, f in enumerate((min, min, max, max)))
            if ink[0].angle in (90, 270):
                p.vert = "tbRl" if ink[0].angle == 90 else "btLr"
            elif all(s.base for s in ink):   # turned to another angle: a text box turned the same way
                t = math.radians(ink[0].angle)
                ux, uy = math.cos(t), math.sin(t)
                along = [x * ux + y * uy for s in ink for x, y in (s.base[:2], s.base[2:])]
                x0, y0 = ink[0].base[:2]
                lo, hi = min(along), max(along)
                size = max(s.size for s in ink)
                # the line's middle along its baseline, lifted to the middle of the text's height
                mx = x0 + ((lo + hi) / 2 - (x0 * ux + y0 * uy)) * ux + 0.275 * size * uy
                my = y0 + ((lo + hi) / 2 - (x0 * ux + y0 * uy)) * uy - 0.275 * size * ux
                p.rot, p.rbox = ink[0].angle, (mx, my, hi - lo + 0.3 * size, 1.25 * size)
        if leader:  # table-of-contents line: right tab with dot leader at the right margin
            p.rtab = p.fw
            if p.align == "both":
                p.align = None
        return p

    def _stack_images(self, pc):
        """Pictures drawn over most of an earlier one at least as large (the layers of a
        mixed-raster scan, a logo on a photo) are taken out of pc.images and drawn with it.
        A picture an opaque one is drawn right over is hidden and dropped. Scans stored as a stack
        of strips (bands of the same width, each starting where the one before ends) are drawn
        as one picture too: the first strip carries the others."""
        def opaque(im):
            d = im.stream.dict
            return not any(k in d for k in ("SMask", "Mask", "ImageMask", "IM"))

        strip_of, prev = {}, None
        for im in sorted(pc.images, key=lambda i: i.seq):
            if (prev is not None and im.art is None and prev.art is None and im.x1 - im.x0 > 50
                    and min(im.x1, prev.x1) - max(im.x0, prev.x0) >= 0.9 * max(im.x1 - im.x0, prev.x1 - prev.x0)
                    and (abs(im.y0 - prev.y1) < 1.5 or abs(im.y1 - prev.y0) < 1.5)):
                root = strip_of.get(id(prev), prev)
                strip_of[id(im)] = root
                self.stacked.setdefault(id(root), []).append(im)
            prev = im

        keep, base_of, hidden = [], dict(strip_of), set()
        for im in sorted((i for i in pc.images if id(i) not in strip_of), key=lambda i: i.seq):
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
                    # the strips it carries go along with it
                    self.stacked[id(root)] += self.stacked.pop(id(im), [])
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
            for o in self.stacked.get(id(im), []):  # strips below or above it
                x0, y0, x1, y1 = min(x0, o.x0), min(y0, o.y0), max(x1, o.x1), max(y1, o.y1)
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
            orient = pic.orient
            if len(orient) > 2:   # tilted: crop in the picture's own coordinates
                tilt = _tilted(pic, crop)
                if tilt is None:
                    continue
                (vx0, vy0, vx1, vy1), crop, orient = tilt
                crop = crop or (0, 0, 0, 0)
            items.append(("img", vx0, vy0, vx1 - vx0, vy1 - vy0, z,
                          (data[0], data[1], crop if max(crop) > 0.005 else None, orient)))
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


def _along_gap(a, b):
    """Distance between two pieces of one turned line, along it (negative when they overlap)."""
    if not (a.base and b.base):
        return 0.0
    t = math.radians(a.angle)
    ux, uy = math.cos(t), math.sin(t)
    pa = sorted(x * ux + y * uy for x, y in (a.base[:2], a.base[2:]))
    pb = sorted(x * ux + y * uy for x, y in (b.base[:2], b.base[2:]))
    across = abs((b.base[0] - a.base[0]) * -uy + (b.base[1] - a.base[1]) * ux)
    if across > 0.6 * max(a.size, b.size):   # a different line of turned text
        return 1e9
    return max(pb[0] - pa[1], pa[0] - pb[1])


def _tilted(pic, crop):
    """A picture drawn at an angle other than a quarter turn: its clipping box (upright on the
    page) mapped into the picture's own coordinates. Returns (visible box on the page, crop of the
    source image, orient with the visible own size and the visible outline), or None when nothing
    of it shows. The crop is the box around the visible part; the outline (points 0..1 within that
    box) cuts the picture to the clip where it runs across it diagonally."""
    ang, flip, W, H = pic.orient
    if not pic.clip or max(crop) <= 0.005:
        return (pic.x0, pic.y0, pic.x1, pic.y1), None, pic.orient
    t = math.radians(ang)
    ux, uy, vx, vy = math.cos(t), math.sin(t), -math.sin(t), math.cos(t)   # picture x / y axes on the page
    cx, cy = (pic.x0 + pic.x1) / 2, (pic.y0 + pic.y1) / 2
    pts = []
    for x, y in ((pic.clip[0], pic.clip[1]), (pic.clip[2], pic.clip[1]), (pic.clip[0], pic.clip[3]), (pic.clip[2], pic.clip[3])):
        a = ((x - cx) * ux + (y - cy) * uy) / W + 0.5
        b = ((x - cx) * vx + (y - cy) * vy) / H + 0.5
        pts.append((1 - a if flip else a, b))
    poly = _clip_to_unit([pts[0], pts[1], pts[3], pts[2]])   # the clip's corners in order around it
    if len(poly) < 3:
        return None
    l, r = min(p[0] for p in poly), 1 - max(p[0] for p in poly)
    top, bot = min(p[1] for p in poly), 1 - max(p[1] for p in poly)
    if l + r >= 0.99 or top + bot >= 0.99:
        return None
    outline = [((a - l) / (1 - l - r), (b - top) / (1 - top - bot)) for a, b in poly]
    if all(min(abs(a - round(a)), abs(b - round(b))) < 0.01 for a, b in outline) and len(outline) == 4:
        outline = None   # the clip runs along the picture's edges: the crop says it all
    w, h = W * (1 - l - r), H * (1 - top - bot)
    ac, bc = (l + 1 - r) / 2, (top + 1 - bot) / 2
    ac = 1 - ac if flip else ac
    mx, my = cx + (ac - 0.5) * W * ux + (bc - 0.5) * H * vx, cy + (ac - 0.5) * W * uy + (bc - 0.5) * H * vy
    ex = (w * abs(ux) + h * abs(uy)) / 2
    ey = (w * abs(uy) + h * abs(ux)) / 2
    return (mx - ex, my - ey, mx + ex, my + ey), (l, top, r, bot), (ang, flip, w, h, outline)


def _clip_to_unit(poly):
    """A polygon clipped to the unit square (Sutherland-Hodgman, one side at a time)."""
    for axis, bound, sign in ((0, 0.0, 1), (0, 1.0, -1), (1, 0.0, 1), (1, 1.0, -1)):
        inside = lambda pt: sign * (pt[axis] - bound) >= 0
        out = []
        for i, p in enumerate(poly):
            q = poly[i - 1]
            if inside(p) != inside(q):   # the edge q-p crosses this side: add the crossing point
                t = (bound - q[axis]) / (p[axis] - q[axis])
                out.append((q[0] + t * (p[0] - q[0]), q[1] + t * (p[1] - q[1])))
            if inside(p):
                out.append(p)
        poly = out
    return poly

def _columns(out, pcs, skip=lambda page, span: False):
    """Pages set in two columns (a newspaper-style Word section) -> {page: (left column's left
    and right edge, right column's left and right edge)}. A page counts when a gap no line crosses
    runs down the middle of its text (a title may cross it, table lines may not) with eight or more long lines on each side; pages next to
    those whose text keeps clear of the same gap (a column that ends early) count too."""
    def page_spans(i):
        notes = _notes_top(out, pcs[i], i)   # footnotes may run across both columns
        return [s for s in pcs[i].spans if s.art is None and s.angle == 0 and s.text.strip() and not skip(i, s)
                and s.y < notes]

    def lines(sp, g):
        out = collections.defaultdict(list)
        for s in sp:
            if s.ix1 <= g or s.ix0 >= g:
                out[(s.ix0 >= g, round(s.y))].append(s)
        return out

    def ruled(i, g):   # table lines drawn across the gap (whole or cell by cell): a grid, not two columns of text
        ends = collections.defaultdict(set)
        for x0, y0, x1, y1, _, _ in pcs[i].rects:
            if y1 - y0 <= 2.5 and x1 - x0 > 8:
                if x0 < g - 4 and x1 > g - 8:
                    ends[round(y0)].add("left")
                if x1 > g + 4 and x0 < g + 8:
                    ends[round(y0)].add("right")
        return sum(1 for v in ends.values() if len(v) == 2) >= 3

    def long_lines(sp, g, fl, fr):
        long = [0, 0]
        for (right, _), ln in lines(sp, g).items():
            if max(s.ix1 for s in ln) - min(s.ix0 for s in ln) >= 0.5 * ((fr - g) if right else (g - fl)):
                long[right] += 1
        return long

    strong = {}
    for i in range(len(pcs)):
        sp = page_spans(i)
        if len(sp) < 20:
            continue
        fl, fr = out.frame(i)
        lo, hi = int(fl + 0.3 * (fr - fl)), int(fl + 0.7 * (fr - fl))
        crossing = [0] * (hi - lo)
        for s in sp:
            for x in range(max(lo, int(s.ix0) + 1), min(hi, int(s.ix1))):
                crossing[x - lo] += 1
        runs = []   # stretches of x no text crosses but a title or two running across both columns
        for x in range(lo, hi):
            if crossing[x - lo] <= 3:
                if runs and x == runs[-1][1] + 1:
                    runs[-1][1] = x
                else:
                    runs.append([x, x])
        # the leftmost with long lines on both sides: a gap further right lies inside the right
        # column, between its labels ("Rule 3") and their text
        for a, b in runs:
            g = (a + b + 1) / 2
            if b - a >= 2 and min(long_lines(sp, g, fl, fr)) >= 8 and not ruled(i, g):
                ends = collections.Counter(round(max(s.ix1 for s in ln)) for (right, _), ln in lines(sp, g).items() if not right)
                r1 = max(e for e, n in ends.items() if n >= ends.most_common(1)[0][1] / 2)   # justified lines end together
                strong[i] = (r1, min(s.ix0 for s in sp if s.ix0 >= g), min(s.ix0 for s in sp if s.ix1 <= g))
                break
    # pages whose left columns end together (within 3pt) share one layout, so one Word section:
    # its widest left column and the right column's earliest start
    layout, group = {}, []
    for i in sorted(strong, key=lambda i: strong[i][0]) + [None]:
        if group and (i is None or strong[i][0] - strong[group[-1]][0] > 3):
            r1 = max(strong[k][0] for k in group)
            l2 = max(r1, min(strong[k][1] for k in group))
            # the left column starts at its side labels ("Rule 7"), which may hang into the page margin:
            # Word keeps a hanging label from going left of a column
            l1 = _percentile([strong[k][2] for k in group], 0.5)
            layout.update((k, (l1, r1, l2)) for k in group)
            group = []
        group.append(i)
    cols = {i: (min(out.frame(i)[0], layout[i][0]),) + layout[i][1:] + (out.frame(i)[1],) for i in strong}

    def fits(i, c):
        g = (c[1] + c[2]) / 2
        lines = {}
        for s in page_spans(i):
            lines.setdefault(round(s.y), set()).add(s.ix1 <= g or (s.ix0 < g and None))
        cross = sum(1 for v in lines.values() if None in v)
        return cross <= 3 and len(lines) >= max(5, 4 * cross) and not ruled(i, g)

    for order in (range(len(pcs)), range(len(pcs) - 1, -1, -1)):   # spread to neighbours, both ways
        for i in order:
            near = cols.get(i - 1) or cols.get(i + 1)
            if i not in cols and near and fits(i, near):
                cols[i] = near
    return dict(sorted(cols.items()))


def _notes_top(out, pc, page):
    """Top of the page's footnotes: their separator, a short rule from the left margin low on the
    page (or a y below the page)."""
    fl, H = out.frame(page)[0], out.sec(page).h
    return min((y0 for x0, y0, x1, y1, _, _ in pc.rects
                if y1 - y0 <= 1.5 and 60 <= x1 - x0 <= 200 and abs(x0 - fl) < 10 and y0 > H / 2), default=1e9)


def _side_by_side(a, b):
    """Blocks on the same page that overlap vertically but not horizontally."""
    if a.x0 is None or b.x0 is None:
        return False
    a_bot = a.bottom if a.page1 == a.page0 else 1e9
    b_bot = b.bottom if b.page1 == b.page0 else 1e9
    return b.top < a_bot - 2 and a.top < b_bot - 2 and (b.x0 >= a.x1 - 2 or b.x1 <= a.x0 + 2)


def _column_margins(out):
    """Side labels ("Rule 7") may hang into the PDF's margin, but Word keeps text inside a
    column: a section with two-column pages gets its text area from their left edge."""
    for si, sec in enumerate(out.sections):
        lefts = [c[0] for i, c in out.columns.items() if out.page_section[i] == si]
        if lefts:
            x = min(lefts)
            sec.margins = sec.margins[:3] + (x,)
            out.columns.update((i, (x,) + c[1:]) for i, c in out.columns.items() if out.page_section[i] == si)


def _column_order(bl, cols):
    """A two-column page: left column down, then right column down, between the blocks that
    run across both (a chapter title). Blocks inside a column get its frame and `cols`, so they
    go into a two-column Word section; blank lines go with the block before them."""
    g = (cols[1] + cols[2]) / 2
    side, last = {}, 0
    for b in bl:
        if not _inked(b) or b.float or b.x0 is None or b.page1 != b.page0 and not isinstance(b, Table):
            side[id(b)] = last
        else:
            side[id(b)] = last = 0 if b.x1 <= g + 2 else 1 if b.x0 >= g - 2 else None
    tops = sorted(b.top for b in bl if side[id(b)] is None and _inked(b))
    for b in bl:
        s = side[id(b)]
        if s is None:
            continue
        b.cols = cols
        fl, fr = cols[2 * s], cols[2 * s + 1]
        if isinstance(b, Table):
            b.indent = max(0.0, b.indent + getattr(b, "page_left", fl) - fl)
            b.page_left = fl
        elif b.fl is not None and abs(b.fl - fl) > 1 and not b.vbox:   # re-base indents to the column
            b.left = max(0.0, b.left + b.fl - fl)
            b.tabs = [t + b.fl - fl for t in b.tabs if t + b.fl - fl > 0]
            b.fl, b.fw = fl, fr - fl
    bl = sorted(bl, key=lambda b: (bisect.bisect_right(tops, b.top), -1 if side[id(b)] is None else side[id(b)], b.top))
    for a, b in zip(bl, bl[1:]):   # blank lines never switch between one and two columns
        if not _inked(b):
            b.cols = a.cols
    return bl


def _lone_line(spans, pieces, line, frame_width):
    """A horizontal line (y, x0, x1) to keep on its own: wide, or a signature or fill-in line long
    enough to write on, drawn on a row with no text and not joined to other pieces (a border)."""
    y, x0, x1 = line
    if x1 - x0 >= 0.35 * frame_width:
        return True
    return x1 - x0 >= 36 and not any(
        s.text.strip() and s.y - s.size <= y <= s.y + 0.6 * s.size for s in spans) and not any(
        abs(py - y) < 1.5 and (abs(px1 - x0) < 2 or abs(px0 - x1) < 2) for py, px0, px1 in pieces)


def _inked(b):
    return not isinstance(b, Para) or b.float or b.group or b.rule or b.frames or b.blank \
        or any(r.kind in ("img", "group", "field") for r in b.runs) \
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
    while runs and (runs[0].kind == "tab" and not (runs[0].fmt and runs[0].fmt.underline)
                    or runs[0].kind == "t" and not runs[0].text.strip()):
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
    """Vertical whitespace between consecutive blocks -> space-before; page breaks only where
    the PDF page ended well before its bottom (a part ends there, the next starts on a new page)."""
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

    # a gap between blocks is kept up to an inch, as the text reflows around it; on a page of a few
    # lines (a title page) the lines keep their places down the page
    per_page = collections.Counter(b.page0 for b in out.blocks if _inked(b))
    prev = last_ink = None
    for k, b in enumerate(out.blocks):
        if prev is not None:
            if b.page0 == prev.page1:
                cap = 72.0 if per_page[b.page0] > 8 else 500.0
                if isinstance(b, Para) and isinstance(prev, Para) and b.y_first is not None \
                        and prev.y_last is not None:
                    b.before = max(0.0, min(b.y_first - prev.y_last - b.line, cap))
                else:
                    b.before = max(0.0, min(b.top - prev.bottom, cap))
            else:
                b.before = 0.0
                # the text flows on from one PDF page to the next, so a page Word fills differently
                # never leaves a half-empty page behind. A new page starts only where a part starts
                # afresh in the PDF: the page before ended with a quarter or more of it blank, or
                # the page opens with a title though two more lines would have fitted above it, or the
                # page goes from one column to two (or back).
                # (Empty spacer lines at the page's end don't count as content.)
                ref = last_ink if last_ink is not None and last_ink.page1 == prev.page1 else prev
                ps = out.sec(ref.page1)
                body = ps.h - ps.margins[0] - ps.margins[2]
                room = ps.h - ps.margins[2] - ref.bottom
                # (an empty spacer line opening the page stands for the title after it)
                head = next((x for x in out.blocks[k:k + 4] if _inked(x) and x.page0 == b.page0), b)
                if room > 0.25 * body or (room >= 24 and _title(head, out.normal.size)) \
                        or (b.page0 in out.columns) != (ref.page1 in out.columns):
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


_CLAUSE = re.compile(r"\(?[0-9A-Za-z]{1,5}[.)]")   # "28.0", "5.4.", "F.", "(iv)": a numbered clause


def _title(b, body_size):
    """A short bold (or larger) line that is not a numbered clause: "ANNEXURE-III", "List of
    Abbreviations", "PART-3" -- what a part opens with. In a larger font it may run longer
    ("Annexure 22: Format for Extension of Delivery Period/ Performance Notice")."""
    if not isinstance(b, Para):
        return False
    text = b.text().strip()
    runs = [r for r in b.runs if r.kind == "t" and r.text.strip()]
    if not runs or not text or _CLAUSE.match(text):
        return False
    big = all(r.fmt and (r.fmt.size or 0) > 1.15 * body_size for r in runs)
    if len(text) > (120 if big else 50) or len(text.split()) > (16 if big else 6):
        return False
    return big or all(r.fmt and r.fmt.bold for r in runs)


def _size(p):
    sizes = [r.fmt.size for r in p.runs if r.kind == "t" and r.fmt]
    return max(sizes) if sizes else 11.0
