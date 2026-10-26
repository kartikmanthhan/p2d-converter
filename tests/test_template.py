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
    assert {p.name for p in tmp_path.iterdir()} == {"template.docx", "values.csv", "contexts.json"}


def test_render():
    pytest.importorskip("docxtpl")
    t = make()
    doc = zipfile.ZipFile(io.BytesIO(t.render(t.contexts["pdf2"]))).read("word/document.xml").decode()
    assert "Y22" in doc and "{{" not in doc


def test_needs_two():
    with pytest.raises(ValueError):
        Template.from_pdfs([build_pdf(True)])
