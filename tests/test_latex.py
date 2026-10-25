"""pdfTeX-style output (untagged, Computer Modern fonts, positions given by kerns inside TJ arrays):
the patterns a LaTeX resume is made of."""
import io
import re
import zipfile

import pytest
from pdfbuild import stream, write_pdf

import p2d

# pdfTeX places tabular columns and \hfill-aligned dates with a kern before the first glyph or
# between two words of one TJ array, draws section rules as lines and never emits space glyphs
CONTENT = b"""
BT /F2 10.9 Tf 50 780 Td [(SKILLS)]TJ ET
0.4 w 50 774 m 550 774 l S
BT /F2 10.9 Tf 50 760 Td [(Languages:)]TJ /F1 10.9 Tf [-6704(Python,)-333(SQL)]TJ ET
BT /F2 10.9 Tf 50 740 Td [(Engineer)]TJ /F1 10.9 Tf [-20000(Jul)-333(2026)]TJ ET
BT /F1 10.9 Tf 50 720 Td [(Fine-tuned)-333(models)-333(using)-333(structured)-333(prompts)-333(and)-333(JSON)]TJ
0 -13.5 Td [(output)-333(for)-333(extraction)-333(tasks.)]TJ ET
"""


def build_pdf():
    return write_pdf({
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R"
           b" /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        4: stream(CONTENT),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /NGXXFJ+CMR10 >>",
        6: b"<< /Type /Font /Subtype /Type1 /BaseFont /KPSTBT+CMBX10 >>",
    })


@pytest.fixture(scope="module")
def parts():
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(build_pdf())))
    return {n: z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xml")}


def paragraphs(doc):
    return re.findall(r"<w:p[ >].*?</w:p>", doc, re.S)


def text(p):
    return "".join("\t" if m.group(2) else m.group(1) for m in re.finditer(r"<w:t[^>]*>([^<]*)</w:t>|<w:(tab)/>", p))


def test_kern_gaps_become_tabs(parts):
    texts = [text(p) for p in paragraphs(parts["word/document.xml"])]
    assert "Languages:\tPython, SQL" in texts, texts
    assert "Engineer\tJul 2026" in texts, texts


def test_heading_is_its_own_bold_paragraph_with_its_rule(parts):
    ps = paragraphs(parts["word/document.xml"])
    i = next(k for k, p in enumerate(ps) if text(p) == "SKILLS")
    assert "<w:b/>" in ps[i], "CMBX10 is bold"
    assert "<w:pBdr>" in ps[i + 1] and not text(ps[i + 1]), "the drawn line under the heading -> rule paragraph"


def test_wrapped_line_starting_with_o_is_not_a_bullet(parts):
    doc = parts["word/document.xml"]
    assert "<w:numPr>" not in doc and "numbering.xml" not in "".join(parts)
    assert any("JSON output for extraction" in text(p) for p in paragraphs(doc)), "one paragraph across the line break"


def test_tex_fonts_map_to_latin_modern_with_fallback(parts):
    assert 'w:ascii="Latin Modern Roman"' in parts["word/document.xml"]
    assert "CMR10" not in parts["word/document.xml"] and "CMBX10" not in parts["word/fontTable.xml"]
    assert re.search(r'w:name="Latin Modern Roman"><w:altName w:val="Times New Roman"/><w:family w:val="roman"/>',
                     parts["word/fontTable.xml"])
