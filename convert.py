#!/usr/bin/env python3
"""PDF -> DOCX, pure stdlib. Reads the PDF byte stream directly (PDF32000-2008).
Tagged PDFs go through tagged.py (structure tree); untagged PDFs through untagged.py
(page geometry). The two converters are independent of each other.

Usage: python3 convert.py input.pdf [output.docx]
"""
import sys
import time
from pathlib import Path

from pdf_parser import PDFDocument, PDFError
from content import Interpreter
from docx_writer import DocxWriter
import tagged
import untagged


def is_tagged(pdf, pcs):
    """Tagged = has a structure tree and the page content carries marked-content IDs."""
    return pdf.r(pdf.catalog, "StructTreeRoot") is not None and any(
        s.mcid is not None for pc in pcs for s in pc.spans)


def convert(pdf_path, docx_path, verbose=False):
    pdf = PDFDocument(Path(pdf_path).read_bytes())

    def progress(i, n):
        if verbose and (i == n or i % 25 == 0):
            print(f"\r  interpreted {i}/{n} pages", end="", file=sys.stderr, flush=True)

    pages = pdf.pages()
    if not pages:
        raise PDFError("PDF has no pages")
    interp = Interpreter(pdf)
    pcs = []
    for i, p in enumerate(pages):
        pcs.append(interp.run_page(p, i))
        progress(i + 1, len(pages))
    module = tagged if is_tagged(pdf, pcs) else untagged
    doc = module.build_document(pdf, pcs, pages)
    if verbose:
        print(file=sys.stderr)
    DocxWriter(doc).save(str(docx_path))
    return doc


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    src = Path(argv[0])
    if not src.is_file():
        print(f"No such file: {src}", file=sys.stderr)
        return 2
    dst = Path(argv[1]) if len(argv) > 1 else src.with_suffix(".docx")
    t = time.time()
    try:
        doc = convert(src, dst, verbose=True)
    except PDFError as e:
        print(f"Cannot convert: {e}", file=sys.stderr)
        return 1
    mode = "tagged structure" if doc.tagged else "layout analysis (untagged PDF)"
    print(f"Wrote {dst} via {mode} in {time.time() - t:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
