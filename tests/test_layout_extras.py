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
