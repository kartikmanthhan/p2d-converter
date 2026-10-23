"""Self-check: build a minimal synthetic PDF by hand (one text line + one
tiny FlateDecode RGB image), run it through convert.py, assert the DOCX
comes out with the expected parts. No frameworks/fixtures per ponytail.
"""
import sys
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from convert import convert  # noqa: E402


def _build_sample_pdf(path: Path):
    # 2x2 RGB image, raw samples compressed with FlateDecode.
    pixels = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0])
    img_stream = zlib.compress(pixels)

    content = b"BT /F1 24 Tf 72 700 Td (Hello World) Tj ET q 50 0 0 50 100 500 cm /Im0 Do Q"

    objects = {}
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[2] = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
    objects[3] = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> /XObject << /Im0 6 0 R >> >> "
        b"/Contents 4 0 R >>"
    )
    objects[4] = (
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream"
    )
    objects[5] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects[6] = (
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
        b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
        b"/Length " + str(len(img_stream)).encode() + b" >>\nstream\n" + img_stream + b"\nendstream"
    )

    buf = bytearray(b"%PDF-1.4\n")
    for num in sorted(objects):
        buf += f"{num} 0 obj\n".encode() + objects[num] + b"\nendobj\n"
    buf += b"trailer\n<< /Root 1 0 R >>\n%%EOF"
    path.write_bytes(bytes(buf))


def main():
    tmp_dir = Path(__file__).parent / "_selftest_tmp"
    tmp_dir.mkdir(exist_ok=True)
    pdf_path = tmp_dir / "sample.pdf"
    docx_path = tmp_dir / "sample.docx"
    _build_sample_pdf(pdf_path)

    convert(pdf_path, docx_path)

    assert docx_path.is_file(), "docx was not written"
    with zipfile.ZipFile(docx_path) as z:
        names = z.namelist()
        assert "word/document.xml" in names, "missing document.xml"
        media = [n for n in names if n.startswith("word/media/")]
        assert media, "image was not embedded"
        doc_xml = z.read("word/document.xml").decode("utf-8")
        assert "Hello World" in doc_xml, "extracted text missing from document.xml"

    pdf_path.unlink()
    docx_path.unlink()
    tmp_dir.rmdir()
    print("OK: synthetic PDF -> DOCX round-trip produced text + embedded image")


if __name__ == "__main__":
    main()
