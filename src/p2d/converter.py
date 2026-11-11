"""PDF -> DOCX pipeline: parse the PDF, interpret every page, pick the tagged or untagged
layout converter, write the Word file."""
import io
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Optional, Union

from .docx import DocxWriter
from .layout import tagged, untagged
from .model import Document
from .model.drawing import is_drawing, page_svg, tile_bands
from .page import Interpreter
from .page.items import ImagePlacement, PageContent
from .pdf import PDFDocument, PDFError

PathLike = Union[str, "os.PathLike[str]"]
Progress = Callable[[int, int], None]


def is_tagged(pdf, pcs):
    """Tagged = has a structure tree that tags text, and the page content carries marked-content
    IDs. A tree of only grouping elements and Figures (macOS re-saves wrap each page in one
    Figure) says nothing about paragraphs or tables: the page layout is read instead."""
    root = pdf.r(pdf.catalog, "StructTreeRoot")
    if root is None or not any(s.mcid is not None for pc in pcs for s in pc.spans):
        return False
    rolemap = pdf.r(root, "RoleMap") or {}
    plain = {"Document", "Part", "Art", "Article", "Sect", "Div", "Figure"}
    stack, steps = [root.get("K")], 0
    while stack and steps < 100000:   # bound a malformed tree that loops
        steps += 1
        k = pdf.resolve(stack.pop())
        if isinstance(k, list):
            stack.extend(k)
        elif hasattr(k, "get") and k.get("S") is not None:
            s = k.get("S")
            if pdf.resolve(rolemap.get(s, s)) not in plain:
                return True
            stack.append(k.get("K"))
    return steps >= 100000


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


def _as_picture(pdf, pc, page, i):
    """An engineering drawing -> a page holding just its SVG picture, shrunk to Word's largest
    page (22 in) when it is bigger (A1, A0 sheets)."""
    k = min(1.0, 1584 / max(page.width, page.height))
    svg = page_svg(pdf, pc, k)
    page.width, page.height = page.width * k, page.height * k
    out = PageContent(page)
    out.drawing = True
    stream = SimpleNamespace(dict={}, _image={(False, None): ("svg", svg)})   # image_data() returns the SVG
    out.images.append(ImagePlacement(x0=0, y0=0, x1=page.width, y1=page.height, stream=stream, inline=False,
                                     mcid=None, art=None, page=i, clip=None, seq=0))
    return out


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
        tile_bands(pdf, pc)
        if is_drawing(pc):   # nothing to rebuild as text: the page stays as drawn, markups on top
            interp.run_annots(p, pc)
            pc = _as_picture(pdf, pc, p, i)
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
