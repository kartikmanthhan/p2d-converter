"""Image decoding and placement: soft masks, CCITT fax data, stencil masks, turned and stacked pictures."""
import io
import re
import struct
import zipfile
import zlib

from pdfbuild import stream, write_pdf

import p2d
from p2d.model.images import image_data
from p2d.page import Interpreter
from p2d.pdf import PDFDocument
from p2d.pdf.ccitt import ccitt_decode

RED_2X2 = b"\xff\x00\x00" * 4


def png_info(png):
    """-> (color type, PLTE, tRNS, raw rows without filter bytes)."""
    pos, chunks = 8, {}
    while pos < len(png):
        n, tag = struct.unpack(">I4s", png[pos:pos + 8])
        chunks[tag] = chunks.get(tag, b"") + png[pos + 8:pos + 8 + n]
        pos += n + 12
    w, h, _, color_type = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    raw = zlib.decompress(chunks[b"IDAT"])
    row = len(raw) // h
    return color_type, chunks.get(b"PLTE"), chunks.get(b"tRNS"), b"".join(raw[r * row + 1:(r + 1) * row]
                                                                       for r in range(h))


def one_image(image_dict, data, mask=None):
    """A document whose object 2 is the image (and object 3 its SMask), for image_data()."""
    objs = {1: b"<< /Type /Catalog /Pages 4 0 R >>", 4: b"<< /Type /Pages /Kids [] /Count 0 >>",
            2: stream(data, image_dict + (b" /SMask 3 0 R" if mask else b""))}
    if mask:
        objs[3] = stream(mask[1], mask[0])
    doc = PDFDocument(write_pdf(objs))
    return doc, doc.get(2)


IMG = b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB /BitsPerComponent 8"
MASK = b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8"


def test_inverted_soft_mask_keeps_the_picture_visible():
    # matplotlib-style charts: an all-0 SMask with /Decode [1 0] means fully opaque
    doc, im = one_image(IMG, RED_2X2, (MASK + b" /Decode [1 0]", b"\0" * 4))
    ext, png = image_data(doc, im)
    color_type, _, _, rows = png_info(png)
    assert ext == "png" and color_type == 2 and rows == RED_2X2


def test_soft_mask_becomes_alpha():
    doc, im = one_image(IMG, RED_2X2, (MASK, b"\x00\xff\x80\xff"))
    color_type, _, _, rows = png_info(image_data(doc, im)[1])
    assert color_type == 6 and rows[3::4] == b"\x00\xff\x80\xff" and rows[0::4] == b"\xff" * 4


def test_smaller_soft_mask_is_scaled_up():
    small = b"/Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8"
    doc, im = one_image(IMG, RED_2X2, (small, b"\x80"))
    assert png_info(image_data(doc, im)[1])[3][3::4] == b"\x80" * 4


def test_fully_transparent_picture_is_dropped():
    doc, im = one_image(IMG, RED_2X2, (MASK, b"\0" * 4))
    assert image_data(doc, im) is None


def test_ccitt_group4():
    # 8 x 2: a white row (V0), then white 2 / black 4 / white 2 (horizontal mode, then V0)
    bits = "1" + "001" + "0111" + "011" + "1"
    data = int(bits.ljust(16, "0"), 2).to_bytes(2, "big")
    assert ccitt_decode(data, {"K": -1, "Columns": 8}, 2) == b"\xff\xc3"
    assert ccitt_decode(data, {"K": -1, "Columns": 8, "BlackIs1": True}, 2) == b"\x00\x3c"


def test_ccitt_group3_1d():
    bits = "0111" + "011" + "0111"  # white 2, black 4, white 2
    data = int(bits.ljust(16, "0"), 2).to_bytes(2, "big")
    assert ccitt_decode(data, {"K": 0, "Columns": 8}, 1) == b"\xc3"


def test_ccitt_image_and_stencil_mask_in_fill_color():
    bits = "1" + "001" + "0111" + "011" + "1"
    data = int(bits.ljust(16, "0"), 2).to_bytes(2, "big")
    stencil = (b"/Type /XObject /Subtype /Image /Width 8 /Height 2 /ImageMask true /BitsPerComponent 1 "
               b"/Filter /CCITTFaxDecode /DecodeParms << /K -1 /Columns 8 >>")
    doc, im = one_image(stencil, data)
    color_type, palette, trns, rows = png_info(image_data(doc, im, fill="1F4E79")[1])
    # 0 bits are painted: both palette entries in the fill color, entry 1 see-through
    assert color_type == 3 and palette == bytes.fromhex("1F4E79") * 2 and trns == b"\xff\x00"
    assert rows == b"\xff\xc3"


