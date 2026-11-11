"""Content stream interpreter (PDF32000 §8 graphics, §9.3-9.4 text, §14.6 marked content).

Produces, per page, positioned text spans (tagged with their MCID / artifact type),
image placements and painted rectangles/lines, all in top-left-origin points.

/Rotate is applied: coordinates are those of the page as displayed.

ponytail: shading and patterns are not modelled (a pattern fill is flagged), clipping is a bbox -- only what's needed for DOCX output."""
import math

from ..pdf import Lexer, Name, Op, Stream
from .fonts import Font
from .items import ImagePlacement, PageContent, PathItem, Span
from .matrix import IDENT, apply, mul


def _color(comps):
    vals = [float(c) for c in comps if isinstance(c, (int, float))]
    if len(vals) == 1:
        g = int(max(0, min(1, vals[0])) * 255)
        return "%02X%02X%02X" % (g, g, g)
    if len(vals) == 3:
        return "%02X%02X%02X" % tuple(int(max(0, min(1, v)) * 255) for v in vals)
    if len(vals) == 4:
        c, m, y, k = vals
        return "%02X%02X%02X" % tuple(int(255 * (1 - min(1, v + k))) for v in (c, m, y))
    return None


def _drop_overprints(spans):
    """"Fake bold": the same text drawn again a fraction of a point to the side. Keep the first copy."""
    seen = {}
    out = []
    for s in spans:
        key = (s.text, round(s.size, 1), s.mcid, s.art)
        tol = max(0.2, 0.12 * s.size)
        near = seen.setdefault(key, [])
        if any(abs(s.x0 - x) <= tol and abs(s.y - y) <= tol for x, y in near):
            continue
        near.append((s.x0, s.y))
        out.append(s)
    return out


def _dash(doc, arr, phase):
    """(lengths, phase) of a dash pattern, None for a solid line."""
    arr = [float(doc.resolve(v)) for v in arr] if isinstance(arr, list) else []
    return (tuple(arr), float(phase or 0)) if arr and any(arr) else None


class _GS:
    __slots__ = ("ctm", "fill", "fill_n", "stroke", "stroke_n", "lw", "font", "size", "tc", "tw", "tz", "tl", "ts", "tr", "clip",
                 "dash", "cap", "join", "ca", "CA", "multiply", "pattern")

    def __init__(self):
        self.ctm = IDENT
        self.clip = None   # clipping bbox in page points (x0, y0, x1, y1)
        self.fill, self.fill_n = "000000", 1
        self.stroke, self.stroke_n, self.lw = "000000", 1, 1.0
        self.font, self.size = None, 0.0
        self.tc = self.tw = 0.0
        self.tz, self.tl, self.ts, self.tr = 1.0, 0.0, 0.0, 0
        self.dash, self.cap, self.join, self.ca, self.CA = None, 0, 0, 1.0, 1.0
        self.multiply = False
        self.pattern = False   # fill colour space is a Pattern (hatch, gradient): its colour is not known

    def copy(self):
        g = _GS.__new__(_GS)
        for k in _GS.__slots__:
            setattr(g, k, getattr(self, k))
        return g


