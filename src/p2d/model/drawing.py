"""Engineering drawings (P&IDs, GA drawings, layouts): a page of hundreds of symbols, slanted
lines and scattered labels has no paragraphs or tables to rebuild, so it is kept as one picture --
an SVG of the page (vector, so it stays sharp at any zoom) that Word shows like any picture."""
import base64
import math
from types import SimpleNamespace
from xml.sax.saxutils import escape, quoteattr

from ..page.items import ImagePlacement
from .images import _png, image_data

_MIME = {"png": "image/png", "jpeg": "image/jpeg", "jpg": "image/jpeg"}


def is_drawing(pc):
    """Hundreds of curves and slanted lines over much of the page, with text only as labels and
    notes (no line runs across a third of the page); or a page whose only text is drawn as
    outlined letter shapes (no real text to rebuild). Diagrams inside a text page (network
    charts, flow charts) are left to the layout."""
    W, H = pc.page.width, pc.page.height
    cells, n = set(), 0
    for p in pc.paths:
        x = y = 0.0
        for sg in p.segs:
            if sg[0] == "h":
                continue
            ex, ey = sg[-2], sg[-1]
            if sg[0] == "c" or (sg[0] == "l" and abs(ex - x) > 0.5 and abs(ey - y) > 0.5):
                n += 1
                if 0 <= ex <= W and 0 <= ey <= H:
                    cells.add((min(7, int(ex / W * 8)), min(7, int(ey / H * 8))))
            x, y = ex, ey
    if n < 300:
        return False
    if not any(s.text.strip() for s in pc.spans):
        return True
    if len(cells) < 20:
        return False
    chars = long = 0
    line = []
    for s in sorted((s for s in pc.spans if s.text.strip() and not s.angle), key=lambda s: (round(s.y), s.x0)) + [None]:
        if line and (s is None or round(s.y) != round(line[-1].y) or s.x0 - line[-1].x1 > 1.5 * s.size):
            k = sum(len(t.text.strip()) for t in line)
            chars += k
            long += k if line[-1].x1 - line[0].x0 > W / 3 else 0
            line = []
        if s is not None:
            line.append(s)
    return long < 0.1 * chars


def _n(v):
    return ("%.2f" % v).rstrip("0").rstrip(".")


def _d(segs):
    """SVG path data. Word stops drawing the whole picture at path data its parser rejects, though
    the grammar allows it: a repeated close ("ZZ", from AutoCAD's `h b`) or data that does not
    start with a move. Both are dropped (neither changes what is drawn)."""
    out = []
    for sg in segs:
        if sg[0] == "h":
            if out and out[-1] != "Z":
                out.append("Z")
        elif out or sg[0] == "m":
            out.append({"m": "M", "l": "L", "c": "C"}[sg[0]] + " ".join(_n(v) for v in sg[1:]))
    return "".join(out)


def page_svg(pdf, pc, scale=1.0):
    """The page as an SVG document (bytes), in page points, painted in content order. scale: how
    much the picture is shrunk on the Word page. PDF viewers draw a hairline at least a pixel wide,
    Word draws a line exactly as wide as it says: every line is at least half a point on the page."""
    min_lw = 0.5 / scale
    W, H = pc.page.width, pc.page.height
    out = ['<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           'viewBox="0 0 %s %s" width="%spt" height="%spt">' % (_n(W), _n(H), _n(W), _n(H)),
           '<rect width="100%" height="100%" fill="#fff"/>']
    clips = {}

    def clip_attr(box):
        """A clip-path attribute for a clip bbox (AutoCAD viewports clip model space to their frame)."""
        if not box or (box[0] <= 1 and box[1] <= 1 and box[2] >= W - 1 and box[3] >= H - 1):   # whole sheet: no clip
            return ""
        if box not in clips:
            clips[box] = "c%d" % len(clips)
            x0, y0, x1, y1 = box
            out.append('<clipPath id="%s"><rect x="%s" y="%s" width="%s" height="%s"/></clipPath>'
                       % (clips[box], _n(x0), _n(y0), _n(x1 - x0), _n(y1 - y0)))
        return ' clip-path="url(#%s)"' % clips[box]

    # highlighter markups (Multiply) first: on a white sheet that is how they look, under the linework
    for o in sorted(pc.paths + pc.spans + pc.images, key=lambda o: (not getattr(o, "under", False), o.seq)):
        if hasattr(o, "segs"):
            fill = None if o.pattern else o.fill   # ponytail: a pattern hatch is left out, not drawn black; SVG <pattern> if hatches go missing
            if not (fill or o.stroke):
                continue
            d = _d(o.segs)
            if not d:
                continue
            a =' fill-rule="evenodd"' if fill and o.evenodd else ""
            if fill and o.alpha[0] < 1:
                a += ' fill-opacity="%s"' % _n(o.alpha[0])
            if o.stroke:
                a += ' stroke="#%s" stroke-width="%s"' % (o.stroke, _n(max(o.lw, min_lw)))
                if o.dash:   # hidden / centre / phantom lines; a zero-length dash is a dot: keep it visible
                    a += ' stroke-dasharray="%s"' % " ".join(_n(max(v, min_lw)) for v in o.dash[0])
                    a += ' stroke-dashoffset="%s"' % _n(o.dash[1]) if o.dash[1] else ""
                a += ' stroke-linecap="%s"' % ("round", "square")[o.cap - 1] if o.cap in (1, 2) else ""
                a += ' stroke-linejoin="%s"' % ("round", "bevel")[o.join - 1] if o.join in (1, 2) else ""
                a += ' stroke-opacity="%s"' % _n(o.alpha[1]) if o.alpha[1] < 1 else ""
            out.append('<path d="%s" fill="%s"%s%s/>' % (d, "#" + fill if fill else "none", a, clip_attr(o.clip)))
        elif hasattr(o, "text"):
            if not o.text.strip():
                continue
            if o.base:   # turned text: along its baseline
                x, y = o.base[0], o.base[1]
                ang, length = math.degrees(math.atan2(o.base[3] - y, o.base[2] - x)), math.hypot(o.base[2] - x, o.base[3] - y)
            else:
                x, y, ang, length = o.x0, o.y, 0, o.x1 - o.x0
            f = o.font
            out.append('<text x="%s" y="%s" font-family=%s font-size="%s"%s%s fill="#%s"%s%s xml:space="preserve">%s</text>' % (
                _n(x), _n(y), quoteattr(f.family), _n(o.size), ' font-weight="bold"' if f.bold else "",
                ' font-style="italic"' if f.italic else "", o.color or "000000",
                ' textLength="%s" lengthAdjust="spacingAndGlyphs"' % _n(length) if length > 1 else "",
                ' transform="rotate(%s %s %s)"' % (_n(ang), _n(x), _n(y)) if ang else "", escape(o.text)))
        else:
            res = image_data(pdf, o.stream, o.inline, o.fill)
            if not res or res[0] not in _MIME:
                continue
            rot, flip = o.orient[0], o.orient[1]
            w, h = (o.orient[2], o.orient[3]) if len(o.orient) > 2 else (o.x1 - o.x0, o.y1 - o.y0)
            if len(o.orient) <= 2 and rot % 180:
                w, h = h, w
            cx, cy = (o.x0 + o.x1) / 2, (o.y0 + o.y1) / 2
            clip = clip_attr(o.clip)
            out.append('<g%s><image transform="translate(%s %s) rotate(%s)%s" x="%s" y="%s" width="%s" height="%s" '
                       'preserveAspectRatio="none" xlink:href="data:%s;base64,%s"/></g>' % (
                           clip, _n(cx), _n(cy), _n(rot), " scale(-1 1)" if flip else "", _n(-w / 2), _n(-h / 2),
                           _n(w), _n(h), _MIME[res[0]], base64.b64encode(res[1]).decode()))
    out.append("</svg>")
    return "".join(out).encode()


