"""p2d: convert PDF files to editable Word documents (.docx). Python standard library only; the
image codecs have optional compiled speedups (p2d._speedups).

    >>> import p2d
    >>> p2d.convert("report.pdf")                 # writes report.docx, returns its Path
    >>> p2d.convert("report.pdf", "out.docx")
    >>> docx_bytes = p2d.convert_bytes(pdf_bytes)
    >>> t = p2d.Template.from_pdfs(["a.pdf", "b.pdf"])   # docxtpl template from similar PDFs
"""
from .converter import convert, convert_bytes
from .pdf import PDFError

__version__ = "0.1.0"
__all__ = ["PDFError", "Template", "__version__", "convert", "convert_bytes"]


def __getattr__(name):   # p2d.Template, imported on first use (so `python -m p2d.template` runs cleanly)
    if name == "Template":
        from .template import Template
        return Template
    raise AttributeError(name)
