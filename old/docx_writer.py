"""Minimal pure-stdlib DOCX builder. A .docx is just a zip of XML parts, so
this writes them by hand with zipfile + string templates. No python-docx.
"""
import re
import zipfile
from xml.sax.saxutils import escape as _escape

_INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _esc(text):
    return _escape(_INVALID_XML.sub("", text))

EMU_PER_PT = 12700

CONTENT_TYPES_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
)

ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/></Relationships>'
)

STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1">'
    '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2">'
    '<w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
    '<w:pPr><w:spacing w:before="200" w:after="100"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="26"/></w:rPr></w:style>'
    "</w:styles>"
)


def _para(text, style=None, bold=False, italic=False, size=None):
    pstyle = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    rpr_bits = []
    if bold:
        rpr_bits.append("<w:b/>")
    if italic:
        rpr_bits.append("<w:i/>")
    if size:
        half_pt = max(1, int(round(size * 2)))
        rpr_bits.append(f'<w:sz w:val="{half_pt}"/>')
    rpr = f"<w:rPr>{''.join(rpr_bits)}</w:rPr>" if rpr_bits else ""
    return f'<w:p>{pstyle}<w:r>{rpr}<w:t xml:space="preserve">{_esc(text)}</w:t></w:r></w:p>'


class DocxWriter:
    def __init__(self):
        self.body = []
        self.media = []  # (filename, content_type, bytes)
        self._img_count = 0
        self.header_text = None
        self.footer_text = None

    def add_heading(self, text, level=1):
        self.body.append(_para(text, "Heading1" if level <= 1 else "Heading2"))

    def add_paragraph(self, text, bold=False, italic=False, size=None):
        self.body.append(_para(text, bold=bold, italic=italic, size=size))

    def add_page_break(self):
        self.body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')

    def add_table(self, rows):
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        colw = max(1, 9000 // ncols)
        grid = "".join(f'<w:gridCol w:w="{colw}"/>' for _ in range(ncols))
        trs = []
        for row in rows:
            cells = []
            for i in range(ncols):
                text = row[i] if i < len(row) else ""
                cells.append(
                    f'<w:tc><w:tcPr><w:tcW w:w="{colw}" w:type="dxa"/></w:tcPr>'
                    f'<w:p><w:r><w:t xml:space="preserve">{_esc(text)}</w:t></w:r></w:p></w:tc>'
                )
            trs.append(f"<w:tr>{''.join(cells)}</w:tr>")
        borders = "".join(
            f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
            for side in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        self.body.append(
            f'<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/>'
            f"<w:tblBorders>{borders}</w:tblBorders></w:tblPr>"
            f"<w:tblGrid>{grid}</w:tblGrid>{''.join(trs)}</w:tbl>"
        )

    def add_image(self, data: bytes, ext: str, width_pt=200.0, height_pt=200.0):
        self._img_count += 1
        idx = self._img_count
        filename = f"image{idx}.{ext}"
        ctype = "image/jpeg" if ext in ("jpg", "jpeg") else "image/png"
        self.media.append((filename, ctype, data, idx))
        rid = f"rIdImg{idx}"
        emu_w, emu_h = int(width_pt * EMU_PER_PT), int(height_pt * EMU_PER_PT)
        self.body.append(
            "<w:p><w:r><w:drawing>"
            f'<wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{emu_w}" cy="{emu_h}"/>'
            f'<wp:docPr id="{idx}" name="{filename}"/>'
            "<a:graphic><a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
            "<pic:pic>"
            f'<pic:nvPicPr><pic:cNvPr id="{idx}" name="{filename}"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{emu_w}" cy="{emu_h}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
        )
        return rid, filename

    def set_header(self, text):
        self.header_text = text

    def set_footer(self, text):
        self.footer_text = text

    def save(self, path):
        rels = ['<Relationship Id="rIdStyles" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                'Target="styles.xml"/>']
        extra_types = []
        sect_refs = ""
        if self.header_text:
            rels.append('<Relationship Id="rIdHeader1" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" '
                        'Target="header1.xml"/>')
            extra_types.append('<Override PartName="/word/header1.xml" '
                               'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>')
            sect_refs += '<w:headerReference w:type="default" r:id="rIdHeader1"/>'
        if self.footer_text:
            rels.append('<Relationship Id="rIdFooter1" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" '
                        'Target="footer1.xml"/>')
            extra_types.append('<Override PartName="/word/footer1.xml" '
                               'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>')
            sect_refs += '<w:footerReference w:type="default" r:id="rIdFooter1"/>'
        used_exts = set()
        for filename, ctype, _, idx in self.media:
            ext = filename.rsplit(".", 1)[-1]
            used_exts.add((ext, ctype))
            rels.append(
                f'<Relationship Id="rIdImg{idx}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                f'Target="media/{filename}"/>'
            )
        content_types = CONTENT_TYPES_HEAD
        for ext, ctype in used_exts:
            content_types += f'<Default Extension="{ext}" ContentType="{ctype}"/>'
        content_types += (
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        )
        content_types += "".join(extra_types) + "</Types>"

        document_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(rels) + "</Relationships>"
        )

        body_xml = "".join(self.body) + f"<w:sectPr>{sect_refs}</w:sectPr>"
        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            "<w:document "
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f"<w:body>{body_xml}</w:body></w:document>"
        )

        header_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"{_para(self.header_text or '')}</w:hdr>"
        )
        footer_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"{_para(self.footer_text or '')}</w:ftr>"
        )

        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", content_types)
            z.writestr("_rels/.rels", ROOT_RELS)
            z.writestr("word/document.xml", document_xml)
            z.writestr("word/styles.xml", STYLES_XML)
            z.writestr("word/_rels/document.xml.rels", document_rels)
            if self.header_text:
                z.writestr("word/header1.xml", header_xml)
            if self.footer_text:
                z.writestr("word/footer1.xml", footer_xml)
            for filename, _, data, _ in self.media:
                z.writestr(f"word/media/{filename}", data)
