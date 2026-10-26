"""Command line: p2d input.pdf [output.docx]"""
import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .converter import build_document
from .docx import DocxWriter
from .pdf import PDFError
from .pdf.speedups import _c


def _progress(i, n):
    if i == n or i % 25 == 0:
        print(f"\r  interpreted {i}/{n} pages", end="", file=sys.stderr, flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="p2d", description="Convert a PDF to an editable Word document (.docx). No dependencies.")
    ap.add_argument("input", type=Path, help="PDF file to convert")
    ap.add_argument("output", type=Path, nargs="?", help="where to write the .docx (default: next to the PDF)")
    ap.add_argument("-q", "--quiet", action="store_true", help="no progress output")
    speed = "compiled image codecs" if _c else "pure-Python image codecs"
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__} ({speed})")
    a = ap.parse_args(argv)

    src = a.input
    if not src.is_file():
        print(f"No such file: {src}", file=sys.stderr)
        return 2
    dst = a.output or src.with_suffix(".docx")
    t = time.time()
    try:
        doc = build_document(src.read_bytes(), None if a.quiet else _progress)
    except PDFError as e:
        print(f"Cannot convert: {e}", file=sys.stderr)
        return 1
    finally:
        if not a.quiet:
            print(file=sys.stderr)
    DocxWriter(doc).save(str(dst))
    mode = "tagged structure" if doc.tagged else "layout analysis (untagged PDF)"
    print(f"Wrote {dst} via {mode} in {time.time() - t:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
