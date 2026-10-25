"""Edit the two names below, then run:  python3 run.py

Plain file names are looked up next to this file; full paths work too.
Works without installing the package (it uses the copy in src/).
"""
import sys
from pathlib import Path

INPUT_PDF = "CDH2516P27.pdf"
OUTPUT_DOCX = "CDH2516P27.docx"

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here / "src"))
from p2d.cli import main  # noqa: E402

sys.exit(main([str(here / Path(INPUT_PDF).expanduser()), str(here / Path(OUTPUT_DOCX).expanduser())]))
