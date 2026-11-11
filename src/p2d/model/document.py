"""Document model shared by the tagged and untagged converters (paragraphs, runs,
tables, sections). Pure data: no layout decisions live here."""
import collections


class Run:
    __slots__ = ("text", "fmt", "kind", "extra")

    def __init__(self, text="", fmt=None, kind="t", extra=None):
        self.text, self.fmt, self.kind, self.extra = text, fmt, kind, extra


Fmt = collections.namedtuple("Fmt", "font size bold italic color underline vert link mark", defaults=(None, None))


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
        self.pinned = None   # text-area height when the group is taller: drawn at its page position
        self.rule = None     # (color, thickness): a stand-alone horizontal line
        self.rtab = None     # right-aligned tab position: table of contents, or text set flush right
        self.rtab_leader = "dot"  # leader before the right tab (None: blank)
        self.spacer = None   # fixed-height empty paragraph (points)
        self.frames = []     # rectangles drawn around the page: (x0, y0, x1, y1, color, width) in page points
        self.right = 0.0
        self.vert = None     # sideways text: "tbRl" reads downwards, "btLr" upwards
        self.vbox = None     # its (x0, y0, x1, y1) on the page
        self.rot = None      # text turned to another angle: clockwise degrees
        self.rbox = None     # its text box: (centre x, centre y, length, height) on the page
        self.cols = None     # set on a two-column page: the page's column edges (Document.columns)
        self.page0 = self.page1 = 0
        self.blank = False   # stands for a blank PDF page

    def text(self):
        return "".join(r.text for r in self.runs if r.kind == "t")


class Cell:
    def __init__(self, blocks, span=1, vmerge=None, header=False):
        self.blocks, self.span, self.vmerge, self.header = blocks, span, vmerge, header
        self.shade = None
        self.valign = None
        self.borders = None   # per-cell edges: side -> (color, width) or None (no line)


class Table:
    def __init__(self, rows, widths, header_rows, indent, borders):
        self.rows, self.widths, self.header_rows, self.indent, self.borders = rows, widths, header_rows, indent, borders
        self.pad = 5.4
        self.row_h = []   # minimum row heights (untagged grid tables)
        self.gap_before = False   # write the space above the table (untagged grid tables)
        self.border_color, self.border_w = "000000", 0.5
        self.x0 = self.x1 = None
        self.float = False
        self.before = 0.0
        self.page_break = False
        self.cols = None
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
        self.pg_fmt = None                            # page numbers in "lowerRoman"/"upperRoman"
        self.even_header = self.even_footer = None    # even pages' own (Document.even_odd)


class Document:
    def __init__(self):
        self.blocks = []
        self.sections = []
        self.page_section = []   # page index -> section index
        self.bullets = {}  # bullet char -> numId
        self.normal = Fmt("Calibri", 11.0, False, False, None, False, None)
        self.columns = {}   # page -> (left, right, left, right) edges of its two text columns
        self.even_odd = False   # even pages have their own header/footer (Section.even_header)

    def sec(self, page):
        return self.sections[self.page_section[min(max(page, 0), len(self.page_section) - 1)]]

    def frame(self, page, x0=None, x1=None):
        """Text area left and right edge; on a two-column page, the column that x0..x1 fits in."""
        s = self.sec(page)
        cols = self.columns.get(page)
        if cols and x0 is not None:
            g = (cols[1] + cols[2]) / 2
            if x1 <= g + 2:
                return cols[0], cols[1]
            if x0 >= g - 2:
                return cols[2], cols[3]
        return s.margins[3], s.w - s.margins[1]