def tile_bands(pdf, pc):
    """Pictures some printers (Microsoft Print to PDF) draw one pixel row at a time: hundreds of
    slivers under 2pt tall. Each run of touching slivers becomes one picture (an SVG holding every
    row where it was drawn), added to pc.images, so the layout sees one picture, not hundreds or none.
    A run under 2pt across in both directions, or not solidly covered (table rules drawn as thin
    pictures), stays left out, as single slivers always were."""
    bands = []   # [x0, y0, x1, y1, tiles]
    for t in sorted((t for t in pc.tiles if t.y1 - t.y0 < 2), key=lambda t: (t.y0, t.x0)):   # rows, not columns
        for b in reversed(bands[-8:]):
            if t.y0 <= b[3] + 0.3 and t.y1 >= b[1] - 0.3 and t.x0 <= b[2] + 2 and t.x1 >= b[0] - 2:
                b[:4] = min(b[0], t.x0), min(b[1], t.y0), max(b[2], t.x1), max(b[3], t.y1)
                b[4].append(t)
                break
        else:
            bands.append([t.x0, t.y0, t.x1, t.y1, [t]])
    for x0, y0, x1, y1, tiles in bands:
        # a picture's rows cover it solidly; table rules drawn as thin pictures (a frame) do not
        if x1 - x0 < 2 or y1 - y0 < 2 or sum((t.x1 - t.x0) * (t.y1 - t.y0) for t in tiles) < 0.8 * (x1 - x0) * (y1 - y0):
            continue
        rows = []
        for t in sorted(tiles, key=lambda t: t.seq):
            res = image_data(pdf, t.stream, t.inline, t.fill)
            if res and res[0] in _MIME:
                rows.append('<image x="%s" y="%s" width="%s" height="%s" preserveAspectRatio="none" '
                            'xlink:href="data:%s;base64,%s"/>' % (_n(t.x0 - x0), _n(t.y0 - y0), _n(t.x1 - t.x0),
                                                                 _n(t.y1 - t.y0), _MIME[res[0]], base64.b64encode(res[1]).decode()))
        if not rows:
            continue
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 %s %s" '
               'width="%spt" height="%spt">%s</svg>' % (_n(x1 - x0), _n(y1 - y0), _n(x1 - x0), _n(y1 - y0), "".join(rows))).encode()
        t = min(tiles, key=lambda t: t.seq)
        stream = SimpleNamespace(dict={}, _image={(False, None): ("svg", svg)})   # image_data() returns the SVG
        pc.images.append(ImagePlacement(x0=x0, y0=y0, x1=x1, y1=y1, stream=stream, inline=False, mcid=t.mcid,
                                        art=t.art, page=t.page, clip=None, seq=t.seq))
    pc.tiles = []


# Word needs a PNG beside an SVG for versions before Word 2016; those show a blank page in its place
BLANK_PNG = _png(1, 1, 2, 8, b"\xff\xff\xff", 3)
