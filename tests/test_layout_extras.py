"""Untagged numbered lists and borderless tables, sideways pages and text, pictures at any angle."""
import io
import math
import re
import zipfile

from pdfbuild import stream, write_pdf

import p2d


def untagged(content, size=b"612 842"):
    img = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0])
    return write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + size + b"] /Contents 4 0 R"
           b" /Resources << /Font << /F1 5 0 R >> /XObject << /Im1 6 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        6: b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB"
           b" /BitsPerComponent 8 /Length %d >>\nstream\n" % len(img) + img + b"\nendstream",
    })


def parts(pdf):
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(pdf)))
    return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.endswith(".xml")}


def text(xml):
    return re.sub(r"<[^>]+>", "", xml)


def line(x, y, s):
    return b"BT /F1 11 Tf %d %d Td (%s) Tj ET\n" % (x, y, s)


def test_numbered_list_becomes_word_numbering():
    body = b"".join(line(72, y, s) for y, s in ((760, b"1. First item of the list"), (735, b"2. Second item of the list"),
                                                  (710, b"3. Third item of the list")))
    x = parts(untagged(body))
    assert x["word/document.xml"].count("<w:numPr>") == 3
    assert "First item" in text(x["word/document.xml"]) and "1. First" not in text(x["word/document.xml"])
    num = x["word/numbering.xml"]
    assert 'w:numFmt w:val="decimal"' in num and 'w:lvlText w:val="%1."' in num and 'w:start w:val="1"' in num


def test_letters_and_roman_numerals():
    body = b"".join(line(72, y, s) for y, s in ((760, b"(i) one thing here"), (735, b"(ii) another thing here"),
                                                  (680, b"a\\) first letter item"), (655, b"b\\) second letter item")))
    num = parts(untagged(body))["word/numbering.xml"]
    assert 'w:val="lowerRoman"' in num and 'w:val="lowerLetter"' in num and 'w:lvlText w:val="(%1)"' in num


def test_columns_without_lines_become_a_borderless_table():
    rows = ((650, b"Item", b"Quantity", b"Price"), (630, b"Cement", b"20 bags", b"7000"),
            (610, b"Steel rods", b"5 tonnes", b"325000"), (590, b"Sand", b"3 trucks", b"18000"))
    body = b"".join(line(72, y, a) + line(260, y, b) + line(420, y, c) for y, a, b, c in rows)
    doc = parts(untagged(body))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 4 and doc.count("<w:tc>") == 12
    assert "<w:tblBorders>" not in doc and 'w:val="single"' not in doc
    assert ">Steel rods<" in doc and ">325000<" in doc


def test_sideways_page_is_turned_upright():
    # every line runs up the page (text matrix turned 90 degrees anticlockwise)
    body = b"".join(b"BT /F1 11 Tf 0 1 -1 0 %d 80 Tm (Line %d of a landscape form printed sideways) Tj ET\n" % (100 + 20 * i, i)
                    for i in range(6))
    doc = parts(untagged(body))["word/document.xml"]
    assert 'w:orient="landscape"' in doc and "Line 3 of a landscape form" in text(doc)
    assert "textDirection" not in doc and 'vert="vert' not in doc


def test_single_sideways_line_becomes_vertical_text_box():
    body = b"".join(line(72, 760 - 20 * i, b"Ordinary horizontal body text, line %d." % i) for i in range(8))
    body += b"BT /F1 11 Tf 0 1 -1 0 560 300 Tm (Margin note) Tj ET\n"
    doc = parts(untagged(body))["word/document.xml"]
    assert 'vert="vert270"' in doc and "Margin note" in text(doc)


def test_picture_at_any_angle_keeps_its_angle():
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    body = line(72, 760, b"A picture turned by thirty degrees follows.")
    body += b"q %.4f %.4f %.4f %.4f 200 400 cm /Im1 Do Q\n" % (100 * c, 100 * s, -60 * s, 60 * c)
    doc = parts(untagged(body))["word/document.xml"]
    rot = int(re.search(r'<a:xfrm rot="(\d+)"', doc).group(1))
    assert rot == 330 * 60000   # 30 degrees anticlockwise = 330 clockwise
    assert re.search(r'<a:ext cx="%d" cy="%d"/>' % (100 * 12700, 60 * 12700), doc)


def test_label_and_text_in_separate_pieces():
    body = b"".join(b"BT /F1 11 Tf 72 %d Td (%d.) Tj ( The item number %d) Tj ET\n" % (760 - 25 * i, i + 1, i + 1) for i in range(3))
    doc = text(parts(untagged(body))["word/document.xml"])
    assert "The item number 2" in doc and "2." not in doc


def test_line_under_repeated_header_is_kept():
    # an untagged three-page PDF: a header line and a rule under it on every page, body text below
    page = b"BT /F1 9 Tf 72 800 Td (ACME LTD.) Tj ET 0.5 w 72 790 m 540 790 l S\n"
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [3 0 R 6 0 R 8 0 R] /Count 3 >>",
            5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"}
    for num, body in ((3, b"First page body text."), (6, b"Second page body text."), (8, b"Third page body text.")):
        objs[num] = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents %d 0 R" \
                    b" /Resources << /Font << /F1 5 0 R >> >> >>" % (num + 1)
        objs[num + 1] = stream(page + line(72, 700, body))
    x = parts(write_pdf(objs))
    hdr = next(v for k, v in x.items() if k.startswith("word/header") and "ACME" in v)
    assert "<w:pBdr>" in hdr and "ACME" not in x["word/document.xml"]