def page_pdf(content, resources=b"", page_extra=b"", extra_objs=None):
    objs = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
           b"/Resources << /Font << /F1 5 0 R >> %s >> %s >>" % (resources, page_extra),
        4: stream(content),
        5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    objs.update(extra_objs or {})
    return write_pdf(objs)


def placements(pdf):
    doc = PDFDocument(pdf)
    page = doc.pages()[0]
    return page, Interpreter(doc).run_page(page, 0)


def test_page_rotate_gives_upright_coordinates():
    # /Rotate 90: text running up the user-space page reads left to right when displayed
    page, pc = placements(page_pdf(b"BT /F1 12 Tf 0 1 -1 0 300 100 Tm (Turned page) Tj ET",
                                   page_extra=b"/Rotate 90"))
    assert (page.width, page.height) == (842, 595)
    (s,) = pc.spans
    assert abs(s.x0 - 100) < 0.5 and abs(s.y - 300) < 0.5 and s.x1 - s.x0 > 50


IMG_OBJ = {6: stream(RED_2X2, IMG)}
XOBJ = b"/XObject << /Im 6 0 R >>"


def test_flipped_and_turned_pictures():
    cases = {b"100 0 0 50 100 600 cm": (0, False), b"-100 0 0 -50 200 650 cm": (180, False),
             b"100 0 0 -50 100 650 cm": (180, True), b"0 -50 100 0 100 650 cm": (90, False)}
    for cm, orient in cases.items():
        _, pc = placements(page_pdf(b"q " + cm + b" /Im Do Q", XOBJ, extra_objs=IMG_OBJ))
        assert pc.images[0].orient == orient, cm
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(page_pdf(b"q 100 0 0 -50 100 650 cm /Im Do Q", XOBJ,
                                                              extra_objs=IMG_OBJ))))
    assert '<a:xfrm rot="10800000" flipH="1">' in z.read("word/document.xml").decode()


def test_layers_of_a_scan_are_stacked_and_hidden_pictures_dropped():
    stencil = stream(b"\x0f\x0f", b"/Type /XObject /Subtype /Image /Width 8 /Height 2 /ImageMask true "
                                  b"/BitsPerComponent 1")
    objs = {6: stream(RED_2X2, IMG), 7: stencil, 8: stream(b"\0" * 12, IMG)}
    res = b"/XObject << /Im 6 0 R /M 7 0 R /Hidden 8 0 R >>"
    content = (b"q 400 0 0 300 100 400 cm /Hidden Do Q q 400 0 0 300 100 400 cm /Im Do Q "
               b"0 0 1 rg q 300 0 0 100 150 500 cm /M Do Q BT /F1 12 Tf 100 300 Td (After the scan) Tj ET")
    doc = p2d.convert_bytes(page_pdf(content, res, extra_objs=objs))
    z = zipfile.ZipFile(io.BytesIO(doc))
    xml = z.read("word/document.xml").decode()
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
    pictures = [p for p in paras if "<w:drawing>" in p]
    assert len(pictures) == 1 and pictures[0].count("<pic:pic>") == 2, "scan and its layer in one group"
    media = [n for n in z.namelist() if n.startswith("word/media/")]
    assert len(media) == 2, "the picture drawn over is not kept"
    assert any(png_info(z.read(n))[1] == bytes.fromhex("0000FF") * 2 for n in media), "layer in its fill color"


def test_strips_of_a_scan_stay_one_picture():
    # a scan stored as two bands, one below the other: drawn as one group, not two separate pictures
    content = b"q 300 0 0 100 100 600 cm /Im Do Q q 300 0 0 100 100 500 cm /Im Do Q"
    z = zipfile.ZipFile(io.BytesIO(p2d.convert_bytes(page_pdf(content, XOBJ, extra_objs=IMG_OBJ))))
    paras = re.findall(r"<w:p[ >].*?</w:p>", z.read("word/document.xml").decode(), re.S)
    pictures = [p for p in paras if "<w:drawing>" in p]
    assert len(pictures) == 1 and pictures[0].count("<pic:pic>") == 2
