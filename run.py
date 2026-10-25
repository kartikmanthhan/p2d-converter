"""Edit the two paths below, then run:  python3 run.py

INPUT_PDF:   a full path ("~/Desktop/report.pdf", "/Users/me/report.pdf"), or a plain file name
             looked up next to this file. The ".pdf" extension can be left off.
OUTPUT_DOCX: where to write the Word file. Leave it empty ("") to write it next to the PDF
             with the same name; a plain file name is written next to this file.

Works without installing the package (it uses the copy in src/).
"""
import difflib
import sys
from pathlib import Path

INPUT_PDF = "~/downloads/CDH2516P27.pdf"
OUTPUT_DOCX = ""

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / "src"))
from p2d.cli import main  # noqa: E402


def find_pdf(name):
    src = here / Path(name).expanduser()  # an absolute path replaces `here`
    if not src.is_file() and src.suffix.lower() != ".pdf" and src.with_name(src.name + ".pdf").is_file():
        src = src.with_name(src.name + ".pdf")
    if src.is_file():
        return src
    print(f"No such file: {src}", file=sys.stderr)
    if src.parent.is_dir():
        pdfs = {p.name: p for p in src.parent.iterdir() if p.suffix.lower() == ".pdf"}
        close = [n for n in pdfs if n.lower().startswith(src.stem.lower())]
        close += difflib.get_close_matches(src.name, [n for n in pdfs if n not in close], n=3, cutoff=0.5)
        if close:
            print("Did you mean:", *(f"  {pdfs[n]}" for n in close[:3]), sep="\n", file=sys.stderr)
    sys.exit(2)


src = find_pdf(INPUT_PDF)
dst = here / Path(OUTPUT_DOCX).expanduser() if OUTPUT_DOCX else src.with_suffix(".docx")
sys.exit(main([str(src), str(dst)]))
