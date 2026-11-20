"""Block model -> .docx (WordprocessingML, ECMA-376). A .docx is a zip of XML parts,
written here by hand with zipfile. No python-docx."""
import re
import time
import zipfile
from xml.sax.saxutils import escape, quoteattr

from ..model import Para, Table
from ..model.drawing import BLANK_PNG

W_NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"')


XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


CT = "application/vnd.openxmlformats-officedocument.wordprocessingml."


_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")


_EMPTY_PPR = '<w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/><w:rPr><w:sz w:val="2"/></w:rPr>'


_SEP = "<w:p><w:pPr>%s</w:pPr></w:p>" % _EMPTY_PPR


def _t(text):
    return escape(_BAD_XML.sub("", text))


def _source_sides(crop, rot, flip):
    """Crop (left, top, right, bottom) as seen on the page -> the same sides of the source image,
    which is mirrored and then turned `rot` degrees clockwise to be drawn."""
    k = rot // 90
    sides = [crop[(j + k) % 4] for j in range(4)]
    if flip:
        sides[0], sides[2] = sides[2], sides[0]
    return sides


def tw(pt):
    return int(round(pt * 20))


class _Part:
    """One XML part (document/header/footer) with its own relationships."""

    def __init__(self, writer):
        self.w = writer
        self.rels = []
        self.floating = False
        self.in_cell = 0   # > 0 while writing table cells (sideways text there is cell text direction)

    def rel(self, rtype, target, external=False):
        rid = "rId%d" % (len(self.rels) + 1)
        self.rels.append((rid, rtype, target, external))
        return rid

    def rels_xml(self):
        body = "".join('<Relationship Id="%s" Type="%s%s" Target=%s%s/>'
                       % (i, REL, t, quoteattr(tg), ' TargetMode="External"' if ext else "")
                       for i, t, tg, ext in self.rels)
        return XML_HEAD + ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                           + body + "</Relationships>")

    # -- runs
    def rpr(self, f):
        if f is None:
            return ""
        x = []
        if f.font:
            self.w.fonts.add(f.font)
            fa = quoteattr(f.font)
            x.append('<w:rFonts w:ascii=%s w:hAnsi=%s w:cs=%s w:eastAsia=%s/>' % (fa, fa, fa, fa))
        if f.bold:
            x.append("<w:b/><w:bCs/>")
        if f.italic:
            x.append("<w:i/><w:iCs/>")
        if f.color:
            x.append('<w:color w:val="%s"/>' % f.color)
        if f.size:
            hp = max(2, int(round(f.size * 2)))
            x.append('<w:sz w:val="%d"/><w:szCs w:val="%d"/>' % (hp, hp))
        fill, uline = f.mark or (None, None)
        if uline:   # underlined by an annotation: in its colour
            x.append('<w:u w:val="single" w:color="%s"/>' % uline)
        elif f.underline:
            x.append('<w:u w:val="single"/>')
        if fill:   # highlighted in the PDF: shaded in its exact colour (w:highlight has 16 colours)
            x.append('<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % fill)
        if f.vert:
            x.append('<w:vertAlign w:val="%s"/>' % f.vert)
        return "<w:rPr>%s</w:rPr>" % "".join(x)

    def run(self, r, last_fmt):
        if r.kind == "tab":
            return "<w:r>%s<w:tab/></w:r>" % self.rpr(r.fmt or last_fmt)
        if r.kind == "field":
            return ('<w:fldSimple w:instr=" %s "><w:r>%s<w:t>%s</w:t></w:r></w:fldSimple>'
                    % (r.extra, self.rpr(r.fmt), _t(r.text.strip() or "1")))
        if r.kind == "img":
            return self.image(*r.extra, floating=self.floating)
        if r.kind == "colbreak":   # the PDF's column ends here: the text goes on in the next column
            return '<w:r><w:br w:type="column"/></w:r>'

        parts = r.text.split("\t")
        inner = "<w:tab/>".join('<w:t xml:space="preserve">%s</w:t>' % _t(p) for p in parts if True)
        return "<w:r>%s%s</w:r>" % (self.rpr(r.fmt), inner)

    def image(self, ext, data, w_pt, h_pt, pos=None, crop=None, orient=(0, False), floating=False, yoff=0.0):
        """w_pt x h_pt is the picture's footprint on the page; orient turns and mirrors it there."""
        blip_ext = ""
        if ext == "svg":   # Word 2016+ shows the SVG; older versions the PNG beside it
            blip_ext = ('<a:extLst><a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}"><asvg:svgBlip '
                        'xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main" r:embed="%s"/>'
                        '</a:ext></a:extLst>' % self.rel("image", "media/" + self._media("svg", data)))
            ext, data = "png", BLANK_PNG
        name = self._media(ext, data)
        rid = self.rel("image", "media/" + name)
        self.w.ids += 1
        n = self.w.ids
        rot, flip = orient[:2]
        bx, by = int(w_pt * 12700), int(h_pt * 12700)
        cx, cy = (by, bx) if rot in (90, 270) else (bx, by)  # the picture's own size, before turning
        tilted = len(orient) > 2
        if tilted:   # any other angle: the footprint is the turned picture's bounding box
            cx, cy = round(orient[2] * 12700), round(orient[3] * 12700)
        dx, dy = (bx - cx) // 2, (by - cy) // 2   # turning happens about the centre
        src_rect = ""
        if crop:  # srcRect is in 1/1000ths of a percent of the source image
            sides = crop if tilted else _source_sides(crop, rot, flip)   # a tilted crop is already in its own terms
            src_rect = '<a:srcRect l="%d" t="%d" r="%d" b="%d"/>' % tuple(int(v * 100000) for v in sides)
        if floating and pos:
            page = floating == "page"
            head = ('<wp:anchor distT="0" distB="0" distL="114300" distR="114300" simplePos="0" '
                    'relativeHeight="%d" behindDoc="%d" locked="0" layoutInCell="1" allowOverlap="1">'
                    '<wp:simplePos x="0" y="0"/>'
                    '<wp:positionH relativeFrom="page"><wp:posOffset>%d</wp:posOffset></wp:positionH>'
                    '<wp:positionV relativeFrom="%s"><wp:posOffset>%d</wp:posOffset></wp:positionV>'
                    '<wp:extent cx="%d" cy="%d"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
                    % (251658240 + n, page, int(pos[0] * 12700) + dx, "page" if page else "paragraph",
                       int((pos[1] if page else yoff) * 12700) + dy, cx, cy))
            tail = "</wp:anchor>"
        else:
            head = ('<wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="%d" cy="%d"/>' % (cx, cy)
                    + ('<wp:effectExtent l="%d" t="%d" r="%d" b="%d"/>' % ((max(dx, 0), max(dy, 0)) * 2)
                       if dx > 0 or dy > 0 else ""))
            tail = "</wp:inline>"
        xfrm = (' rot="%d"' % round(rot * 60000) if rot else "") + (' flipH="1"' if flip else "")
        geom = '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        if len(orient) > 4 and orient[4]:   # cut to the clip where it runs across the picture diagonally
            pts = ['<a:pt x="%d" y="%d"/>' % (round(a * 100000), round(b * 100000)) for a, b in orient[4]]
            geom = ('<a:custGeom><a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/><a:rect l="0" t="0" r="r" b="b"/>'
                    '<a:pathLst><a:path w="100000" h="100000"><a:moveTo>%s</a:moveTo>%s<a:close/></a:path>'
                    '</a:pathLst></a:custGeom>' % (pts[0], "".join("<a:lnTo>%s</a:lnTo>" % q for q in pts[1:])))
        body = ('<wp:docPr id="%d" name="Picture %d"/>'
                '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
                '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                '<pic:pic><pic:nvPicPr><pic:cNvPr id="%d" name="%s"/><pic:cNvPicPr/></pic:nvPicPr>'
                '<pic:blipFill><a:blip r:embed="%s">%s</a:blip>%s<a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
                '<pic:spPr><a:xfrm%s><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/></a:xfrm>%s</pic:spPr></pic:pic>'
                '</a:graphicData></a:graphic>' % (n, n, n, name, rid, blip_ext, src_rect, xfrm, cx, cy, geom))
        return '<w:r><w:drawing>' + head + body + tail + '</w:drawing></w:r>'

    def _media(self, ext, data):
        """Part name of the picture (identical pictures stored once)."""
        if data not in self.w.media:
            self.w.media[data] = "image%d.%s" % (len(self.w.media) + 1, ext)
        return self.w.media[data]

    # -- blocks
    def _anchor(self, x, yoff, w, h, z, uri, inner):
        self.w.ids += 1
        n = self.w.ids
        cx, cy = max(int(w * 12700), 1), max(int(h * 12700), 1)
        return ('<w:r><w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
                'relativeHeight="%d" behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
                '<wp:simplePos x="0" y="0"/>'
                '<wp:positionH relativeFrom="page"><wp:posOffset>%d</wp:posOffset></wp:positionH>'
                '<wp:positionV relativeFrom="paragraph"><wp:posOffset>%d</wp:posOffset></wp:positionV>'
                '<wp:extent cx="%d" cy="%d"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
                '<wp:docPr id="%d" name="Shape %d"/><wp:cNvGraphicFramePr/>'
                '<a:graphic><a:graphicData uri="%s">%s</a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>'
                % (251658240 + z, int(x * 12700), int(yoff * 12700), cx, cy, n, n, uri, inner(cx, cy)))

    def group(self, p):
        """Picture with vector callouts/text boxes: a spacer paragraph of the picture's
        height, everything anchored to it at its original offset."""
        box, items = p.group
        wps = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
        runs = []
        for order, (kind, x, y, w, h, z, data) in enumerate(sorted(items, key=lambda it: it[5])):
            yoff = y if p.pinned else y - box[1]
            if kind == "img":
                ext, blob, crop, orient = data
                xml = self.image(ext, blob, w, h, (x, y), crop, orient, floating=True, yoff=yoff)
                runs.append(xml.replace('relativeHeight="%d"' % (251658240 + self.w.ids),
                                        'relativeHeight="%d"' % (251658240 + order), 1))
            elif kind == "path":
                runs.append(self._anchor(x, yoff, w, h, order + 1, wps, lambda cx, cy, d=data, x=x, y=y: _shape_xml(d, x, y, cx, cy)))
            else:
                para = ('<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr>%s</w:p>'
                        % "".join(self.run(r, r.fmt) for r in data))
                runs.append(self._anchor(x, yoff, w, h, order + 1, wps, lambda cx, cy, para=para: (
                    '<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/>'
                    '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln>'
                    '</wps:spPr><wps:txbx><w:txbxContent>%s</w:txbxContent></wps:txbx>'
                    '<wps:bodyPr rot="0" wrap="none" lIns="0" tIns="0" rIns="0" bIns="0" anchor="t"><a:noAutofit/>'
                    '</wps:bodyPr></wps:wsp>' % (cx, cy, para))))
        height = max(box[3] - box[1], 1.0)
        if p.pinned:  # fills the text area; the drawings are placed against the page
            height = p.pinned - 1
            runs = [r.replace('<wp:positionV relativeFrom="paragraph">', '<wp:positionV relativeFrom="page">')
                    for r in runs]
        return ('<w:p><w:pPr>%s<w:spacing w:before="%d" w:after="0" w:line="%d" w:lineRule="exact"/></w:pPr>%s</w:p>'
                % ("<w:pageBreakBefore/>" if p.page_break else "", tw(0 if p.pinned else p.before), tw(height),
                   "".join(runs)))

    def vertical(self, p):
        """Sideways text outside a table: a text box written downwards ("vert") or upwards
        ("vert270"), anchored at its page position in a paragraph that takes no room. Text turned
        to another angle (also in a table cell) is an upright box turned about its centre."""
        wps = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
        x0, y0, x1, y1 = p.vbox
        para = ('<w:p><w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr>%s</w:p>'
                % "".join(self.run(r, r.fmt) for r in p.runs))
        if p.vert:
            x, y, w, h, xfrm, vert = x0, y0, x1 - x0, y1 - y0, "", ("vert" if p.vert == "tbRl" else "vert270")
        else:   # turned to another angle: the upright box, turned about its centre
            cx_, cy_, w, h = p.rbox
            x, y, xfrm, vert = cx_ - w / 2, cy_ - h / 2, ' rot="%d"' % round(p.rot * 60000), "horz"
        in_cell = self.in_cell and p.fl is not None
        if in_cell:   # Word places a box in a table cell from the cell: from its text column and this paragraph
            x, y = x - p.fl, y - y0
        box = self._anchor(x, y, w, h, 1, wps, lambda cx, cy: (
            '<wps:wsp><wps:cNvSpPr txBox="1"/><wps:spPr><a:xfrm%s><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/>'
            '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln>'
            '</wps:spPr><wps:txbx><w:txbxContent>%s</w:txbxContent></wps:txbx>'
            '<wps:bodyPr rot="0" vert="%s" wrap="none" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr">'
            '<a:noAutofit/></wps:bodyPr></wps:wsp>' % (xfrm, cx, cy, para, vert)))
        line = 20
        if in_cell:   # the cell keeps the text's height
            box = box.replace('<wp:positionH relativeFrom="page">', '<wp:positionH relativeFrom="column">', 1)
            line = max(20, tw(y1 - y0))
        else:   # where it stands on the page (a margin note, a stamp), not after the text before it
            box = box.replace('<wp:positionV relativeFrom="paragraph">', '<wp:positionV relativeFrom="page">', 1)
        return ('<w:p><w:pPr>%s<w:spacing w:before="0" w:after="0" w:line="%d" w:lineRule="exact"/></w:pPr>%s</w:p>'
                % ("<w:pageBreakBefore/>" if p.page_break else "", line, box))

    def frames(self, p):
        """Rectangles drawn around the page: outline shapes anchored to the page, behind the text,
        in a 1pt paragraph that starts the page."""
        wps = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
        runs = []
        for i, (x0, y0, x1, y1, color, width) in enumerate(p.frames):
            n = self.w.ids = self.w.ids + 1
            cx, cy = max(int((x1 - x0) * 12700), 1), max(int((y1 - y0) * 12700), 1)
            runs.append(
                '<w:r><w:drawing><wp:anchor distT="0" distB="0" distL="0" distR="0" simplePos="0" '
                'relativeHeight="%d" behindDoc="1" locked="0" layoutInCell="1" allowOverlap="1">'
                '<wp:simplePos x="0" y="0"/>'
                '<wp:positionH relativeFrom="page"><wp:posOffset>%d</wp:posOffset></wp:positionH>'
                '<wp:positionV relativeFrom="page"><wp:posOffset>%d</wp:posOffset></wp:positionV>'
                '<wp:extent cx="%d" cy="%d"/><wp:effectExtent l="0" t="0" r="0" b="0"/><wp:wrapNone/>'
                '<wp:docPr id="%d" name="Frame %d"/><wp:cNvGraphicFramePr/>'
                '<a:graphic><a:graphicData uri="%s"><wps:wsp><wps:cNvSpPr/><wps:spPr><a:xfrm><a:off x="0" y="0"/>'
                '<a:ext cx="%d" cy="%d"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/>'
                '<a:ln w="%d"><a:solidFill><a:srgbClr val="%s"/></a:solidFill></a:ln></wps:spPr><wps:bodyPr/>'
                '</wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>'
                % (251658240 + i, int(x0 * 12700), int(y0 * 12700), cx, cy, n, n, wps, cx, cy,
                   max(int(width * 12700), 3175), color or "000000"))
        return ('<w:p><w:pPr>%s%s</w:pPr>%s</w:p>'
                % ("<w:pageBreakBefore/>" if p.page_break else "", _EMPTY_PPR, "".join(runs)))

    def para(self, p):
        if p.frames:
            return self.frames(p)
        if p.spacer:
            return ('<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="%d" w:lineRule="exact"/>'
                    '<w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>' % max(tw(p.spacer), 20))
        if p.group:
            return self.group(p)
        if p.rule:
            color, thick = p.rule
            return ('<w:p><w:pPr>%s<w:pBdr><w:bottom w:val="single" w:sz="%d" w:space="0" w:color="%s"/></w:pBdr>'
                    '<w:spacing w:before="%d" w:after="0" w:line="20" w:lineRule="exact"/>'
                    '<w:ind w:left="%d" w:right="%d"/><w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>'
                    % ("<w:pageBreakBefore/>" if p.page_break else "", min(96, max(2, int(round(thick * 8)))),
                       color, tw(p.before), tw(p.left), tw(p.right)))
        # sideways cell text is the cell's text direction; other angles are a turned text box
        if (p.vert or p.rot) and p.vbox and (not self.in_cell or (p.rot and not p.vert)):
            return self.vertical(p)
        if p.float:  # anchor-only paragraph: takes (almost) no space in the flow
            self.floating = p.float   # "page": placed at its page position, behind the text
            try:
                runs = "".join(self.run(r, None) for r in p.runs)
            finally:
                self.floating = False
            return '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/></w:pPr>%s</w:p>' % runs
        ppr = []
        if p.style != "Normal":
            ppr.append('<w:pStyle w:val="%s"/>' % p.style)
        if p.page_break:
            ppr.append("<w:pageBreakBefore/>")
        if p.num:
            ppr.append('<w:numPr><w:ilvl w:val="%d"/><w:numId w:val="%d"/></w:numPr>' % (p.num[1], p.num[0]))
        # a form's underlined blank runs to where its line ends in the PDF (within the cell or column)
        blanks = [r.extra - p.fl for r in p.runs if p.fl is not None and r.kind == "tab" and r.fmt
                  and r.fmt.underline and isinstance(r.extra, (int, float))]
        if p.fw:  # never indent past the paragraph's own column/page width
            room = max(p.fw - 18, 0.0)
            p.left = min(max(p.left, 0.0), room * 0.7)
            p.first = min(max(p.first, -p.left), room - p.left)
            p.tabs = [t for t in p.tabs if 0 < t < room]
            blanks = [min(b, p.fw - 2) for b in blanks]
        p.tabs = sorted(p.tabs + [b for b in blanks if b > 0 and not any(abs(b - t) <= 1 for t in p.tabs)])
        if p.tabs or p.rtab:
            ppr.append("<w:tabs>%s%s</w:tabs>" % (
                "".join('<w:tab w:val="left" w:pos="%d"/>' % tw(t) for t in p.tabs if not p.rtab or t < p.rtab - 6),
                '<w:tab w:val="right"%s w:pos="%d"/>' % (' w:leader="%s"' % p.rtab_leader if p.rtab_leader else "",
                                                         tw(p.rtab)) if p.rtab else ""))
        sp = '<w:spacing w:before="%d" w:after="0"' % tw(p.before)
        if p.line:
            sp += ' w:line="%d" w:lineRule="atLeast"' % tw(p.line)
        ppr.append(sp + "/>")
        if p.left or p.first or p.num or p.right:
            ind = '<w:ind w:left="%d"' % tw(p.left)
            if p.right:
                ind += ' w:right="%d"' % tw(p.right)
            if p.first < 0:
                ind += ' w:hanging="%d"' % tw(-p.first)
            else:
                ind += ' w:firstLine="%d"' % tw(p.first)
            ppr.append(ind + "/>")
        if p.align:
            ppr.append('<w:jc w:val="%s"/>' % p.align)
        first_fmt = next((r.fmt for r in p.runs if r.kind == "t" and r.fmt), None)
        if first_fmt:  # paragraph mark formatting -> list bullet & empty line height match the text
            ppr.append(self.rpr(first_fmt._replace(underline=False, vert=None)))
        runs = []
        last = first_fmt
        link, link_runs = None, []

        def close_link():
            if link_runs:
                rid = self.rel("hyperlink", link, external=True)
                runs.append('<w:hyperlink r:id="%s" w:history="1">%s</w:hyperlink>' % (rid, "".join(link_runs)))
                link_runs.clear()

        for r in p.runs:
            target = r.fmt.link if r.kind == "t" and r.fmt else (link if r.kind == "tab" else None)
            if target != link:
                close_link()
                link = target
            (link_runs if link else runs).append(self.run(r, last))
            if r.kind == "t" and r.fmt:
                last = r.fmt
        close_link()
        return "<w:p><w:pPr>%s</w:pPr>%s</w:p>" % ("".join(ppr), "".join(runs))

    def table(self, t):
        per_cell = any(c.borders is not None for row in t.rows for c in row)
        borders = ""
        if t.borders and not per_cell:
            borders = "<w:tblBorders>%s</w:tblBorders>" % "".join(
                '<w:%s w:val="single" w:sz="%d" w:space="0" w:color="%s"/>'
                % (s, min(96, max(2, int(round(t.border_w * 8)))), t.border_color)
                for s in ("top", "left", "bottom", "right", "insideH", "insideV") if s in t.borders)
        x = ['<w:tbl><w:tblPr><w:tblW w:w="%d" w:type="dxa"/><w:tblInd w:w="%d" w:type="dxa"/>%s'
             '<w:tblLayout w:type="fixed"/><w:tblCellMar><w:left w:w="%d" w:type="dxa"/>'
             '<w:right w:w="%d" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>%s</w:tblGrid>'
             % (sum(tw(w) for w in t.widths), tw(t.indent), borders, tw(t.pad), tw(t.pad),
                "".join('<w:gridCol w:w="%d"/>' % tw(w) for w in t.widths))]
        for ri, row in enumerate(t.rows):
            x.append("<w:tr>")
            trpr = ""
            if ri < len(t.row_h) and t.row_h[ri]:
                trpr += '<w:trHeight w:val="%d" w:hRule="atLeast"/>' % tw(t.row_h[ri])
            if ri < t.header_rows:
                trpr += "<w:tblHeader/>"
            if trpr:
                x.append("<w:trPr>%s</w:trPr>" % trpr)
            col = 0
            for cell in row:
                w = sum(t.widths[col:col + cell.span])
                tcpr = '<w:tcW w:w="%d" w:type="dxa"/>' % tw(w)
                if cell.span > 1:
                    tcpr += '<w:gridSpan w:val="%d"/>' % cell.span
                if cell.vmerge == "restart":
                    tcpr += '<w:vMerge w:val="restart"/>'
                elif cell.vmerge == "continue":
                    tcpr += "<w:vMerge/>"
                if cell.borders is not None and per_cell:
                    tcpr += "<w:tcBorders>%s</w:tcBorders>" % "".join(
                        ('<w:%s w:val="single" w:sz="%d" w:space="0" w:color="%s"/>'
                         % (side, min(96, max(2, int(round(cell.borders[side][1] * 8)))), cell.borders[side][0] or "000000"))
                        if cell.borders.get(side) else '<w:%s w:val="nil"/>' % side
                        for side in ("top", "left", "bottom", "right"))
                if cell.shade:
                    tcpr += '<w:shd w:val="clear" w:color="auto" w:fill="%s"/>' % cell.shade
                if cell.valign:
                    tcpr += '<w:vAlign w:val="%s"/>' % cell.valign
                texts = [b for b in cell.blocks if isinstance(b, Para) and b.text().strip()]
                if texts and all(b.vert == texts[0].vert for b in texts) and texts[0].vert:
                    tcpr += '<w:textDirection w:val="%s"/>' % texts[0].vert   # sideways cell text
                self.in_cell += 1
                try:
                    body = self.blocks(cell.blocks)
                finally:
                    self.in_cell -= 1
                if not cell.blocks or isinstance(cell.blocks[-1], Table):
                    body += "<w:p/>"
                x.append("<w:tc><w:tcPr>%s</w:tcPr>%s</w:tc>" % (tcpr, body))
                col += cell.span
            x.append("</w:tr>")
        x.append("</w:tbl>")
        # a table cannot start a page itself: an empty paragraph does (pageBreakBefore, not a
        # break character, so it never takes a line at the bottom of a full page) and its height
        # keeps the table's distance from the top margin
        pre = ('<w:p><w:pPr><w:pageBreakBefore/><w:spacing w:before="0" w:after="0" w:line="%d" w:lineRule="exact"/>'
               '<w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>' % max(tw(t.before), 20)) if t.page_break else ""
        if t.gap_before and t.before > 1 and not t.page_break:
            pre += ('<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="%d" w:lineRule="exact"/>'
                    '<w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>' % max(tw(t.before), 20))
        return pre + "".join(x)

    def blocks(self, blocks):
        out, prev = [], None
        for b in blocks:
            if isinstance(b, Table) and isinstance(prev, Table):
                out.append(_SEP)  # adjacent tables would merge into one in Word
            out.append(self.para(b) if isinstance(b, Para) else self.table(b))
            prev = b
        return "".join(out)


def _pg_num(sec):
    attrs = ' w:fmt="%s"' % sec.pg_fmt if sec.pg_fmt else ""
    attrs += ' w:start="%d"' % sec.pg_start if sec.pg_start is not None else ""
    return "<w:pgNumType%s/>" % attrs if attrs else ""


# Print Layout at 100%, current (non-compatibility) layout engine. Without a settings part
# Word opens the file in Compatibility Mode, which also changes how pages are laid out.
SETTINGS_XML = XML_HEAD + (
    '<w:settings xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:view w:val="print"/><w:zoom w:percent="100"/><w:defaultTabStop w:val="720"/>'
    '<w:characterSpacingControl w:val="doNotCompress"/>'
    '<w:compat><w:compatSetting w:name="compatibilityMode" w:uri="http://schemas.microsoft.com/office/word" w:val="15"/>'
    '</w:compat></w:settings>')


def _styles(doc):
    n = doc.normal
    fa = quoteattr(n.font)
    hp = int(round(n.size * 2))
    heads = "".join(
        '<w:style w:type="paragraph" w:styleId="Heading%d"><w:name w:val="heading %d"/>'
        '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:uiPriority w:val="9"/><w:qFormat/>'
        '<w:pPr><w:outlineLvl w:val="%d"/></w:pPr></w:style>' % (i, i, i - 1)
        for i in range(1, 7))
    return XML_HEAD + (
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii=%s w:hAnsi=%s w:cs=%s w:eastAsia=%s/>'
        '<w:sz w:val="%d"/><w:szCs w:val="%d"/><w:lang w:val="en-US"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:widowControl/><w:spacing w:after="0" w:line="240" w:lineRule="auto"/></w:pPr></w:pPrDefault>'
        '</w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
        '%s'
        '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
        '<w:basedOn w:val="Normal"/><w:uiPriority w:val="34"/><w:qFormat/></w:style>'
        '<w:style w:type="table" w:default="1" w:styleId="TableNormal"><w:name w:val="Normal Table"/>'
        '<w:tblPr><w:tblInd w:w="0" w:type="dxa"/><w:tblCellMar><w:top w:w="0" w:type="dxa"/>'
        '<w:left w:w="108" w:type="dxa"/><w:bottom w:w="0" w:type="dxa"/><w:right w:w="108" w:type="dxa"/>'
        '</w:tblCellMar></w:tblPr></w:style>'
        '</w:styles>' % (fa, fa, fa, fa, hp, hp, heads))


def _numbering(doc):
    abstract, nums = [], []
    for ch, num_id in sorted(doc.bullets.items(), key=lambda kv: kv[1]):
        # a bullet character; ("num", format, level text, start value, serial) for a numbered list;
        # ("outline", 9 level texts, 9 start values, serial) for '2.3.4'-style multi-level numbers
        if isinstance(ch, tuple) and ch[0] == "outline":
            levels = [("decimal", ch[1][i], ch[2][i]) for i in range(9)]
        else:
            fmt, text, start = ("bullet", ch, 1) if isinstance(ch, str) else ch[1:4]
            levels = [(fmt, text.replace("%1", "%%%d" % (i + 1)), start) for i in range(9)]
        # the number followed by a space (as printed) rather than a tab
        suff = '<w:suff w:val="space"/>' if isinstance(ch, tuple) and ch[-1] == "space" else ""
        lvls = "".join(
            '<w:lvl w:ilvl="%d"><w:start w:val="%d"/><w:numFmt w:val="%s"/>%s<w:lvlText w:val=%s/>'
            '<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="%d" w:hanging="360"/></w:pPr></w:lvl>'
            % (i, start, fmt, suff, quoteattr(text), 720 * (i + 1)) for i, (fmt, text, start) in enumerate(levels))
        abstract.append('<w:abstractNum w:abstractNumId="%d"><w:multiLevelType w:val="hybridMultilevel"/>%s'
                        '</w:abstractNum>' % (num_id, lvls))
        nums.append('<w:num w:numId="%d"><w:abstractNumId w:val="%d"/></w:num>' % (num_id, num_id))
    return XML_HEAD + ('<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       + "".join(abstract) + "".join(nums) + "</w:numbering>")


def _shape_xml(path, ox, oy, cx, cy):
    """PathItem -> DrawingML custom-geometry shape (coordinates in EMU relative to its box)."""
    e = lambda v, o: max(0, int((v - o) * 12700))
    pts = lambda vals: "".join('<a:pt x="%d" y="%d"/>' % (e(vals[i], ox), e(vals[i + 1], oy))
                               for i in range(0, len(vals), 2))
    body = []
    for sg in path.segs:
        if sg[0] == "m":
            body.append("<a:moveTo>%s</a:moveTo>" % pts(sg[1:]))
        elif sg[0] == "l":
            body.append("<a:lnTo>%s</a:lnTo>" % pts(sg[1:]))
        elif sg[0] == "c":
            body.append("<a:cubicBezTo>%s</a:cubicBezTo>" % pts(sg[1:]))
        else:
            body.append("<a:close/>")
    if body and not body[0].startswith("<a:moveTo>"):
        body.insert(0, "<a:moveTo>%s</a:moveTo>" % pts((ox, oy)))
    fill = '<a:solidFill><a:srgbClr val="%s"/></a:solidFill>' % path.fill if path.fill else "<a:noFill/>"
    ln = ('<a:ln w="%d"><a:solidFill><a:srgbClr val="%s"/></a:solidFill></a:ln>' % (int(path.lw * 12700), path.stroke)
          if path.stroke else "<a:ln><a:noFill/></a:ln>")
    return ('<wps:wsp><wps:cNvSpPr/><wps:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="%d" cy="%d"/></a:xfrm>'
            '<a:custGeom><a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/><a:rect l="0" t="0" r="r" b="b"/>'
            '<a:pathLst><a:path w="%d" h="%d">%s</a:path></a:pathLst></a:custGeom>%s%s</wps:spPr>'
            '<wps:bodyPr/></wps:wsp>' % (cx, cy, cx, cy, "".join(body), fill, ln))


# fonts the converter names that Word rarely has: the font table tells Word what to fall back to
# an empty header/footer: 1pt high, so on a page without margins (a drawing) it takes no room
_EMPTY_P = '<w:p><w:pPr><w:spacing w:before="0" w:after="0" w:line="20" w:lineRule="exact"/><w:rPr><w:sz w:val="2"/></w:rPr></w:pPr></w:p>'

_FONT_FALLBACK = {"Latin Modern Roman": ("Times New Roman", "roman"), "Latin Modern Sans": ("Arial", "swiss"),
                  "Latin Modern Mono": ("Courier New", "modern"),
                  # Office 365's newer default fonts, missing from older Word and other editors
                  "Aptos": ("Calibri", "swiss"), "Aptos Narrow": ("Arial Narrow", "swiss"),
                  "Aptos Display": ("Calibri Light", "swiss")}


def _font_entry(name):
    if name not in _FONT_FALLBACK:
        return "<w:font w:name=%s/>" % quoteattr(name)
    alt, family = _FONT_FALLBACK[name]
    return '<w:font w:name=%s><w:altName w:val=%s/><w:family w:val="%s"/></w:font>' % (quoteattr(name), quoteattr(alt), family)


class DocxWriter:
    def __init__(self, doc):
        self.doc = doc
        self.media = {}   # image bytes -> part name (identical images stored once)
        self.ids = 0
        self.fonts = {doc.normal.font}

    def _hf_part(self, kind, blocks, main, parts):
        """Header/footer part for these blocks; identical parts are written once."""
        tag = "hdr" if kind == "header" else "ftr"
        part = _Part(self)
        xml = XML_HEAD + "<w:%s %s>%s</w:%s>" % (tag, W_NS, part.blocks(blocks or []) or _EMPTY_P, tag)
        key = re.sub(r'(?:wp:docPr|pic:cNvPr) id="\d+"', "", xml)
        if key not in parts:
            name = "%s%d.xml" % (kind, sum(1 for n in parts.values() if n[0].startswith(kind)) + 1)
            parts[key] = (name, xml, part, main.rel(kind, name))
        return parts[key][3]

    def _sect(self, sec, main, parts, cols=None, start="nextPage", head=True):
        """sectPr for a PDF section, or for a part of one (where the page changes between one and
        two columns). Only its first part (head) restarts the page numbering and has the
        first-page header; the others keep them going. cols: the two text columns' edges."""
        first_page = head and (sec.first_header is not None or sec.first_footer is not None)
        refs = ""
        for kind, dflt, first in (("header", sec.header, sec.first_header), ("footer", sec.footer, sec.first_footer)):
            refs += '<w:%sReference w:type="default" r:id="%s"/>' % (kind, self._hf_part(kind, dflt, main, parts))
            if self.doc.even_odd:   # the setting covers every section: one without its own repeats the default
                even = sec.even_header if kind == "header" else sec.even_footer
                refs += '<w:%sReference w:type="even" r:id="%s"/>' % (kind, self._hf_part(kind, dflt if even is None else even, main, parts))
            if first_page:
                refs += '<w:%sReference w:type="first" r:id="%s"/>' % (kind, self._hf_part(kind, first, main, parts))
        mt, mr, mb, ml = sec.margins
        columns = ""
        if cols:
            fl, r1, l2, fr = cols
            columns = ('<w:cols w:num="2" w:space="%d" w:equalWidth="0"><w:col w:w="%d" w:space="%d"/><w:col w:w="%d"/></w:cols>'
                       % (tw(l2 - r1), tw(r1 - fl), tw(l2 - r1), tw(fr - l2)))
        return ('<w:sectPr>%s<w:type w:val="%s"/><w:pgSz w:w="%d" w:h="%d"%s/>'
                '<w:pgMar w:top="%d" w:right="%d" w:bottom="%d" w:left="%d" w:header="%d" w:footer="%d" w:gutter="0"/>'
                '%s%s%s</w:sectPr>'
                % (refs, start, tw(sec.w), tw(sec.h), ' w:orient="landscape"' if sec.w > sec.h else "",
                   tw(mt), tw(mr), tw(mb), tw(ml), tw(sec.header_dist), tw(sec.footer_dist),
                   _pg_num(sec) if head else "",
                   columns, "<w:titlePg/>" if first_page else ""))

    def save(self, path):
        doc = self.doc
        main = _Part(self)
        main.rel("styles", "styles.xml")
        main.rel("settings", "settings.xml")
        main.rel("fontTable", "fontTable.xml")
        if doc.bullets:
            main.rel("numbering", "numbering.xml")
        parts = {}
        body = []
        cur = 0
        prev = None
        cols, start = (doc.blocks[0].cols if doc.blocks else None), "nextPage"   # the open (part of a) section
        head = True   # the open part is the first of its section

        def section_break():
            # an (invisible) paragraph carrying the properties of the section it ends
            body.append("<w:p><w:pPr>%s%s</w:pPr></w:p>" % (_EMPTY_PPR, self._sect(doc.sections[cur], main, parts, cols, start, head)))
        for b in doc.blocks:
            si = doc.page_section[min(b.page0, len(doc.page_section) - 1)]
            if si > cur:
                while si > cur:
                    section_break()
                    cur += 1
                    cols, start, head = None, "nextPage", True
                cols = b.cols
                b.page_break = False
                prev = None
            elif b.cols != cols:   # one column <-> two columns: a new section part, on a new page if the PDF starts one
                section_break()
                cols, start, head = b.cols, ("nextPage" if b.page_break else "continuous"), False
                b.page_break = False
                prev = None
            if isinstance(b, Table) and isinstance(prev, Table):
                body.append(_SEP)
            body.append(main.para(b) if isinstance(b, Para) else main.table(b))
            prev = b
        while cur < len(doc.sections) - 1:
            section_break()
            cur += 1
            cols, start, head = None, "nextPage", True
        body.append(self._sect(doc.sections[cur], main, parts, cols, start, head))
        document = XML_HEAD + "<w:document %s><w:body>%s</w:body></w:document>" % (W_NS, "".join(body))

        exts = {n.rsplit(".", 1)[1] for n in self.media.values()}
        hf_parts = sorted(parts.values())
        ctypes = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                  '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                  '<Default Extension="xml" ContentType="application/xml"/>'
                  + "".join('<Default Extension="%s" ContentType="image/%s"/>' % (e, "svg+xml" if e == "svg" else e) for e in sorted(exts))
                  + '<Override PartName="/word/document.xml" ContentType="%sdocument.main+xml"/>' % CT
                  + '<Override PartName="/word/styles.xml" ContentType="%sstyles+xml"/>' % CT
                  + '<Override PartName="/word/settings.xml" ContentType="%ssettings+xml"/>' % CT
                  + '<Override PartName="/word/fontTable.xml" ContentType="%sfontTable+xml"/>' % CT
                  + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
                  + '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
                  + ('<Override PartName="/word/numbering.xml" ContentType="%snumbering+xml"/>' % CT
                     if doc.bullets else "")
                  + "".join('<Override PartName="/word/%s" ContentType="%s%s+xml"/>' % (p[0], CT, p[0][:6])
                            for p in hf_parts)
                  + "</Types>")
        root_rels = XML_HEAD + (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="%sofficeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="%sextended-properties" Target="docProps/app.xml"/></Relationships>' % (REL, REL))

        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", XML_HEAD + ctypes)
            z.writestr("_rels/.rels", root_rels)
            z.writestr("word/document.xml", document)
            z.writestr("word/_rels/document.xml.rels", main.rels_xml())
            z.writestr("word/styles.xml", _styles(doc))
            z.writestr("word/settings.xml", SETTINGS_XML.replace(
                "<w:characterSpacingControl", "<w:evenAndOddHeaders/><w:characterSpacingControl") if doc.even_odd else SETTINGS_XML)
            z.writestr("word/fontTable.xml", XML_HEAD + '<w:fonts xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                       + "".join(_font_entry(f) for f in sorted(self.fonts)) + "</w:fonts>")
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            z.writestr("docProps/core.xml", XML_HEAD + (
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
                'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                '<dc:title>%s</dc:title><dc:creator>%s</dc:creator>'
                '<dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created>'
                '<dcterms:modified xsi:type="dcterms:W3CDTF">%s</dcterms:modified></cp:coreProperties>'
                % (_t(doc.title or ""), _t(doc.author or ""), now, now)))
            z.writestr("docProps/app.xml", XML_HEAD + (
                '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                '<Application>pdf_to_docx</Application><Pages>%d</Pages></Properties>' % len(doc.page_section)))
            if doc.bullets:
                z.writestr("word/numbering.xml", _numbering(doc))
            for name, xml, part, _ in hf_parts:
                z.writestr("word/" + name, xml)
                if part.rels:
                    z.writestr("word/_rels/%s.rels" % name, part.rels_xml())
            for data, name in self.media.items():
                z.writestr("word/media/" + name, data)
