"""Untagged multi-page PDFs: table borders, cell text, page breaks and page frames."""
import io
import re
import zipfile

import pytest
from pdfbuild import stream, write_pdf

import p2d

# page 1: a white page background (leaves the fill color white), then a black-stroked 2x1 table
# whose right cell holds text wrapped over two lines; a framed page 2 with a title
PAGE1 = b"""
1 g 0 0 595 842 re f
0 G 0.5 w 50 700 m 550 700 l S 50 640 m 550 640 l S 50 640 m 50 700 l S 200 640 m 200 700 l S 550 640 m 550 700 l S
BT /F1 10 Tf 60 685 Td (Earnest Money) Tj ET
BT /F1 10 Tf 210 685 Td (The EMD must be submitted online on the portal of the bank and its receipt) Tj ET
BT /F1 10 Tf 210 673 Td (must be uploaded along with the offer.) Tj ET
BT /F1 10 Tf 50 600 Td (Body text after the table.) Tj ET
"""
PAGE2 = b"""
0 G 0.75 w 30 30 m 565 30 l S 30 812 m 565 812 l S 30 30 m 30 812 l S 565 30 m 565 812 l S
BT /F1 24 Tf 180 420 Td (SCHEDULE OF RATES) Tj ET
BT /F1 10 Tf 450 780 Td (Annexure 19) Tj ET
"""


def build_pdf():
    return write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 5 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
        4: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 6 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
        5: stream(PAGE1),
        6: stream(PAGE2),
        7: b"<< /Type /Font /Subtype /Type1 /BaseFont /Times-Roman >>",
    })


@pytest.fixture(scope="module")
def doc():
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(build_pdf())))
    return z.read("word/document.xml").decode("utf-8")


def text(p):
    return "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p))


def test_table_borders_take_the_stroke_color(doc):
    assert "<w:tbl>" in doc
    colors = set(re.findall(r'<w:(?:top|bottom|left|right|insideH|insideV) [^>]*w:color="([0-9A-F]{6})"', doc))
    assert colors == {"000000"}, "black strokes drawn while the fill color is white"


def test_wrapped_cell_text_is_one_paragraph(doc):
    cells = re.findall(r"<w:tc>.*?</w:tc>", doc, re.S)
    texts = [[text(p) for p in re.findall(r"<w:p[ >].*?</w:p>", c, re.S) if text(p)] for c in cells]
    assert ["The EMD must be submitted online on the portal of the bank and its receipt "
            "must be uploaded along with the offer."] in texts, texts


def test_every_pdf_page_starts_a_new_page(doc):
    assert doc.count("<w:pageBreakBefore/>") == 1


def test_page_frame_is_drawn_behind_the_page(doc):
    assert doc.count('name="Frame') == 1 and 'behindDoc="1"' in doc
    assert "SCHEDULE OF RATES" in doc and doc.count("<w:tbl>") == 1, "the frame is not turned into a table"
