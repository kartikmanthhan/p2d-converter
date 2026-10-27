"""PDF -> DOCX pipeline: parse the PDF, interpret every page, pick the tagged or untagged
layout converter, write the Word file."""
import io
import os
from pathlib import Path
from typing import Callable, Optional, Union

from .docx import DocxWriter
from .layout import tagged, untagged
from .model import Document
from .page import Interpreter
from .pdf import PDFDocument, PDFError

PathLike = Union[str, "os.PathLike[str]"]
Progress = Callable[[int, int], None]


def is_tagged(pdf, pcs):
    """Tagged = has a structure tree and the page content carries marked-content IDs."""
    return pdf.r(pdf.catalog, "StructTreeRoot") is not None and any(
        s.mcid is not None for pc in pcs for s in pc.spans)


def _sideways(pc):
    """Clockwise turn that makes a page read upright when most of its text runs sideways
    (a landscape form printed across a portrait page), else 0."""
    chars = {0: 0, 90: 0, 270: 0}
    for s in pc.spans:
        n = len(s.text.strip())
        if n and s.angle in chars:
            chars[s.angle] += n
    total = sum(chars.values())
    side = max((90, 270), key=chars.get)
    if total < 20 or chars[side] < 0.6 * total:
        return 0
    return 270 if side == 90 else 90   # text running up the page reads upright after a clockwise turn


def build_document(data: bytes, progress: Optional[Progress] = None) -> Document:
    """PDF bytes -> document model. `progress(done, total)` is called after each page."""
    pdf = PDFDocument(data)
    pages = pdf.pages()
    if not pages:
        raise PDFError("PDF has no pages")
    interp = Interpreter(pdf)
    pcs = []
    for i, p in enumerate(pages):
        pc = interp.run_page(p, i)
        turn = _sideways(pc)
        if turn:   # printed sideways on an upright page: convert it the way it is read
            p.rotate = (p.rotate + turn) % 360
            p.width, p.height = p.height, p.width
            pc = interp.run_page(p, i)
        pcs.append(pc)
        if progress:
            progress(i + 1, len(pages))
    module = tagged if is_tagged(pdf, pcs) else untagged
    return module.build_document(pdf, pcs, pages)


def convert_bytes(data: bytes, *, progress: Optional[Progress] = None) -> bytes:
    """PDF bytes -> .docx bytes."""
    buf = io.BytesIO()
    DocxWriter(build_document(data, progress)).save(buf)
    return buf.getvalue()


def convert(src: PathLike, dst: Optional[PathLike] = None, *, progress: Optional[Progress] = None) -> Path:
    """Convert the PDF at `src` to a .docx at `dst` (default: next to `src`). Returns the output path.

    Raises PDFError when the file cannot be read as a PDF (malformed, encrypted, no pages).
    """
    src = Path(src)
    dst = Path(dst) if dst is not None else src.with_suffix(".docx")
    DocxWriter(build_document(src.read_bytes(), progress)).save(str(dst))
    return dst
