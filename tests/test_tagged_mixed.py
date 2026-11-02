"""Tagged PDFs with untagged parts: scans or other documents merged into a Word-exported PDF."""
import io
import re
import zipfile

from pdfbuild import stream, write_pdf

import p2d

RED_2X2 = b"\xff\x00\x00" * 4
IMG = b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8"


def merged_pdf():
    """Page 1 is tagged (a heading); page 2 has no tags at all (a 'scan': text and a picture);
    page 3 is tagged but also draws an untagged one-off picture."""
    tagged = b"/H1 << /MCID 0 >> BDC BT /F1 18 Tf 72 760 Td (Tagged heading) Tj ET EMC"
    plain = b"BT /F1 12 Tf 72 760 Td (Text of a merged scan) Tj ET q 200 0 0 150 72 500 cm /Im Do Q"
    mixed = (b"/P << /MCID 0 >> BDC BT /F1 12 Tf 72 760 Td (Tagged text on page three) Tj ET EMC "
             b"q 120 0 0 90 72 600 cm /Im Do Q")
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R /StructParents %d " \
           b"/Resources << /Font << /F1 9 0 R >> /XObject << /Im 10 0 R >> >> >>"
    return write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 11 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >>",
        3: page % (6, 0), 4: page % (7, 1), 5: page % (8, 2),
        6: stream(tagged), 7: stream(plain), 8: stream(mixed),
        9: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        10: stream(RED_2X2, IMG),
        11: b"<< /Type /StructTreeRoot /K 12 0 R >>",
        12: b"<< /Type /StructElem /S /Document /K [13 0 R 14 0 R] >>",
        13: b"<< /Type /StructElem /S /H1 /Pg 3 0 R /K 0 >>",
        14: b"<< /Type /StructElem /S /P /Pg 5 0 R /K 0 >>",
    })


def test_untagged_pages_and_pictures_of_a_tagged_pdf_are_kept():
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(merged_pdf())))
    xml = z.read("word/document.xml").decode()
    text = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))
    assert text.index("Tagged heading") < text.index("Text of a merged scan") < text.index("Tagged text on page three")
    assert xml.count("<pic:pic>") == 2, "the scan's picture and the one-off picture on the tagged page"


def test_letters_set_one_glyph_per_span_stay_in_their_words():
    # some PDFs show text a glyph or two at a time: the "o" of "obligations" is not a bullet and
    # the "l" of "Total" is not a table line
    content = (b"BT /F1 12 Tf 72 760 Td (o) Tj (bligations of the buyer) Tj ET "
               b"BT /F1 12 Tf 72 740 Td (Tota) Tj (l) Tj ( amount) Tj ET "
               b"BT /F1 12 Tf 72 720 Td (Tota) Tj (l) Tj ( paid) Tj ET")
    pdf = write_pdf({1: b"<< /Type /Catalog /Pages 2 0 R >>", 2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                     3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
                        b"/Resources << /Font << /F1 5 0 R >> >> >>",
                     4: stream(content), 5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"})
    xml = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(pdf))).read("word/document.xml").decode()
    text = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))
    assert "obligations of the buyer" in text and "Total amount" in text and "Total paid" in text
    assert "<w:numPr>" not in xml


def test_marked_content_no_tag_points_to_is_read_from_its_layout():
    # documents merged into a tagged PDF keep their marked content but lose their tags: their
    # ruled tables become Word tables, as on an untagged page
    tagged = b"/H1 << /MCID 0 >> BDC BT /F1 18 Tf 72 760 Td (Tagged heading) Tj ET EMC"
    grid = b"".join(b"72 %d m 472 %d l S " % (y, y) for y in (700, 680, 660, 640)) + \
        b"".join(b"%d 640 m %d 700 l S " % (x, x) for x in (72, 272, 472))
    cells = b"".join(b"/P << /MCID %d >> BDC BT /F1 10 Tf %d %d Td (%s) Tj ET EMC " % (k, x, y, t) for k, (x, y, t) in
                     enumerate(((80, 686, b"Item"), (280, 686, b"Material"), (80, 666, b"Pipe"),
                                (280, 666, b"Carbon steel"), (80, 646, b"Flange"), (280, 646, b"Forged steel"))))
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R /StructParents %d " \
           b"/Resources << /Font << /F1 7 0 R >> >> >>"
    pdf = write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 8 0 R /MarkInfo << /Marked true >> >>",
        2: b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        3: page % (5, 0), 4: page % (6, 1), 5: stream(tagged), 6: stream(grid + cells),
        7: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        8: b"<< /Type /StructTreeRoot /K 9 0 R >>",
        9: b"<< /Type /StructElem /S /H1 /Pg 3 0 R /K 0 >>",
    })
    xml = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(pdf))).read("word/document.xml").decode()
    assert xml.count("<w:tbl>") == 1 and len(re.findall(r"<w:tr[ >]", xml)) == 3
    text = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", xml))
    assert text.index("Tagged heading") < text.index("Item") < text.index("Forged steel")
