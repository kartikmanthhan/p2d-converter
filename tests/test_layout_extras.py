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
