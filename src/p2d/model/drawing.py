"""Engineering drawings (P&IDs, GA drawings, layouts): a page of hundreds of symbols, slanted
lines and scattered labels has no paragraphs or tables to rebuild, so it is kept as one picture --
an SVG of the page (vector, so it stays sharp at any zoom) that Word shows like any picture."""
import base64
import math
from xml.sax.saxutils import escape, quoteattr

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
    for o in sorted(pc.paths + pc.spans + pc.images, key=lambda o: o.seq):
        if hasattr(o, "segs"):
            d = "".join({"m": "M", "l": "L", "c": "C"}[sg[0]] + " ".join(_n(v) for v in sg[1:]) if sg[0] != "h" else "Z"
                        for sg in o.segs)
            out.append('<path d="%s" fill="%s"%s/>' % (
                d, "#" + o.fill if o.fill else "none",
                ' stroke="#%s" stroke-width="%s"' % (o.stroke, _n(max(o.lw, min_lw))) if o.stroke else ""))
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
            clip = ""
            if o.clip:
                if o.clip not in clips:
                    clips[o.clip] = "c%d" % len(clips)
                    x0, y0, x1, y1 = o.clip
                    out.append('<clipPath id="%s"><rect x="%s" y="%s" width="%s" height="%s"/></clipPath>'
                               % (clips[o.clip], _n(x0), _n(y0), _n(x1 - x0), _n(y1 - y0)))
                clip = ' clip-path="url(#%s)"' % clips[o.clip]
            out.append('<g%s><image transform="translate(%s %s) rotate(%s)%s" x="%s" y="%s" width="%s" height="%s" '
                       'preserveAspectRatio="none" xlink:href="data:%s;base64,%s"/></g>' % (
                           clip, _n(cx), _n(cy), _n(rot), " scale(-1 1)" if flip else "", _n(-w / 2), _n(-h / 2),
                           _n(w), _n(h), _MIME[res[0]], base64.b64encode(res[1]).decode()))
    out.append("</svg>")
    return "".join(out).encode()


# Word needs a PNG beside an SVG for versions before Word 2016; those show a blank page in its place
BLANK_PNG = _png(1, 1, 2, 8, b"\xff\xff\xff", 3)
