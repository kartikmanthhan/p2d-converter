"""p2d: convert PDF files to editable Word documents (.docx). Python standard library only; the
image codecs have optional compiled speedups (p2d._speedups).

    >>> import p2d
    >>> p2d.convert("report.pdf")                 # writes report.docx, returns its Path
    >>> p2d.convert("report.pdf", "out.docx")
    >>> docx_bytes = p2d.convert_bytes(pdf_bytes)
"""
from .converter import convert, convert_bytes
from .pdf import PDFError

__version__ = "0.1.0"
__all__ = ["PDFError", "__version__", "convert", "convert_bytes"]
