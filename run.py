"""Edit the two names below, then run:  python3 run.py

Plain file names are looked up next to this file; full paths work too.
"""
from pathlib import Path

from convert import main

INPUT_PDF = "CDH2516P27.pdf"
OUTPUT_DOCX = "CDH2516P27.docx"

here = Path(__file__).resolve().parent
main([str(here / Path(INPUT_PDF).expanduser()), str(here / Path(OUTPUT_DOCX).expanduser())])