def test_text_the_tag_tree_does_not_reference_is_kept():
    # MCID 1 is drawn on the page, but no structure element points to it (broken tags)
    content = (b"/P <</MCID 0>> BDC BT /F1 11 Tf 72 760 Td (Tagged first paragraph.) Tj ET EMC\n"
               b"/P <</MCID 1>> BDC BT /F1 11 Tf 72 730 Td (Orphan second paragraph.) Tj ET EMC\n"
               b"/P <</MCID 2>> BDC BT /F1 11 Tf 72 700 Td (Tagged third paragraph.) Tj ET EMC\n")
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 10 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        10: b"<< /Type /StructTreeRoot /K 11 0 R >>",
        11: b"<< /Type /StructElem /S /Document /K [12 0 R 13 0 R] >>",
        12: b"<< /Type /StructElem /S /P /Pg 3 0 R /K 0 >>",
        13: b"<< /Type /StructElem /S /P /Pg 3 0 R /K 2 >>",
    })
    doc = text(parts(pdf)["word/document.xml"])
    assert doc.index("Tagged first") < doc.index("Orphan second") < doc.index("Tagged third")


def ruled(rows_with_lines, bar_row):
    """Untagged 3-column grid; on `bar_row` the column lines are 'I' letters instead (OCR)."""
    xs, top, h = (72, 200, 330, 460), 700, 20
    body = b"0.5 w %d %d m %d %d l S\n" % (xs[0], top, xs[-1], top)
    for r in range(rows_with_lines + 1):
        y = top - (r + 1) * h
        body += b"%d %d m %d %d l S\n" % (xs[0], y, xs[-1], y)
        for c, x in enumerate(xs):
            if r == bar_row:
                body += b"BT /F1 14 Tf %d %d Td (I) Tj ET\n" % (x + 2, y + 5)
            else:
                body += b"%d %d m %d %d l S\n" % (x, y, x, y + h)
        for c in range(3):
            label = b"I" if (r, c) == (0, 0) else b"Cell %d %d" % (r, c)
            body += b"BT /F1 10 Tf %d %d Td (%s) Tj ET\n" % (xs[c] + 8, y + 6, label)
    return untagged(body)


def test_ocr_letters_standing_in_for_table_lines():
    doc = parts(ruled(4, 2))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 5   # one grid, not split at the letter row
    assert ">I<" in doc   # the roman 'I' written in a cell (its line is drawn) stays text