class Interpreter:
    def __init__(self, doc):
        self.doc = doc
        self._fonts = {}

    def font(self, ref_or_dict):
        key = ref_or_dict.num if hasattr(ref_or_dict, "num") else id(ref_or_dict)
        f = self._fonts.get(key)
        if f is None:
            d = self.doc.resolve(ref_or_dict)
            f = Font(self.doc, d if isinstance(d, dict) else {})
            self._fonts[key] = f
        return f

    def run_page(self, page, page_index):
        out = PageContent(page)
        self.page_index = page_index
        self.seq = 0
        # /Rotate turns the page clockwise for display: map user space onto the upright page
        x0, y0, x1, y1 = page.box
        base = {90: (0.0, -1.0, 1.0, 0.0, -y0, x1), 180: (-1.0, 0.0, 0.0, -1.0, x1, y1),
                270: (0.0, 1.0, -1.0, 0.0, y1, -x0)}.get(page.rotate)
        self.box = (0.0, 0.0, page.width, page.height) if base else page.box
        base = self.base = base or IDENT
        self.marks = self._highlights(page, base)
        self._run(page.contents(), page.resources, base, out, [], depth=0)
        # text placed wholly off the page is invisible (some generators leave the previous page's
        # content there) and would turn into stray paragraphs -- unless it carries on a line that
        # starts on the page (a long value running past the edge: its full text is kept)
        W, H = self.box[2] - self.box[0], self.box[3] - self.box[1]
        spans = _drop_overprints(out.spans)
        on = lambda s: s.x1 > 0 and s.x0 < W and -s.size < s.y < H + s.size
        lines = {round(s.y) for s in spans if on(s)}
        out.spans = [s for s in spans if on(s) or (round(s.y) in lines and -s.size < s.y < H + s.size and s.x1 > 0)]
        for a in self.doc.r(page.dict, "Annots", []) or []:
            a = self.doc.resolve(a)
            if not isinstance(a, dict) or self.doc.r(a, "Subtype") != "Link":
                continue
            act = self.doc.r(a, "A", {}) or {}
            uri = self.doc.r(act, "URI")
            rect = self.doc.r(a, "Rect")
            if isinstance(uri, bytes) and isinstance(rect, list) and len(rect) == 4:
                x0, y0, x1, y1 = (float(self.doc.resolve(v) or 0) for v in rect)
                (ax, ay), (bx, by) = self._page_pt(*apply(base, x0, y0)), self._page_pt(*apply(base, x1, y1))
                out.links.append((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by),
                                  uri.decode("utf-8", "replace").strip()))
        return out

    def _cs_ncomp(self, res, name):
        if name in ("DeviceGray", "CalGray", "G"):
            return 1
        if name in ("DeviceRGB", "CalRGB", "RGB", "Lab"):
            return 3
        if name in ("DeviceCMYK", "CMYK"):
            return 4
        cs = self.doc.r(self.doc.r(res, "ColorSpace", {}), name)
        if isinstance(cs, list) and cs:
            kind = self.doc.resolve(cs[0])
            if kind == "ICCBased" and len(cs) > 1:
                return self.doc.r(self.doc.resolve(cs[1]), "N", 3)
            if kind in ("CalRGB", "Lab"):
                return 3
            if kind == "CalGray":
                return 1
        return 0  # Separation / Pattern / Indexed: colour not tracked

    def _is_pattern(self, res, name):
        cs = name if name == "Pattern" else self.doc.r(self.doc.r(res, "ColorSpace", {}), name)
        return cs == "Pattern" or (isinstance(cs, list) and bool(cs) and self.doc.resolve(cs[0]) == "Pattern")

    def _next(self):
        self.seq += 1
        return self.seq

    def _highlights(self, page, base):
        """Highlight and underline annotations: (x0, y0, x1, y1, kind, hex colour) per marked line,
        in page points; kind 0 shades the text, 1 underlines it."""
        marks = []
        for a in self.doc.r(page.dict, "Annots", []) or []:
            a = self.doc.resolve(a)
            sub = self.doc.r(a, "Subtype") if isinstance(a, dict) else None
            if sub not in ("Highlight", "Underline"):
                continue
            kind = sub == "Underline"
            c = [float(self.doc.resolve(v) or 0) for v in self.doc.r(a, "C", []) or []]
            q = [float(self.doc.resolve(v) or 0) for v in self.doc.r(a, "QuadPoints", []) or self.doc.r(a, "Rect", []) or []]
            if len(c) != 3:
                continue
            if len(q) == 4:   # no QuadPoints: the Rect's corners
                quads = [[(q[0], q[1]), (q[2], q[3])]]
            else:
                quads = [[(q[i + k], q[i + k + 1]) for k in range(0, 8, 2)] for i in range(0, len(q) - 7, 8)]
            for pts in quads:
                pts = [self._page_pt(*apply(base, x, y)) for x, y in pts]
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                marks.append((min(xs), min(ys), max(xs), max(ys), kind, "%02X%02X%02X" % tuple(round(255 * v) for v in c)))
        return marks

    def _page_pt(self, x, y):
        return x - self.box[0], self.box[3] - y

    def _run(self, data, res, base_ctm, out, mc_stack, depth, base_clip=None, base_gs=None):
        doc = self.doc
        lx = Lexer(data)
        gs = base_gs.copy() if base_gs else _GS()   # a form XObject inherits the caller's state (§8.10.1)
        gs.ctm = base_ctm
        gs.clip = base_clip
        gstack = []
        tm = tlm = IDENT
        ops = []
        path = []        # list of subpaths, each a list of (x, y) in user space
        segs = []        # the same path with curve detail, user space
        clip_pending = False
        fonts_res = doc.r(res, "Font", {}) or {}

        def cur_mc():
            mcid, art = None, None
            for tag, props in reversed(mc_stack):
                if tag == "Artifact" and art is None:
                    art = (props.get("Subtype") or props.get("Type") or "Artifact") if isinstance(props, dict) else "Artifact"
                    break
                if mcid is None and isinstance(props, dict) and isinstance(props.get("MCID"), int):
                    mcid = props["MCID"]
                    break
            return mcid, art

        def show(items):
            """items: list of bytes / numbers (TJ array semantics).

            A kern before the first glyph moves where the span starts, and a kern of 1 em or more
            ends the span and starts a new one after the gap: pdfTeX places tabular columns and
            \\hfill-aligned text (dates flush right) with such kerns instead of separate Td moves.
            """
            nonlocal tm
            f = gs.font
            if f is None:
                return
            fs, th = gs.size, gs.tz
            space_w = (f.widths.get(32, f.dw) if not f.cid else f.dw) * f.matrix_scale * fs
            text = []
            adv = 0.0  # text-space units along the baseline, from the start of the current span
            # only for upright left-to-right text: rotated text keeps one span with the kerns inside
            m = mul(tm, gs.ctm)
            upright = abs(m[1]) < 1e-6 and abs(m[2]) < 1e-6 and m[0] > 0 and m[3] > 0
            glyphs = not upright
            mark = None   # (shade, underline colour) of the current span: a span ends where a mark does
            marks = self.marks if upright else ()

            def mark_at(a):
                x, y = self._page_pt(*apply(mul(tm, gs.ctm), a, 0))
                m = [None, None]
                for x0, y0, x1, y1, k, c in marks:
                    if x0 <= x <= x1 and y0 <= y - 2 <= y1:
                        m[k] = c
                return tuple(m) if any(m) else None

            def emit():
                s = "".join(text)
                if not s or gs.tr == 7:
                    return
                trm0 = mul((fs * th, 0, 0, fs, 0, gs.ts), mul(tm, gs.ctm))
                trm1 = mul((fs * th, 0, 0, fs, 0, gs.ts), mul(mul((1, 0, 0, 1, adv, 0), tm), gs.ctm))
                x_start, y_start = apply(trm0, 0, 0)
                x_end, _ = apply(trm1, 0, 0)
                vscale = (trm0[2] ** 2 + trm0[3] ** 2) ** 0.5
                px0, py = self._page_pt(min(x_start, x_end), y_start)
                px1, _ = self._page_pt(max(x_start, x_end), y_start)
                mcid, art = cur_mc()
                angle, box, base = 0, None, None
                if not upright:   # which way the baseline runs on the page (page y grows down)
                    (sx, sy), (ex, ey), (ux, uy) = (self._page_pt(*apply(trm0, *pt)) for pt in ((0, 0), (1, 0), (0, 1)))
                    a = math.degrees(math.atan2(ey - sy, ex - sx)) % 360
                    q = round(a / 90) % 4 * 90
                    off = abs((a - q + 180) % 360 - 180)
                    if (q in (90, 270) and off < 5) or abs((a + 180) % 360 - 180) >= 3:
                        # sideways (a quarter turn) or turned to any other angle (not just a scan's skew)
                        angle = q if q in (90, 270) and off < 5 else round(a) % 360
                        ux, uy = ux - sx, uy - sy   # one em "up" from the baseline
                        (tx, ty) = self._page_pt(*apply(trm1, 0, 0))
                        xs = [sx + 0.8 * ux, sx - 0.25 * ux, tx + 0.8 * ux, tx - 0.25 * ux]
                        ys = [sy + 0.8 * uy, sy - 0.25 * uy, ty + 0.8 * uy, ty - 0.25 * uy]
                        box = (min(xs), min(ys), max(xs), max(ys))
                        base = (sx, sy, tx, ty)
                        # as a line: its column across, its middle as the baseline position
                        px0, px1, py = box[0], box[2], (box[1] + box[3]) / 2 + 0.3 * vscale
                out.spans.append(Span(text=s, x0=px0, x1=px1, y=py, size=round(vscale, 2), font=f,
                                      color=gs.fill, mcid=mcid, art=art, page=self.page_index,
                                      space_w=space_w * (vscale / fs if fs else 1), seq=self._next(),
                                      angle=angle, box=box, base=base, mark=mark))

            for it in items:
                if isinstance(it, (int, float)):
                    d = -it / 1000.0 * fs * th
                    if not glyphs:
                        tm = mul((1, 0, 0, 1, d, 0), tm)
                    elif -it >= 1000 and upright:
                        emit()
                        tm = mul((1, 0, 0, 1, adv + d, 0), tm)
                        text, adv, glyphs = [], 0.0, False
                    else:
                        if -it > 180 and text and not text[-1].endswith(" "):
                            text.append(" ")
                        adv += d
                    continue
                if not isinstance(it, bytes):
                    continue
                for u, w0, is_sp in f.decode(it):
                    step = (w0 * fs + gs.tc + (gs.tw if is_sp else 0)) * th
                    if marks and mark_at(adv + step / 2) != mark:
                        if text:
                            emit()
                            tm = mul((1, 0, 0, 1, adv, 0), tm)
                            text, adv = [], 0.0
                        mark = mark_at(adv + step / 2)
                    glyphs = True
                    adv += step
                    if u:
                        text.append(u)
            emit()
            tm = mul((1, 0, 0, 1, adv, 0), tm)

        def apply_clip():
            nonlocal clip_pending
            if clip_pending and path:
                pts = [self._page_pt(*apply(gs.ctm, x, y)) for sp in path for x, y in sp]
                if pts:
                    box = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
                    if gs.clip:
                        box = (max(box[0], gs.clip[0]), max(box[1], gs.clip[1]),
                               min(box[2], gs.clip[2]), min(box[3], gs.clip[3]))
                    gs.clip = box
            clip_pending = False

        def paint(filled, stroked=False, evenodd=False):
            for sp in path:
                if not sp:
                    continue
                pts = [self._page_pt(*apply(gs.ctm, x, y)) for x, y in sp]
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                # a stroked-only path shows the stroke color (the fill color may be anything,
                # e.g. white left over from painting the page background)
                out.rects.append((min(xs), min(ys), max(xs), max(ys), gs.fill if filled else gs.stroke, filled))
            if not segs:
                return
            tsegs, xs, ys = [], [], []
            for sg in segs:
                if sg[0] == "h":
                    tsegs.append(sg)
                    continue
                pts = [self._page_pt(*apply(gs.ctm, sg[i], sg[i + 1])) for i in range(1, len(sg), 2)]
                tsegs.append((sg[0],) + tuple(v for p in pts for v in p))
                xs += [p[0] for p in pts]
                ys += [p[1] for p in pts]
            if xs:
                scale = abs(gs.ctm[0] * gs.ctm[3] - gs.ctm[1] * gs.ctm[2]) ** 0.5
                _, art = self._cur_mc(mc_stack)
                dash = (tuple(v * scale for v in gs.dash[0]), gs.dash[1] * scale) if gs.dash else None
                out.paths.append(PathItem(segs=tsegs, x0=min(xs), y0=min(ys), x1=max(xs), y1=max(ys),
                                          fill=gs.fill if filled else None, stroke=gs.stroke if stroked else None,
                                          lw=max(gs.lw * scale, 0.25), art=art, seq=self._next(), dash=dash,
                                          cap=gs.cap, join=gs.join, evenodd=evenodd, alpha=(gs.ca, gs.CA), clip=gs.clip,
                                          under=gs.multiply, pattern=filled and gs.pattern))

        while True:
            tok = lx.token()
            if tok is None:
                break
            if isinstance(tok, Op) and tok not in ("[", "<<", "true", "false", "null"):
                op = tok
            else:
                ops.append(lx.obj(tok))
                continue

            try:
                if op == "BT":
                    tm = tlm = IDENT
                elif op == "ET":
                    pass
                elif op == "Tj" or op == "TJ":
                    a = ops[-1] if ops else b""
                    show(a if isinstance(a, list) else [a])
                elif op == "'":
                    tlm = mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                    tm = tlm
                    show([ops[-1]])
                elif op == '"':
                    gs.tw, gs.tc = ops[-3], ops[-2]
                    tlm = mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                    tm = tlm
                    show([ops[-1]])
                elif op == "Td":
                    tlm = mul((1, 0, 0, 1, ops[-2], ops[-1]), tlm)
                    tm = tlm
                elif op == "TD":
                    gs.tl = -ops[-1]
                    tlm = mul((1, 0, 0, 1, ops[-2], ops[-1]), tlm)
                    tm = tlm
                elif op == "Tm":
                    tlm = tm = tuple(float(v) for v in ops[-6:])
                elif op == "T*":
                    tlm = mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                    tm = tlm
                elif op == "Tf":
                    gs.size = float(ops[-1])
                    fr = fonts_res.get(ops[-2]) if isinstance(fonts_res, dict) else None
                    gs.font = self.font(fr) if fr is not None else gs.font
                elif op == "Tc":
                    gs.tc = float(ops[-1])
                elif op == "Tw":
                    gs.tw = float(ops[-1])
                elif op == "Tz":
                    gs.tz = float(ops[-1]) / 100.0
                elif op == "TL":
                    gs.tl = float(ops[-1])
                elif op == "Ts":
                    gs.ts = float(ops[-1])
                elif op == "Tr":
                    gs.tr = int(ops[-1])
                elif op == "q":
                    gstack.append(gs.copy())
                elif op == "Q":
                    if gstack:
                        gs = gstack.pop()
                elif op == "cm":
                    gs.ctm = mul(tuple(float(v) for v in ops[-6:]), gs.ctm)
                elif op == "g":
                    gs.fill, gs.fill_n, gs.pattern = _color(ops[-1:]), 1, False
                elif op == "rg":
                    gs.fill, gs.fill_n, gs.pattern = _color(ops[-3:]), 3, False
                elif op == "k":
                    gs.fill, gs.fill_n, gs.pattern = _color(ops[-4:]), 4, False
                elif op == "cs":
                    gs.fill_n = self._cs_ncomp(res, ops[-1])
                    gs.fill = "000000"
                    gs.pattern = self._is_pattern(res, ops[-1])
                elif op in ("sc", "scn"):
                    nums = [v for v in ops if isinstance(v, (int, float))]
                    if gs.fill_n and len(nums) >= gs.fill_n:
                        gs.fill = _color(nums[-gs.fill_n:]) or gs.fill
                elif op == "re":
                    x, y, w, h = (float(v) for v in ops[-4:])
                    path.append([(x, y), (x + w, y), (x + w, y + h), (x, y + h)])
                    segs += [("m", x, y), ("l", x + w, y), ("l", x + w, y + h), ("l", x, y + h), ("h",)]
                elif op == "m":
                    path.append([(ops[-2], ops[-1])])
                    segs.append(("m", float(ops[-2]), float(ops[-1])))
                elif op in ("l", "c", "v", "y"):
                    if not path:
                        path.append([])
                    cur = path[-1][-1] if path[-1] else (ops[-2], ops[-1])
                    path[-1].append((ops[-2], ops[-1]))
                    n = [float(v) for v in ops[-{"l": 2, "c": 6, "v": 4, "y": 4}[op]:]]
                    if op == "l":
                        segs.append(("l",) + tuple(n))
                    elif op == "c":
                        segs.append(("c",) + tuple(n))
                    elif op == "v":
                        segs.append(("c", float(cur[0]), float(cur[1])) + tuple(n))
                    else:
                        segs.append(("c", n[0], n[1], n[2], n[3], n[2], n[3]))
                elif op == "h":
                    segs.append(("h",))
                elif op in ("f", "F", "f*", "B", "B*", "b", "b*"):
                    if op[0] == "b":
                        segs.append(("h",))
                    paint(True, op[0] in "Bb", op.endswith("*"))
                    apply_clip()
                    path, segs = [], []
                elif op in ("S", "s"):
                    if op == "s":
                        segs.append(("h",))
                    paint(False, True)
                    apply_clip()
                    path, segs = [], []
                elif op == "n":
                    apply_clip()
                    path, segs = [], []
                elif op == "w":
                    gs.lw = float(ops[-1])
                elif op == "d":
                    gs.dash = _dash(doc, ops[-2], ops[-1])
                elif op == "J":
                    gs.cap = int(ops[-1])
                elif op == "j":
                    gs.join = int(ops[-1])
                elif op == "gs":
                    ext = doc.r(doc.r(res, "ExtGState", {}), ops[-1], {})
                    if isinstance(ext, dict):
                        for k, v in ext.items():
                            v = doc.resolve(v)
                            if k == "LW":
                                gs.lw = float(v)
                            elif k == "LC":
                                gs.cap = int(v)
                            elif k == "LJ":
                                gs.join = int(v)
                            elif k == "D" and isinstance(v, list) and len(v) == 2:
                                gs.dash = _dash(doc, doc.resolve(v[0]), doc.resolve(v[1]))
                            elif k in ("ca", "CA"):
                                setattr(gs, k, float(v))
                            elif k == "BM":
                                gs.multiply = (v[0] if isinstance(v, list) and v else v) in ("Multiply", "Darken")
                elif op == "G":
                    gs.stroke, gs.stroke_n = _color(ops[-1:]), 1
                elif op == "RG":
                    gs.stroke, gs.stroke_n = _color(ops[-3:]), 3
                elif op == "K":
                    gs.stroke, gs.stroke_n = _color(ops[-4:]), 4
                elif op == "CS":
                    gs.stroke_n = self._cs_ncomp(res, ops[-1])
                    gs.stroke = "000000"
                elif op in ("SC", "SCN"):
                    nums = [v for v in ops if isinstance(v, (int, float))]
                    if gs.stroke_n and len(nums) >= gs.stroke_n:
                        gs.stroke = _color(nums[-gs.stroke_n:]) or gs.stroke
                elif op in ("W", "W*"):
                    clip_pending = True
                elif op == "Do":
                    self._do(ops[-1], res, gs, out, mc_stack, depth)
                elif op == "BI":
                    self._inline_image(lx, gs, out, mc_stack)
                elif op == "BMC":
                    mc_stack.append((ops[-1], None))
                elif op == "BDC":
                    props = ops[-1]
                    if isinstance(props, Name):
                        props = doc.r(doc.r(res, "Properties", {}), props, {})
                    mc_stack.append((ops[-2], props if isinstance(props, dict) else None))
                elif op == "EMC":
                    if mc_stack:
                        mc_stack.pop()
            except (IndexError, TypeError, ValueError, ZeroDivisionError):
                pass  # malformed operator operands: skip the operator, keep going
            ops = []

    def _cur_mc(self, mc_stack):
        for tag, props in reversed(mc_stack):
            if tag == "Artifact":
                return None, (props.get("Subtype") or props.get("Type") or "Artifact") if isinstance(props, dict) else "Artifact"
            if isinstance(props, dict) and isinstance(props.get("MCID"), int):
                return props["MCID"], None
        return None, None

    def _place(self, gs):
        pts = [self._page_pt(*apply(gs.ctm, x, y)) for x, y in ((0, 0), (1, 0), (0, 1), (1, 1))]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def _orient(self, gs):
        """How the picture is turned on the page: (clockwise turn in degrees, mirrored), plus the
        picture's own (width, height) in points when the turn is not a quarter turn."""
        (ox, oy), (rx, ry), (ux, uy) = [self._page_pt(*apply(gs.ctm, x, y)) for x, y in ((0, 0), (1, 0), (0, 1))]
        rx, ry, ux, uy = rx - ox, ry - oy, ux - ox, uy - oy
        flip = rx * uy - ry * ux > 0  # upright: x axis right, y axis up (page y grows down)
        if flip:
            rx, ry = -rx, -ry
        angle = math.degrees(math.atan2(ry, rx)) % 360
        rot = round(angle / 90) % 4 * 90
        if abs((angle - rot + 180) % 360 - 180) > 0.5:
            return round(angle, 2), flip, math.hypot(rx, ry), math.hypot(ux, uy)
        return rot, flip

    def _do(self, name, res, gs, out, mc_stack, depth):
        xo = self.doc.r(self.doc.r(res, "XObject", {}), name)
        if not isinstance(xo, Stream):
            return
        st = xo.get("Subtype")
        if st == "Image":
            x0, y0, x1, y1 = self._place(gs)
            mcid, art = self._cur_mc(mc_stack)
            thin = x1 - x0 < 2 or y1 - y0 < 2   # a sliver: one row of a picture printed row by row
            if thin and (x1 - x0 < 0.05 or y1 - y0 < 0.05 or self._orient(gs)[0]):
                return
            (out.tiles if thin else out.images).append(ImagePlacement(x0=x0, y0=y0, x1=x1, y1=y1, stream=xo, inline=False,
                                             mcid=mcid, art=art, page=self.page_index, clip=gs.clip,
                                             seq=self._next(), fill=gs.fill if xo.get("ImageMask") else None,
                                             orient=self._orient(gs)))
        elif st == "Form" and depth < 8:
            self._form(xo, res, mul(self._matrix(xo), gs.ctm), out, mc_stack, depth, gs.clip, gs)

    def _matrix(self, xo):
        m = self.doc.r(xo, "Matrix", list(IDENT)) or list(IDENT)
        return tuple(float(self.doc.resolve(v)) for v in m)

    def _form(self, xo, res, ctm, out, mc_stack, depth, clip, gs=None):
        sub_res = self.doc.r(xo, "Resources") or res
        self._run(self.doc.stream_data(xo), sub_res, ctm, out, list(mc_stack), depth + 1, clip, gs)

    def run_annots(self, page, out):
        """Paint the visible annotation appearances (markups: clouds, boxes, ink, stamps, notes)
        on top of the page just run into `out` (§12.5.5). Used for drawing sheets, whose
        reviewer markups are part of what the sheet says."""
        base, r = self.base, self.doc.r   # the page was just run: its display matrix
        for a in r(page.dict, "Annots", []) or []:
            a = self.doc.resolve(a)
            if not isinstance(a, dict) or r(a, "Subtype") in ("Link", "Popup", "Widget") or int(r(a, "F", 0) or 0) & 34:
                continue
            ap = r(r(a, "AP", {}) or {}, "N")
            if isinstance(ap, dict) and not isinstance(ap, Stream):
                ap = r(ap, r(a, "AS"))
            rect = [float(self.doc.resolve(v) or 0) for v in r(a, "Rect", []) or []]
            bbox = [float(self.doc.resolve(v) or 0) for v in r(ap, "BBox", []) or []] if isinstance(ap, Stream) else []
            if len(rect) != 4 or len(bbox) != 4:
                continue
            m = self._matrix(ap)
            pts = [apply(m, x, y) for x, y in ((bbox[0], bbox[1]), (bbox[2], bbox[1]), (bbox[0], bbox[3]), (bbox[2], bbox[3]))]
            bx0, by0 = min(p[0] for p in pts), min(p[1] for p in pts)
            bw, bh = max(p[0] for p in pts) - bx0, max(p[1] for p in pts) - by0
            if bw <= 0 or bh <= 0:
                continue
            sx, sy = (rect[2] - rect[0]) / bw, (rect[3] - rect[1]) / bh   # A: transformed BBox onto Rect
            fit = (sx, 0.0, 0.0, sy, min(rect[0], rect[2]) - bx0 * sx, min(rect[1], rect[3]) - by0 * sy)
            try:
                self._form(ap, page.resources, mul(mul(m, fit), base), out, [], 0, None)
            except Exception:   # a broken appearance must not lose the sheet
                continue

    def _inline_image(self, lx, gs, out, mc_stack):
        items = []
        while True:
            t = lx.token()
            if t is None or (isinstance(t, Op) and t == "ID"):
                break
            items.append(lx.obj(t))
        d = {items[i]: items[i + 1] for i in range(0, len(items) - 1, 2)}
        start = lx.pos + 1
        data = lx.data
        e = start
        while True:
            e = data.find(b"EI", e)
            if e < 0:
                e = len(data)
                break
            if data[e - 1:e] in (b" ", b"\n", b"\r", b"\t") and (e + 2 >= len(data) or data[e + 2] in b" \n\r\t"):
                break
            e += 2
        lx.pos = e + 2
        x0, y0, x1, y1 = self._place(gs)
        mcid, art = self._cur_mc(mc_stack)
        out.images.append(ImagePlacement(x0=x0, y0=y0, x1=x1, y1=y1, stream=Stream(d, data[start:e].rstrip()),
                                         inline=True, mcid=mcid, art=art, page=self.page_index, clip=gs.clip,
                                         seq=self._next(), fill=gs.fill if d.get("IM") or d.get("ImageMask") else None,
                                         orient=self._orient(gs)))
