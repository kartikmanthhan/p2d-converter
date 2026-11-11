"""What the interpreter produces per page: text spans, image placements, vector paths."""


class Span:
    __slots__ = ("text", "x0", "x1", "y", "size", "font", "color", "mcid", "art", "page", "underline", "space_w", "seq",
                 "angle", "box", "base", "mark")

    def __init__(self, *, text, x0, x1, y, size, font, color, mcid, art, page, space_w, seq, angle=0, box=None, base=None, mark=None):
        self.text, self.x0, self.x1, self.y, self.size, self.font = text, x0, x1, y, size, font
        self.color, self.mcid, self.art, self.page, self.space_w, self.seq = color, mcid, art, page, space_w, seq
        self.underline = False
        # sideways text: 90 runs down the page, 270 runs up (clockwise degrees); box = its
        # (x0, y0, x1, y1) on the page, as x0/x1/y only describe a horizontal line
        self.angle, self.box = angle, box
        self.base = base   # turned text: its baseline (x0, y0, x1, y1) on the page
        self.mark = mark   # (shade, underline) colours of annotations over it (hex or None)

    @property
    def ix0(self):  # ink extent: leading/trailing spaces excluded
        return self.x0 + (len(self.text) - len(self.text.lstrip())) * self.space_w

    @property
    def ix1(self):
        return max(self.ix0, self.x1 - (len(self.text) - len(self.text.rstrip())) * self.space_w)

    @property
    def top(self):
        return self.y - self.size * 0.8

    @property
    def bottom(self):
        return self.y + self.size * 0.25

    def __repr__(self):
        return f"Span({self.text!r} @{self.x0:.0f},{self.y:.0f} mcid={self.mcid} art={self.art})"


class ImagePlacement:
    __slots__ = ("x0", "y0", "x1", "y1", "stream", "inline", "mcid", "art", "page", "clip", "seq", "fill", "orient")

    def __init__(self, *, x0, y0, x1, y1, stream, inline, mcid, art, page, clip, seq, fill=None, orient=(0, False)):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.stream, self.inline, self.mcid, self.art, self.page, self.clip, self.seq = \
            stream, inline, mcid, art, page, clip, seq
        self.fill = fill  # fill color a stencil mask (ImageMask) is painted in
        # (clockwise turn in degrees, mirrored); a turn other than a quarter adds the picture's
        # own (width, height), as its footprint on the page is then larger than the picture
        self.orient = orient

    ix0 = property(lambda self: self.x0)
    ix1 = property(lambda self: self.x1)

    def __repr__(self):
        return f"Image({self.x0:.0f},{self.y0:.0f}-{self.x1:.0f},{self.y1:.0f} mcid={self.mcid})"


class PathItem:
    """A painted vector path in page points: segs = [("m", x, y) | ("l", x, y) | ("c", x1, y1, x2, y2, x, y) | ("h",)]."""
    __slots__ = ("segs", "x0", "y0", "x1", "y1", "fill", "stroke", "lw", "art", "seq",
                 "dash", "cap", "join", "evenodd", "alpha", "clip", "under", "pattern")

    def __init__(self, *, segs, x0, y0, x1, y1, fill, stroke, lw, art, seq,
                 dash=None, cap=0, join=0, evenodd=False, alpha=(1.0, 1.0), clip=None, under=False, pattern=False):
        self.segs, self.x0, self.y0, self.x1, self.y1 = segs, x0, y0, x1, y1
        self.fill, self.stroke, self.lw, self.art, self.seq = fill, stroke, lw, art, seq
        # line style as CAD tools write it: dash = (lengths, phase) in page points (hidden and
        # centre lines), cap/join 0-2 (PDF codes), even-odd fill, (fill, stroke) opacity, clip bbox
        self.dash, self.cap, self.join, self.evenodd, self.alpha, self.clip = dash, cap, join, evenodd, alpha, clip
        self.under = under   # painted in Multiply blend (highlighter markup): on white, the same as under the drawing
        self.pattern = pattern   # filled with a Pattern (hatch, gradient): `fill` is only a placeholder colour


class PageContent:
    def __init__(self, page):
        self.page = page
        self.spans = []
        self.images = []
        self.rects = []   # (x0, y0, x1, y1, color, filled)
        self.paths = []   # PathItem, for re-drawing shapes over pictures
        self.links = []   # (x0, y0, x1, y1, uri) from /Link annotations (§12.5.6.5)
        self.drawing = False   # an engineering drawing kept as one picture (model.drawing)
        self.tiles = []   # ImagePlacements under 2pt across: rows of a picture drawn row by row
