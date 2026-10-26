"""Template from several PDFs: shared text stays, the differing cell becomes a Jinja placeholder."""
import io
import zipfile

import pytest
from test_synthetic import build_pdf

from p2d import Template


def make():
    return Template.from_pdfs([build_pdf(True, v) for v in (b"X1", b"Y22", b"Z333")])


def test_fields_and_values():
    t = make()
    assert t.fields == ["A2"] and t.flags == []   # only cell B2 differs; named after its row label
    assert [c["A2"] for c in t.contexts.values()] == ["X1", "Y22", "Z333"]
    doc = zipfile.ZipFile(io.BytesIO(t.docx_bytes())).read("word/document.xml").decode()
    assert "{{ A2 }}" in doc and "Hello world" in doc and "X1" not in doc


def test_save(tmp_path):
    make().save(tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {"template.docx", "template_marked.docx", "values.csv", "contexts.json"}
    # the template to fill writes values in the text's own style; the marked copy shows them in red
    assert 'w:val="C00000"' not in zipfile.ZipFile(tmp_path / "template.docx").read("word/document.xml").decode()
    assert 'w:val="C00000"' in zipfile.ZipFile(tmp_path / "template_marked.docx").read("word/document.xml").decode()


def test_render():
    pytest.importorskip("docxtpl")
    t = make()
    doc = zipfile.ZipFile(io.BytesIO(t.render(t.contexts["pdf2"]))).read("word/document.xml").decode()
    assert "Y22" in doc and "{{" not in doc


def test_needs_two():
    with pytest.raises(ValueError):
        Template.from_pdfs([build_pdf(True)])


def untagged_pdf(lines, header=None):
    """A 3-page untagged PDF: `lines` on the first page, plus a header line and page number on every page."""
    from test_layout_extras import line, three_pages
    pages = []
    for k in range(3):
        body = b"".join(line(72, 700 - 24 * i, t) for i, t in enumerate(lines)) if k == 0 else b""
        body += line(72, 600, b"Page %d body text that differs on page %d" % (k + 1, k + 1))
        if header:
            body += line(72, 800, header) + line(500, 30, b"Page %d" % (k + 1))
        pages.append(body)
    return three_pages(pages, [(0, bytes(12))] * 3)


def test_two_changes_in_one_sentence_get_two_placeholders():
    pdfs = [untagged_pdf([b"Order %s was placed by %s on behalf of the plant" % (n, who)])
            for n, who in ((b"1234", b"Alice Rao"), (b"5678", b"Bob Das"), (b"9012", b"Chitra Sen"))]
    t = Template.from_pdfs(pdfs)
    assert t.fields[:2] == ["Order", "Order_was_placed_by"]
    assert [c["Order_was_placed_by"] for c in t.contexts.values()] == ["Alice Rao", "Bob Das", "Chitra Sen"]
    doc = zipfile.ZipFile(io.BytesIO(t.docx_bytes())).read("word/document.xml").decode()
    assert "was placed by" in doc and "on behalf of the plant" in doc


def test_repeated_label_is_a_list():
    pdfs = [untagged_pdf([b"Approved By: %s" % a, b"Approved By: %s" % b])
            for a, b in ((b"Alice", b"Bob"), (b"Carol", b"Dan"), (b"Eve", b"Fay"))]
    t = Template.from_pdfs(pdfs)
    assert "Approved_By" in t.fields and not any(f.startswith("Approved_By_") for f in t.fields)
    assert t.contexts["pdf2"]["Approved_By"] == ["Carol", "Dan"]
    doc = zipfile.ZipFile(io.BytesIO(t.docx_bytes())).read("word/document.xml").decode()
    assert "{{ Approved_By[0] }}" in doc and "{{ Approved_By[1] }}" in doc


def test_headers_are_compared_and_page_numbers_stay_live():
    pdfs = [untagged_pdf([b"Common body line here"], header=b"Reference: %s" % r) for r in (b"AB-17", b"CD-22", b"EF-39")]
    t = Template.from_pdfs(pdfs)
    z = zipfile.ZipFile(io.BytesIO(t.docx_bytes()))
    hf = "".join(z.read(n).decode() for n in z.namelist() if "header" in n or "footer" in n)
    assert "{{ Reference }}" in hf and "PAGE" in hf
    assert [c["Reference"] for c in t.contexts.values()] == ["AB-17", "CD-22", "EF-39"]
    pytest.importorskip("docxtpl")
    z = zipfile.ZipFile(io.BytesIO(t.render(t.contexts["pdf2"])))
    hf = "".join(z.read(n).decode() for n in z.namelist() if "header" in n or "footer" in n)
    assert "CD-22" in hf and "{{" not in hf and "PAGE" in hf


def test_render_fills_values_in_the_text_style():
    pytest.importorskip("docxtpl")
    t = make()
    assert 'w:val="C00000"' in zipfile.ZipFile(io.BytesIO(t.docx_bytes())).read("word/document.xml").decode()
    doc = zipfile.ZipFile(io.BytesIO(t.render(t.contexts["pdf2"]))).read("word/document.xml").decode()
    assert "Y22" in doc and 'w:val="C00000"' not in doc
