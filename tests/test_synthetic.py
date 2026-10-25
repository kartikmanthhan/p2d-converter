"""End-to-end: hand-build tiny tagged and untagged PDFs byte by byte, convert them, inspect the DOCX XML."""
import io
import zipfile
import zlib

import pytest

import p2d

CONTENT = b"""
/Artifact <</Type /Pagination /Subtype /Header>> BDC BT /F1 9 Tf 72 800 Td (Header Text) Tj ET EMC
/H1 <</MCID 0>> BDC BT /F2 20 Tf 72 740 Td (Title) Tj ET EMC
/P <</MCID 1>> BDC BT /F1 11 Tf 72 710 Td (Hello ) Tj (world) Tj ET EMC
/Lbl <</MCID 2>> BDC BT /F1 11 Tf 72 680 Td <95> Tj ET EMC
/LBody <</MCID 3>> BDC BT /F1 11 Tf 90 680 Td (First item) Tj ET EMC
0.5 w 72 600 200 60 re S 172 600 m 172 660 l S 72 630 m 272 630 l S
/TD <</MCID 4>> BDC BT /F1 11 Tf 78 642 Td (A1) Tj ET EMC
/TD <</MCID 5>> BDC BT /F1 11 Tf 178 642 Td (B1) Tj ET EMC
/TD <</MCID 6>> BDC BT /F1 11 Tf 78 612 Td (A2) Tj ET EMC
/TD <</MCID 7>> BDC BT /F1 11 Tf 178 612 Td (B2) Tj ET EMC
/Figure <</MCID 8>> BDC q 50 0 0 50 72 520 cm /Im1 Do Q EMC
/Artifact <</Type /Pagination /Subtype /Footer>> BDC BT /F1 9 Tf 280 30 Td (Page 1 of 1) Tj ET EMC
"""


def build_pdf(tagged=True):
    stream = zlib.compress(CONTENT)
    img = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0])
    objs = {
        1: b"<< /Type /Catalog /Pages 2 0 R" + (b" /StructTreeRoot 10 0 R /MarkInfo << /Marked true >>" if tagged else b"") + b" >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /StructParents 0"
           b" /Resources << /Font << /F1 5 0 R /F2 6 0 R >> /XObject << /Im1 7 0 R >> >> >>",
        4: b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream + b"\nendstream",
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        6: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        7: b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB"
           b" /BitsPerComponent 8 /Length %d >>\nstream\n" % len(img) + img + b"\nendstream",
        10: b"<< /Type /StructTreeRoot /K 11 0 R >>",
        11: b"<< /Type /StructElem /S /Document /K [12 0 R 13 0 R 14 0 R 17 0 R 22 0 R] >>",
        12: b"<< /Type /StructElem /S /H1 /Pg 3 0 R /K 0 >>",
        13: b"<< /Type /StructElem /S /P /Pg 3 0 R /K 1 >>",
        14: b"<< /Type /StructElem /S /L /K [15 0 R] >>",
        15: b"<< /Type /StructElem /S /LI /K [16 0 R 23 0 R] >>",
        16: b"<< /Type /StructElem /S /Lbl /Pg 3 0 R /K 2 >>",
        23: b"<< /Type /StructElem /S /LBody /Pg 3 0 R /K 3 >>",
        17: b"<< /Type /StructElem /S /Table /K [18 0 R 19 0 R] >>",
        18: b"<< /Type /StructElem /S /TR /K [<< /Type /StructElem /S /TD /Pg 3 0 R /K 4 >>"
            b" << /Type /StructElem /S /TD /Pg 3 0 R /K 5 >>] >>",
        19: b"<< /Type /StructElem /S /TR /K [<< /Type /StructElem /S /TD /Pg 3 0 R /K 6 >>"
            b" << /Type /StructElem /S /TD /Pg 3 0 R /K 7 >>] >>",
        22: b"<< /Type /StructElem /S /Figure /Pg 3 0 R /K 8 >>",
    }
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + objs[num] + b"\nendobj\n"
    size = max(objs) + 1
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for num in range(1, size):
        out += (b"%010d 00000 n \n" % offsets[num]) if num in offsets else b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref)
    return bytes(out)



def convert(tagged):
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(build_pdf(tagged))))
    return {n: z.read(n) for n in z.namelist()}


@pytest.fixture(scope="module")
def tagged_parts():
    return convert(tagged=True)


def test_heading_and_paragraph(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    assert '<w:pStyle w:val="Heading1"/>' in doc and ">Title<" in doc, "H1 -> Heading1"
    assert "Hello world" in doc, "P text with inter-span space"


def test_bullet_list(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    assert "<w:numPr>" in doc and "•" in tagged_parts["word/numbering.xml"].decode(), "bullet list"
    assert "First item" in doc and "•" not in doc, "bullet label becomes numbering, not text"


def test_ruled_table(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    assert doc.count("<w:tbl>") == 1 and doc.count("<w:tc>") == 4, "2x2 table"
    assert all(c in doc for c in (">A1<", ">B1<", ">A2<", ">B2<")), "table cell text"
    assert doc.count("<w:tcBorders>") == 4 and 'w:val="nil"' not in doc, "ruled grid -> every cell edge drawn"


def test_figure_image(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    assert "<w:drawing>" in doc and any(n.startswith("word/media/") for n in tagged_parts), "figure image"


def test_header_footer(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    hdr = next(v.decode() for k, v in tagged_parts.items() if k.startswith("word/header"))
    ftr = next(v.decode() for k, v in tagged_parts.items() if k.startswith("word/footer"))
    assert "Header Text" in hdr, "header artifact -> header part"
    assert 'w:instr=" PAGE "' in ftr and "NUMPAGES" in ftr, "page number fields"
    assert "Header Text" not in doc and "Page 1" not in doc, "artifacts stay out of the body"


def test_page_size(tagged_parts):
    doc = tagged_parts["word/document.xml"].decode()
    assert 'w:w="12240" w:h="16840"' in doc, "page size from MediaBox (A4-ish 612x842)"


def test_untagged_fallback():
    doc = convert(tagged=False)["word/document.xml"].decode()
    assert "Title" in doc and "Hello world" in doc and "First item" in doc, "untagged fallback keeps text"


def test_convert_paths(tmp_path):
    src = tmp_path / "t.pdf"
    src.write_bytes(build_pdf(True))
    out = p2d.convert(src)
    assert out == tmp_path / "t.docx" and zipfile.is_zipfile(out)
    assert p2d.convert(str(src), tmp_path / "x.docx") == tmp_path / "x.docx"


def test_not_a_pdf():
    with pytest.raises(p2d.PDFError):
        p2d.convert_bytes(b"hello")