def test_form_with_only_vertical_lines_becomes_table():
    # tagged rows "1 <gap> Sl No" given as plain paragraphs; the form's columns are drawn as
    # vertical lines only (GFR register forms)
    rows = [b"Sl No", b"Policy No.", b"Designation", b"April"]
    content = b"0.5 w 100 500 m 100 700 l S 128 500 m 128 700 l S 300 500 m 300 700 l S\n"
    kids = []
    for i, label in enumerate(rows):
        y = 680 - 25 * i
        content += b"/P <</MCID %d>> BDC BT /F1 10 Tf 105 %d Td (%d) Tj ET BT /F1 10 Tf 133 %d Td (%s) Tj ET EMC\n" % (i, y, i + 1, y, label)
        kids.append(b"<< /Type /StructElem /S /P /Pg 3 0 R /K %d >>" % i)
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 10 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        10: b"<< /Type /StructTreeRoot /K 11 0 R >>",
        11: b"<< /Type /StructElem /S /Document /K [" + b" ".join(kids) + b"] >>",
    })
    doc = parts(pdf)["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 4 and doc.count("<w:tc>") == 8
    assert ">3 <" in doc or ">3<" in doc
    assert doc.count('<w:left w:val="single"') == 8   # the drawn column lines on every row


def test_tilted_picture_keeps_its_crop():
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    body = line(72, 760, b"A clipped picture turned by thirty degrees follows.")
    # clip to a box covering the lower part of the turned picture, then draw it
    body += b"q 150 380 200 60 re W n %.4f %.4f %.4f %.4f 200 400 cm /Im1 Do Q\n" % (100 * c, 100 * s, -60 * s, 60 * c)
    doc = parts(untagged(body))["word/document.xml"]
    assert int(re.search(r'<a:xfrm rot="(\d+)"', doc).group(1)) == 330 * 60000
    assert "<a:srcRect" in doc   # the clip is applied in the picture's own coordinates
    cx, cy = map(int, re.search(r'<pic:spPr><a:xfrm[^>]*><a:off x="0" y="0"/><a:ext cx="(\d+)" cy="(\d+)"/>', doc).groups())
    assert cx * cy < 100 * 60 * 12700 * 12700   # only the visible part is placed
    # the clip runs across the turned picture diagonally: the picture is cut to it
    pts = [(int(x), int(y)) for x, y in re.findall(r'<a:pt x="(\d+)" y="(\d+)"/>', doc)]
    assert "<a:custGeom>" in doc and all(0 <= v <= 100000 for p in pts for v in p)
    assert len(pts) == 3   # here the visible part is a triangle: the clip's top edge across the picture


def test_text_turned_to_any_angle_becomes_turned_text_box():
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    body = b"".join(line(72, 760 - 20 * i, b"Ordinary horizontal body text, line %d." % i) for i in range(6))
    body += b"BT /F1 14 Tf %.4f %.4f %.4f %.4f 150 400 Tm (APPROVED COPY) Tj ET\n" % (c, s, -s, c)   # 30 deg up
    body += b"BT /F1 12 Tf -1 0 0 -1 400 300 Tm (Upside down) Tj ET\n"
    doc = parts(untagged(body))["word/document.xml"]
    rots = sorted(int(r) for r in re.findall(r'<wps:spPr><a:xfrm rot="(\d+)"', doc))
    assert rots == [180 * 60000, 330 * 60000]   # 30 deg anticlockwise = 330 clockwise
    assert "APPROVED COPY" in text(doc) and "Upside down" in text(doc)


def test_wrapped_cell_text_stays_in_its_row():
    rows = ((650, b"Item", b"Description", b"Price"), (630, b"Cement", b"Portland cement in 50 kg bags,", b"7000"),
            (618, None, b"delivered to site", None), (598, b"Steel rods", b"TMT bars 12 mm", b"325000"),
            (578, b"Sand", b"River sand, washed", b"18000"))
    body = b""
    for y, a, b, c in rows:
        body += (line(72, y, a) if a else b"") + line(200, y, b) + (line(440, y, c) if c else b"")
    doc = parts(untagged(body))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 4   # the wrapped line joins the Cement row
    cement = re.search(r"<w:tr>(?:(?!</w:tr>).)*Cement.*?</w:tr>", doc, re.S).group()
    assert "delivered to site" in text(cement)
    # a wrapped line that does not start at the column (indented in its cell) joins its row too
    body = body.replace(line(200, 618, b"delivered to site"), line(215, 618, b"delivered to site"))
    doc = parts(untagged(body))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 4


def test_outline_numbers_become_multilevel_numbering():
    labels = (b"5.1 Scope of work here", b"5.1.1 First detail here", b"5.1.2 Second detail here",
              b"5.2 Next section here", b"5.2.1 Its first detail", b"6.1 Another part here", b"12.000 bags of cement")
    body = b"".join(line(72, 760 - 30 * i, t) for i, t in enumerate(labels))
    x = parts(untagged(body))
    doc, num = x["word/document.xml"], x["word/numbering.xml"]
    assert doc.count("<w:numPr>") == 6 and "12.000 bags" in text(doc)   # an amount is not a number label
    assert "Scope of work" in text(doc) and "5.1 Scope" not in text(doc)
    assert 'w:lvlText w:val="%1.%2"' in num and 'w:lvlText w:val="%1.%2.%3"' in num
    # the first list starts at 5.1; 6.1 does not follow 5.2.1 in it, so a second list starts there
    assert re.findall(r'<w:lvl w:ilvl="0"><w:start w:val="(\d+)"', num) == ["5", "6"]


def three_pages(contents, imgs):
    """A 3-page untagged PDF; page i draws picture object imgs[i] (2x2 RGB bytes) through /Im1."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>",
            9: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"}
    for i, (body, img) in enumerate(zip(contents, imgs)):
        objs[3 + i] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents %d 0 R /Resources"
                       b" << /Font << /F1 9 0 R >> /XObject << /Im1 %d 0 R >> >> >>" % (10 + i, 20 + img[0]))
        objs[10 + i] = stream(body)
        objs[20 + img[0]] = (b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB"
                             b" /BitsPerComponent 8 /Length 12 >>\nstream\n" + img[1] + b"\nendstream")
    return write_pdf(objs)


def test_watermark_goes_behind_the_text_but_scan_pages_stay():
    picture = b"q 400 0 0 250 100 300 cm /Im1 Do Q\n"
    # the same picture under the text on every page: a watermark, behind the text from the header/footer
    pages = [picture + b"".join(line(72, 760 - 22 * k, b"Page %s says something different on line %d" % (w, k))
                                for k in range(30)) for w in (b"one", b"two", b"three")]
    x = parts(three_pages(pages, [(0, bytes(range(12)))] * 3))
    hf = next(v for k, v in x.items() if ("footer" in k or "header" in k) and "pic:pic" in v)
    assert 'behindDoc="1"' in hf and '<wp:positionV relativeFrom="page">' in hf
    assert "txbxContent" not in x["word/document.xml"]   # the text stays text, not boxes on the picture
    assert all(int(b) < 1000 for b in re.findall(r'w:before="(\d+)"', hf))   # it stays short
    # a scan: a different picture on each page, no text -- every page keeps its own picture
    scans = [(k, bytes([k * 40] * 12)) for k in range(3)]
    x = parts(three_pages([picture] * 3, scans))
    assert x["word/document.xml"].count("<pic:pic>") == 3


def test_text_turned_in_a_table_cell_stays_turned():
    c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
    grid = b"0.8 w 72 500 m 472 500 l S 72 560 m 472 560 l S 72 620 m 472 620 l S "
    grid += b"72 500 m 72 620 l S 272 500 m 272 620 l S 472 500 m 472 620 l S\n"
    body = grid + line(80, 600, b"Remarks") + line(280, 600, b"Status")
    body += line(80, 530, b"Checked on site")
    body += b"BT /F1 12 Tf %.4f %.4f %.4f %.4f 300 515 Tm (APPROVED) Tj ET\n" % (c, s, -s, c)   # a stamp, 30 deg
    doc = parts(untagged(body))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1
    cell = re.search(r"<w:tc>(?:(?!</w:tc>).)*APPROVED.*?</w:tc>", doc, re.S).group()
    assert '<a:xfrm rot="%d"' % (330 * 60000) in cell and '<wp:positionH relativeFrom="column">' in cell


def test_two_lines_of_three_columns_are_a_table_but_two_columns_stay_text():
    three = line(72, 650, b"Item") + line(260, 650, b"Quantity") + line(420, 650, b"Price")
    three += line(72, 630, b"Cement") + line(260, 630, b"20 bags") + line(420, 630, b"7000")
    doc = parts(untagged(three))["word/document.xml"]
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tr>") == 2
    two = line(72, 650, b"Place") + line(300, 650, b"Signature") + line(72, 630, b"Date") + line(300, 630, b"Name")
    assert "<w:tbl>" not in parts(untagged(two))["word/document.xml"]   # label / value pairs: tabbed text


def test_text_flows_on_and_a_new_page_starts_only_after_a_part_ends():
    # the first page ends a few lines short of its bottom (its next paragraph did not fit there)
    full = b"".join(line(72, 800 - 20 * k, b"Line %d nearly fills the first page, ending a little early." % k) for k in range(34))
    second = b"".join(line(72, 800 - 20 * k, b"Second %s, the page continues the text." % w) for k, w in enumerate((b"alpha", b"beta", b"gamma")))
    third = b"".join(line(72, 800 - 20 * k, b"Third %s, a new part on a fresh page." % w) for k, w in enumerate((b"one", b"two", b"three")))
    doc = parts(three_pages([full, second, third], [(0, bytes(12))] * 3))["word/document.xml"]
    paras = re.findall(r"<w:p>.*?</w:p>", doc, re.S)
    at = lambda s: next(p for p in paras if s in p)
    assert "<w:pageBreakBefore/>" not in at("Second alpha")   # page 1 was (nearly) full: the text flows on
    assert "<w:pageBreakBefore/>" in at("Third one")   # page 2 ended with most of it blank: a new part


def test_row_split_by_a_page_break_inside_one_table_is_one_row():
    from p2d.layout.tagged_tables import _join_split_rows
    from p2d.model import Cell, Fmt, Para, Run, Table

    def cell(text, page, bold=False):
        p = Para([Run(text, Fmt("Arial", 11, bold, False, None, False, None))] if text else [])
        p.page0 = p.page1 = page
        return Cell([p])
    rows = [[cell("C5.10", 1), cell("Certification", 1), cell("BIS", 1)],
            [cell("C5.11", 1), cell("Collaboration", 1), cell("Display inputs anywhere on the", 1)],
            [cell("", 2), cell("", 2), cell("screen (Quad View, Dual View).", 2)],    # the rest of C5.11
            [cell("", 2), cell("Make", 2), cell("To be specified", 2)],               # a sub-row: same page
            [cell("C5.12", 2), cell("Touch", 2), cell("Yes", 2)],
            [cell("", 3), cell("EFFICIENCY", 3, bold=True), cell("", 3)]]             # a heading row
    t = Table(rows, [40, 120, 200], 0, 0, set())
    t.page0, t.page1 = 1, 3
    _join_split_rows(t)
    texts = [[c.blocks[-1].text() if c.blocks else "" for c in r] for r in t.rows]
    assert len(t.rows) == 5 and "screen (Quad View" in t.rows[1][2].blocks[-1].text()
    assert texts[2][1] == "Make" and texts[4][1] == "EFFICIENCY"


def test_two_column_page_becomes_a_two_column_section():
    # a title across the page, then two columns of text tagged row by row (left, right, left, ...)
    content, kids, objs = b"", [], {}
    items = [(230, 780, b"Chapter One Title")] + [
        (x, 740 - 24 * i, b"%s column line %02d with words" % (side, i)) for i in range(12)
        for x, side in ((72, b"Left"), (320, b"Right"))]
    for n, (x, y, s) in enumerate(items):
        content += b"/P <</MCID %d>> BDC " % n + line(x, y, s) + b"EMC\n"
        objs[20 + n] = b"<< /Type /StructElem /S /P /Pg 3 0 R /K %d >>" % n
        kids.append(b"%d 0 R" % (20 + n))
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 10 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        10: b"<< /Type /StructTreeRoot /K 11 0 R >>",
        11: b"<< /Type /StructElem /S /Document /K [" + b" ".join(kids) + b"] >>",
        **objs,
    })
    xml = parts(pdf)["word/document.xml"]
    doc = text(xml)
    assert doc.index("Chapter One") < doc.index("Left column line 00") < doc.index("Left column line 11") \
        < doc.index("Right column line 00") < doc.index("Right column line 11")
    assert "<w:tbl>" not in xml and xml.count('w:num="2"') == 1
    # the title's part ends with a section break; the columns start on the same page
    assert xml.count("<w:sectPr") == 2 and xml.rindex("Chapter One") < xml.index("<w:sectPr") < xml.index("Left column line 00")
    assert '<w:type w:val="continuous"/>' in xml[xml.rindex("<w:sectPr"):]


def test_footnote_tagged_inside_its_reference_does_not_split_the_sentence():
    # Word tags a footnote inside its reference mark: P > Link > Note > P, drawn at the page foot
    content = (b"/P <</MCID 0>> BDC " + line(72, 760, b"Repairs cost up to sixty lakhs") + b"EMC\n"
               b"/Span <</MCID 1>> BDC " + line(232, 760, b"3") + b"EMC\n"
               b"/P <</MCID 2>> BDC " + line(240, 760, b"after the due procedure.") + b"EMC\n"
               b"/P <</MCID 3>> BDC " + line(72, 60, b"3 Amended vide office memorandum.") + b"EMC\n")
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 10 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        10: b"<< /Type /StructTreeRoot /K 11 0 R /RoleMap << /Footnote /Note >> >>",
        11: b"<< /Type /StructElem /S /Document /K [12 0 R] >>",
        12: b"<< /Type /StructElem /S /P /Pg 3 0 R /K [0 13 0 R 2] >>",
        13: b"<< /Type /StructElem /S /Link /Pg 3 0 R /K [14 0 R 15 0 R] >>",
        14: b"<< /Type /StructElem /S /Span /Pg 3 0 R /K 1 >>",
        15: b"<< /Type /StructElem /S /Footnote /Pg 3 0 R /K 16 0 R >>",
        16: b"<< /Type /StructElem /S /P /Pg 3 0 R /K 3 >>",
    })
    paras = [text(p) for p in re.findall(r"<w:p>.*?</w:p>", parts(pdf)["word/document.xml"]) if text(p).strip()]
    assert paras[0].startswith("Repairs") and "due procedure" in paras[0] and "Amended" not in paras[0]
    assert any(p.startswith("3 Amended") for p in paras[1:])


def test_tree_of_one_figure_per_page_is_read_from_the_layout():
    # macOS re-saves tag a whole page as one Figure: no paragraphs or lists to go by
    content = b"/Figure <</MCID 0>> BDC " + line(72, 760, b"1. First item") + line(72, 740, b"2. Second item") + b"EMC\n"
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 10 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        10: b"<< /Type /StructTreeRoot /K 11 0 R /RoleMap << /Article /Art >> >>",
        11: b"<< /Type /StructElem /S /Document /K 12 0 R >>",
        12: b"<< /Type /StructElem /S /Article /K 13 0 R >>",
        13: b"<< /Type /StructElem /S /Figure /Pg 3 0 R /K 0 >>",
    })
    assert not p2d.converter.build_document(pdf).tagged


def test_list_items_with_hanging_indent_stay_apart():
    # wrapped items hang under their text; a one-line item may end in a comma
    body = b"".join(line(x, y, s) for x, y, s in (
        (90, 760, b"a\\) The procurement was satisfactorily advertised and enough time was given for"),
        (108, 746, b"the submission of bids by all of the interested parties in the given manner."),
        (90, 732, b"b\\) The qualification criteria were not unduly restrictive,"),
        (90, 718, b"c\\) Prices are reasonable in comparison to market rates.")))
    doc = parts(untagged(body))["word/document.xml"]
    assert doc.count("<w:numPr>") == 3 and "b) " not in text(doc) and "c) " not in text(doc)


def test_highlight_annotation_shades_the_words_it_covers():
    content = line(72, 760, b"Only the middle words are marked here")
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Annots [6 0 R]"
           b" /Resources << /Font << /F1 5 0 R >> >> >>",
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        # over "middle words" (Helvetica 11: x 116..183)
        6: b"<< /Type /Annot /Subtype /Highlight /C [1 1 0] /Rect [115 756 185 772]"
           b" /QuadPoints [115 772 185 772 115 756 185 756] >>",
    })
    doc = parts(pdf)["word/document.xml"]
    shaded = re.findall(r'<w:shd w:val="clear" w:color="auto" w:fill="FFFF00"/>.*?<w:t[^>]*>([^<]*)', doc)
    assert [t.strip() for t in shaded] == ["middle words"]
    # an underline annotation underlines them in its colour instead
    red = pdf.replace(b"/Highlight /C [1 1 0]", b"/Underline /C [1 0 0]")
    doc = parts(red)["word/document.xml"]
    lined = re.findall(r'<w:u w:val="single" w:color="FF0000"/>.*?<w:t[^>]*>([^<]*)', doc)
    assert [t.strip() for t in lined] == ["middle words"] and "w:shd" not in doc


def untagged_img():
    img = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0])
    return (b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB"
            b" /BitsPerComponent 8 /Length %d >>\nstream\n" % len(img) + img + b"\nendstream")


def n_pages(contents, size=b"612 842"):
    """An untagged PDF with one page per content stream (Helvetica as /F1)."""
    n = len(contents)
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            2: b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (10 + 2 * i) for i in range(n)), n),
            3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            4: untagged_img()}
    for i, body in enumerate(contents):
        objs[10 + 2 * i] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + size + b"] /Contents %d 0 R"
                            b" /Resources << /Font << /F1 3 0 R >> /XObject << /Im1 4 0 R >> >> >>" % (11 + 2 * i))
        objs[11 + 2 * i] = stream(body)
    return write_pdf(objs)


def test_untagged_two_column_page_reads_down_each_column():
    body = line(230, 790, b"Glossary of Terms")
    for i in range(14):
        body += line(72, 750 - 16 * i, b"Left entry %02d with a few more words" % i)
        body += line(320, 750 - 16 * i, b"Right entry %02d with a few more words" % i)
    doc = parts(n_pages([body]))["word/document.xml"]
    t = text(doc)
    assert t.index("Glossary") < t.index("Left entry 00") < t.index("Left entry 13") < t.index("Right entry 00")
    assert doc.count('w:num="2"') == 1 and '<w:br w:type="column"/>' in doc   # the right column starts as the PDF's does


def test_alternating_headers_become_odd_and_even_page_headers():
    # the book title on odd pages, the chapter on even ones; page numbers in roman numerals
    romans = [b"i", b"ii", b"iii", b"iv", b"v", b"vi", b"vii", b"viii"]
    pages = []
    for k in range(8):
        head = b"Book Title Here" if k % 2 == 0 else b"Chapter One Name" if k < 7 else b"Chapter Two Name"
        pages.append(line(72, 800, head) + line(300, 40, romans[k]) +
                     b"".join(line(72, 740 - 20 * j, b"Body text %d of page %d goes here." % (j, k)) for j in range(5)))
    x = parts(n_pages(pages))
    doc = x["word/document.xml"]
    assert "<w:evenAndOddHeaders/>" in x["word/settings.xml"]
    assert doc.count("<w:sectPr") == 2 and 'w:type="even"' in doc   # a new section where the chapter changes
    assert "Chapter One" not in text(doc) and "Book Title" not in text(doc)
    assert 'w:fmt="lowerRoman"' in doc and any("PAGE" in v for k, v in x.items() if "footer" in k)


def test_page_drawn_without_text_becomes_one_figure():
    boxes = b"".join(b"%d %d 30 30 re f\n" % (72 + 40 * c, 600 + 40 * r) for r in range(3) for c in range(4))
    doc = parts(untagged(boxes))["word/document.xml"]
    # boxes drawn one after another in one colour: one shape of all twelve
    assert "<w:tbl>" not in doc and doc.count("<wps:wsp>") == 1 and doc.count("<a:moveTo>") == 12


def test_blank_page_stays_a_blank_page():
    # a book's title page, its blank back, then the text: the text starts on the third page
    doc = parts(n_pages([line(220, 600, b"Title Page"), b"", line(72, 760, b"Text of the third page.")]))["word/document.xml"]
    assert doc.count("<w:pageBreakBefore/>") == 2


def test_spaced_glossary_entries_and_items_after_a_colon_stay_apart():
    # entries 18pt apart, their wrapped lines 14pt; the first term's gap does not split an entry
    body, y = b"", 760
    for term in (b"DMI&SP", b"DoE", b"DP", b"EMD"):
        body += line(72, y, term) + line(130, y, b"Domestically Manufactured Iron and Steel Products of the Goods Policy and") + \
            line(72, y - 14, b"the rest of the entry")
        y -= 32
    body += line(72, y, b"Award is made as per the following procedure:") + line(72, y - 14, b"i\\) the lowest bid is L1.")
    t = [p for p in re.findall(r"<w:p>.*?</w:p>", parts(untagged(body))["word/document.xml"]) if text(p).strip()]
    assert len(t) == 6 and all("rest of the entry" in text(p) for p in t[:4]) and "lowest" not in text(t[4])


def test_engineering_drawing_becomes_one_svg_picture():
    # a sheet of valve symbols (slanted strokes) with tag labels: kept as drawn, as one picture
    body = b"".join(b"%d %d m %d %d l S\n" % (x, y, x + 12, y + 12) for x in range(40, 560, 26) for y in range(60, 800, 50))
    body += b"".join(line(40 + 130 * k, 52, b"V-10%d" % k) for k in range(4))
    x = parts(untagged(body))
    doc = x["word/document.xml"]
    assert "svgBlip" in doc and doc.count("<w:drawing>") == 1 and "V-10" not in text(doc)
    assert 'Extension="svg" ContentType="image/svg+xml"' in x["[Content_Types].xml"]
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(untagged(body))))
    svg = next(z.read(n).decode() for n in z.namelist() if n.endswith(".svg"))
    assert "V-102" in svg and svg.count("<path") == 300


def test_drawing_keeps_cad_line_styles_viewport_clip_and_markups():
    # what CAD exporters write: dashed hidden lines, round caps (ExtGState), an even-odd symbol,
    # model space clipped to a viewport, a pattern hatch, and a reviewer's markup box
    body = b"".join(b"%d %d m %d %d l S\n" % (x, y, x + 12, y + 12) for x in range(40, 560, 26) for y in range(60, 800, 50))
    body += b"q [6 3] 0 d /GS1 gs 50 30 m 500 30 l S Q\n"
    body += b"30 30 m 40 30 l 40 40 l h b\n"   # AutoCAD closes, then close-fills: one Z, Word stops at "ZZ"
    body += b"0 0 m 20 0 l 20 20 l h 5 5 m 15 5 l 15 15 l h f*\n"
    body += b"q 0 0 200 200 re W n 100 100 m 400 100 l S Q\n"
    body += b"q /Pattern cs /P1 scn 300 300 100 100 re f Q\n"
    ap = b"/HL gs 0 0 1 RG 2 w 1 1 48 18 re S"
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Annots [6 0 R 8 0 R]"
           b" /Resources << /ExtGState << /GS1 << /LC 1 /CA 0.5 >> >> >> >>",
        4: stream(body),
        6: b"<< /Type /Annot /Subtype /Square /Rect [300 400 400 440] /AP << /N 7 0 R >> >>",
        7: stream(ap, b"/Type /XObject /Subtype /Form /BBox [0 0 50 20] /Resources << /ExtGState << /HL << /BM /Multiply >> >> >> "),
        8: b"<< /Type /Annot /Subtype /Square /F 2 /Rect [0 0 50 20] /AP << /N 7 0 R >> >>",   # hidden
    })
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(pdf)))
    svg = next(z.read(n).decode() for n in z.namelist() if n.endswith(".svg"))
    assert 'stroke-dasharray="6 3"' in svg and 'stroke-linecap="round"' in svg and 'stroke-opacity="0.5"' in svg
    assert 'fill-rule="evenodd"' in svg
    assert "ZZ" not in svg and re.search(r'd="M30 812L40 812L40 802Z"', svg)
    assert re.search(r'<path d="M100 742L400 742"[^>]*clip-path="url\(#c\d+\)"', svg)
    assert 'fill="#000000"' not in svg.split('fill-rule="evenodd"')[1]   # the hatch is not a black block
    markup = re.findall(r'<path [^>]*stroke="#0000FF"[^>]*>', svg)
    assert len(markup) == 1 and 'd="M302 440L398 440L398 404' in markup[0]   # BBox mapped onto Rect (scale 2), hidden one skipped
    assert "#0000FF" in re.search(r"<path [^>]*>", svg).group()   # a Multiply (highlighter) markup sits under the linework


def test_logo_beside_a_title_that_changes_per_part_is_header():
    pages = []
    titles = (b"INVITATION FOR BID", b"BID DATA SHEET", b"GENERAL CONDITIONS", b"SPECIAL CONDITIONS")
    for k in range(8):   # each part's title on two pages only: the logo beside it is what repeats
        title = titles[k // 2]
        pages.append(b"q 50 0 0 50 36 760 cm /Im1 Do Q\n" + line(150, 780, title) +
                     b"".join(line(72, 700 - 20 * j, b"Clause %d of page %d says something here." % (j, k)) for j in range(6)))
    x = parts(n_pages(pages))
    assert "INVITATION" not in text(x["word/document.xml"]) and "SPECIAL" not in text(x["word/document.xml"])
    heads = " ".join(text(v) for k, v in x.items() if "header" in k)
    assert "INVITATION FOR BID" in heads and "SPECIAL CONDITIONS" in heads


def test_page_of_outlined_lettering_becomes_one_svg_picture():
    # text drawn as letter shapes (curves), no real text: kept as drawn, however few its strokes cover
    body = b"".join(b"%d %d m %d %d %d %d %d %d c f\n" % (x, y, x, y + 6, x + 4, y + 6, x + 4, y)
                    for x in range(72, 272, 8) for y in range(700, 780, 7))
    doc = parts(untagged(body))["word/document.xml"]
    assert "svgBlip" in doc and doc.count("<w:drawing>") == 1 and "<wps:wsp>" not in doc


def test_list_of_label_and_text_lines_at_an_even_pitch_stays_apart():
    # 'ANNEXURE B:  Proforma ...' under 'ANNEXURE A:  Proforma ...', every line 14pt below the last and
    # as long as the page's other lines; the space after 'ANNEXURE' is a little wider than usual
    long = b"Proforma for Bank Guarantee in lieu of Earnest Money"
    body = b"".join(line(72, 760 - 14 * k, b"Clause %d says that the vendor shall furnish the guarantee in time." % k)
                    for k in range(3))
    body += b"".join(line(72, 700 - 32 * k, b"Paragraph %d of the conditions of the purchase order goes here." % k)
                     for k in range(3))
    for k in range(4):
        y = 560 - 14 * k
        body += line(72, y, b"ANNEXURE") + line(132, y, b"ABCD"[k:k + 1] + b":") + line(160, y, long)
    paras = [text(p) for p in re.findall(r"<w:p>.*?</w:p>", parts(untagged(body))["word/document.xml"])]
    assert sum("ANNEXURE" in p for p in paras) == 4


def test_typed_blank_line_between_clauses_keeps_their_gap_and_indent():
    # clauses 14pt apart with a line of spaces between them, wrapped lines hanging under the text
    body = b""
    y = 760
    for n in (1, 2, 3):
        body += line(72, y, b"10.%d   The Vendor shall not assign the Contract in whole or part without" % n) + \
            line(108, y - 14, b"the prior written consent of the Owner.") + line(72, y - 28, b" ")
        y -= 42
    doc = parts(untagged(body))["word/document.xml"]
    clauses = [p for p in re.findall(r"<w:p>.*?</w:p>", doc) if "Vendor" in text(p)]
    assert len(clauses) == 3 and all("prior written" in text(p) and "not obtain" not in text(p) for p in clauses)
    assert all(re.search(r'w:ind w:left="(\d+)"', p) and int(re.search(r'w:ind w:left="(\d+)"', p).group(1)) > 500
               for p in clauses)   # the wrapped line's indent, not the blank line's


def test_twin_entry_tells_the_next_entry_from_a_wrapped_line():
    from p2d.layout.untagged import _twin_entry
    from p2d.page.items import Span

    def ln(y, *parts):
        return [Span(text=t, x0=x, x1=x + 6 * len(t), y=y, size=12, font=None, color=None, mcid=None, art=None,
                     page=0, space_w=3.3, seq=0) for x, t in parts]
    first = ln(650, (89, "ANNEXURE"), (163, "A:"), (196, "Proforma for Bank Guarantee"))
    assert _twin_entry(first, ln(664, (89, "ANNEXURE"), (163, "B:"), (196, "Proforma for Letter of Credit")))
    assert not _twin_entry(first, ln(664, (196, "Material(s) of the issue")))   # its wrapped line


def test_frame_around_a_marked_footer_goes_with_the_footer():
    # a title block at the page foot: its text marked as a footer artifact, its grid drawn unmarked
    frame = b"72 40 m 520 40 l S 72 90 m 520 90 l S 72 65 m 520 65 l S " + \
        b"".join(b"%d 40 m %d 90 l S " % (x, x) for x in (72, 300, 520))
    foot = b"/Artifact << /Type /Pagination /Subtype /Footer >> BDC " + line(310, 72, b"Document No. VC-0001") + \
        line(310, 48, b"Page 1 of 3") + b"EMC "
    pages = [frame + foot + b"".join(line(72, 760 - 20 * j, b"Clause %d of page %d says something here." % (j, k))
                                     for j in range(8)) for k in range(3)]
    x = parts(n_pages(pages))
    assert "<w:tbl>" not in x["word/document.xml"] and "Document No" not in text(x["word/document.xml"])


def test_header_repeated_only_within_one_merged_part_is_a_header():
    # ten pages from three documents: each repeats its own header at the page top on 3 or 4 pages,
    # under half of them, and its own footer
    pages = []
    for k in range(10):
        part = (b"BALL VALVES", b"ACTUATORS", b"PAINTING")[min(k // 3, 2)]
        pages.append(line(150, 815, b"STANDARD SPECIFICATION FOR " + part) + line(72, 20, b"FORMAT NO. " + part) +
                     b"".join(line(72, 700 - 20 * j, b"Clause %d of page %d says something here." % (j, k)) for j in range(6)))
    x = parts(n_pages(pages))
    body = text(x["word/document.xml"])
    assert "STANDARD SPECIFICATION" not in body and "FORMAT NO" not in body
    heads = " ".join(text(v) for k, v in x.items() if "header" in k)
    assert "BALL VALVES" in heads and "ACTUATORS" in heads


def test_picture_printed_row_by_row_is_one_picture_and_its_callout_no_box():
    # Microsoft Print to PDF: a photo as 60 slivers 0.25pt tall, and a red circle drawn over a screenshot
    body = line(72, 780, b"A screen shot in this regard is shown below.")
    body += b"".join(b"q 300 0 0 0.25 100 %.2f cm /Im1 Do Q\n" % (600 + 0.25 * k) for k in range(60))
    body += b"q 300 0 0 150 100 400 cm /Im1 Do Q\n"
    body += b"1 0 0 RG 2 w 250 500 m 250 528 230 540 200 540 c 170 540 150 528 150 500 c 150 472 170 460 200 460 c S\n"
    body += line(72, 360, b"Please do refer the vendor manual.")
    doc = parts(n_pages([body]))["word/document.xml"]
    assert "svgBlip" in doc   # the slivers: one picture
    assert doc.count("<pic:pic") == 2 and "<w:tbl>" not in doc and doc.count('val="FF0000"') == 1


def test_landscape_tender_table_header_footer_and_table_over_pages():
    def grid(xs, ys):   # ruled table: 0.5pt rules
        return b"".join(b"%d %.1f %d 0.5 re f\n" % (xs[0], y, xs[-1] - xs[0]) for y in ys) + \
            b"".join(b"%d %.1f 0.5 %.1f re f\n" % (x, ys[-1], ys[0] - ys[-1]) for x in xs)
    pages = []
    for k in range(3):   # header 68pt from the top (11% of a landscape page), footer 75pt from the bottom
        body = line(72, 527, b"TENDER NO.: SKI2045P27") + b"".join(line(280 + 34 * j, 527, b" ") for j in range(12))
        body += line(700, 527, b"Annexure-D") + line(680, 75, b"Page %d of 3" % (k + 1))
        body += grid([72, 300, 500, 770], [480, 460, 420, 380])
        body += line(78, 466, b"Item") + line(306, 466, b"Bidder Response") + line(506, 466, b"Remarks")
        item = (b"Nitrile gloves", b"Leather gloves", b"Cotton gloves")[k]
        body += line(78, 440, item + b" first") + line(78, 383, b"CODE NO.")   # 0.23 x size above the rule: a border
        body += line(78, 400, item + b" second")
        pages.append(body)
    # the rest of the tender: the table's 3 pages are not most pages, as in a real one
    pages += [line(72, 500 - 20 * j, b"Clause %d of section %s reads differently." % (j, w))
              for w in (b"two", b"three", b"four", b"five", b"six") for j in range(1)]
    x = parts(n_pages(pages, b"842 595"))
    doc = x["word/document.xml"]
    heads = " ".join(v for k, v in x.items() if "header" in k)
    assert "TENDER NO" not in text(doc) and "Page 1" not in text(doc)
    assert "Annexure-D" in heads and "<w:tab/>" in heads   # flush right, not 12 spaces
    assert doc.count("<w:tbl>") == 1 and "<w:tblHeader/>" in doc and text(doc).count("Bidder Response") == 1
    assert "<w:u " not in doc   # the border under CODE NO. is no underline


def test_framed_page_with_column_lines_is_a_table_but_a_plain_frame_is_not():
    box = b"0.5 w 30 50 m 790 50 l S 30 540 m 790 540 l S 30 50 m 30 540 l S 790 50 m 790 540 l S\n"
    columns = b"".join(b"%d 50 m %d 540 l S\n" % (x, x) for x in (93, 164, 546, 610, 674))
    body = b"".join(line(170, y, b"Descriptions go on here") for y in (500, 480, 460))
    framed = parts(untagged(box + columns + body, b"842 595"))["word/document.xml"]
    plain = parts(untagged(box + body, b"842 595"))["word/document.xml"]
    assert framed.count("<w:tbl>") == 1 and framed.count("<w:tc>") == 6 and framed.count("<w:gridCol ") == 6
    cells = re.findall(r"<w:tc>.*?</w:tc>", framed, re.S)
    assert [bool(text(c).strip()) for c in cells] == [False, False, True, False, False, False]
    assert "<w:tbl>" not in plain and "Descriptions go on here" in text(plain)
