"""Image codecs: MQ arithmetic decoder, JBIG2, JPEG 2000, JPEG, each through the Python and (when built) the C kernels."""
import random
import struct
import time
from pathlib import Path

import pytest
from jbig2enc import MQEncoder, generic_segment, page_info, region_info, segment, symbol_dictionary, text_region
from test_images import one_image, png_info

from p2d.model.images import image_data
from p2d.pdf import jbig2, jpeg, jpx
from p2d.pdf.mq import MQDecoder
from p2d.pdf.speedups import _c


@pytest.fixture(params=["python", "c"])
def kernels(request, monkeypatch):
    """Run a test once with the pure-Python kernels and once with the compiled ones."""
    if request.param == "c":
        if _c is None:
            pytest.skip("p2d._speedups is not built")
        monkeypatch.setattr(jbig2, "MQ", _c.MQ)
        monkeypatch.setattr(jpx, "t1_block", _c.t1_block)
        monkeypatch.setattr(jpx, "idwt_level", _c.idwt_level)
        monkeypatch.setattr(jpx, "to_samples", _c.to_samples)
        monkeypatch.setattr(jpx, "inverse_mct", _c.inverse_mct)
        monkeypatch.setattr(jpeg, "jpeg_frame", _c.jpeg_frame)
        monkeypatch.setattr(jpeg, "jpeg_encode_scan", _c.jpeg_encode_scan)
    else:
        monkeypatch.setattr(jbig2, "MQ", jbig2._PyMQ)
        monkeypatch.setattr(jpx, "t1_block", jpx._t1_block)
        monkeypatch.setattr(jpx, "idwt_level", jpx._idwt_level)
        monkeypatch.setattr(jpx, "to_samples", jpx._to_samples)
        monkeypatch.setattr(jpx, "inverse_mct", jpx._inverse_mct)
        monkeypatch.setattr(jpeg, "jpeg_frame", jpeg._jpeg_frame)
        monkeypatch.setattr(jpeg, "jpeg_encode_scan", jpeg._jpeg_encode_scan)
    return request.param


def test_mq_round_trip(kernels):
    rnd = random.Random(7)
    decisions = [(i % 13, int(rnd.random() < (0.05 if i % 13 < 9 else 0.5))) for i in range(5000)]
    enc, cx = MQEncoder(), bytearray(13)
    for i, d in decisions:
        enc.encode(cx, i, d)
    data = enc.flush()
    dec, cx = jbig2.MQ(data), bytearray(13)
    assert [dec.decode(cx, i) for i, _ in decisions] == [d for _, d in decisions]


def test_mq_integers(kernels):
    values = [0, 3, -4, 19, 20, 83, 84, 339, 340, 4435, 4436, 100000, -77, None, 1, -1]
    enc, cx, ids = MQEncoder(), bytearray(512), bytearray(2 << 5)
    for v in values:
        enc.integer(cx, v)
        enc.iaid(ids, 21, 5)
    dec, cx, ids = jbig2.MQ(enc.flush()), bytearray(512), bytearray(2 << 5)
    assert [(dec.integer(cx), dec.iaid(ids, 5))[0] for _ in values] == values


def test_mq_reads_ones_past_the_end():
    # an empty stream must not fail: the decoder feeds 0xFF bytes after the data
    dec, cx = MQDecoder(b""), bytearray(1)
    assert [dec.decode(cx, 0) for _ in range(40)]


L_SHAPE = [[1, 0, 0, 0], [1, 0, 0, 0], [1, 0, 0, 0], [1, 1, 1, 1], [0, 0, 0, 0]]
BOX = [[1, 1, 1, 1, 1], [1, 0, 0, 0, 1], [1, 0, 1, 0, 1], [1, 0, 0, 0, 1], [1, 1, 1, 1, 1]]


def blank(w, h):
    return [[0] * w for _ in range(h)]


def paste(page, bm, x, y):
    for j, row in enumerate(bm):
        for i, v in enumerate(row):
            page[y + j][x + i] |= v


def unpack(data, w, h):
    """Packed rows with 1 = white -> rows of 0/1 with 1 = black."""
    stride = (w + 7) // 8
    return [[1 - (data[y * stride + x // 8] >> (7 - x % 8) & 1) for x in range(w)] for y in range(h)]


def test_jbig2_symbols_text_and_generic_regions(kernels):
    w, h = 40, 24
    placements = [(0, 2, 1), (1, 7, 1), (0, 14, 1), (1, 3, 9)]
    stripes = [[(x + y) % 3 == 0 for x in range(16)] for y in range(3)]
    generic = [list(map(int, stripes[0]))] * 3 + [list(map(int, stripes[1]))] + [[0] * 16] * 2 + \
              [list(map(int, stripes[2]))]
    stream = (page_info(w, h) + symbol_dictionary(1, [L_SHAPE, BOX])
              + text_region(2, w, h, placements, [4, 5], refs=[1]) + generic_segment(3, generic, 20, 15, tpgdon=True))
    expect = blank(w, h)
    for sid, x, y in placements:
        paste(expect, (L_SHAPE, BOX)[sid], x, y)
    paste(expect, generic, 20, 15)
    assert unpack(jbig2.jbig2_decode(stream, b"", w, h), w, h) == expect


def test_jbig2_globals_and_mmr_region():
    # MMR (T.6) generic region: a white row, then white 2 / black 4 / white 2
    g4 = int(("1" + "001" + "0111" + "011" + "1").ljust(16, "0"), 2).to_bytes(2, "big")
    mmr = segment(1, 38, region_info(8, 2, 0, 0) + b"\x01" + g4)
    assert unpack(jbig2.jbig2_decode(mmr, page_info(8, 2), 8, 2), 8, 2) == [[0] * 8, [0, 0, 1, 1, 1, 1, 0, 0]]


def test_jbig2_image_becomes_a_gray_png():
    stream = page_info(8, 2) + generic_segment(1, [[1, 0, 0, 0, 0, 0, 0, 1], [0, 1, 1, 1, 1, 1, 1, 0]], 0, 0)
    doc, im = one_image(b"/Type /XObject /Subtype /Image /Width 8 /Height 2 /ColorSpace /DeviceGray "
                        b"/BitsPerComponent 1 /Filter /JBIG2Decode", stream)
    ext, png = image_data(doc, im)
    color_type, _, _, rows = png_info(png)
    assert ext == "png" and color_type == 0 and rows == b"\x7e\x81"  # black is 0


def test_damaged_jbig2_is_left_out():
    stream = page_info(8, 2) + generic_segment(1, [[1] * 8, [0] * 8], 0, 0)
    doc, im = one_image(b"/Type /XObject /Subtype /Image /Width 8 /Height 2 /ColorSpace /DeviceGray "
                        b"/BitsPerComponent 1 /Filter /JBIG2Decode", stream[:20] + struct.pack(">I", 999999))
    assert image_data(doc, im) is None


DATA = Path(__file__).parent / "data"
W, H = 33, 20


def source(x, y):
    """The test picture the codestreams in tests/data were made from (gradients and a checker)."""
    return (x * 7 + y * 3) % 256, (x * 255 // 32) ^ (16 if (x // 4 + y // 4) % 2 else 0), y * 255 // 19


def plane(c):
    return bytes(source(x, y)[c] for y in range(H) for x in range(W))


def jp2(codestream, colorspace):
    """Wrap a codestream in a minimal JP2 file (signature, ftyp, jp2h with ihdr and colr)."""
    def box(kind, body):
        return struct.pack(">I", len(body) + 8) + kind + body
    nc = struct.unpack_from(">H", codestream, 40)[0]
    ihdr = box(b"ihdr", struct.pack(">IIHBBBB", H, W, nc, 7, 7, 0, 0))
    colr = box(b"colr", b"\x01\x00\x00" + struct.pack(">I", colorspace))
    return (box(b"jP  ", b"\r\n\x87\n") + box(b"ftyp", b"jp2 \0\0\0\0jp2 ") + box(b"jp2h", ihdr + colr)
            + box(b"jp2c", codestream))


def test_jpx_lossless_53_is_exact(kernels):
    img = jpx.jpx_decode((DATA / "gray-lossless.j2c").read_bytes())
    assert (img.width, img.height, len(img.planes)) == (W, H, 1)
    assert img.planes[0] == plane(1)


def test_jpx_lossy_97_with_ict(kernels):
    img = jpx.jpx_decode(jp2((DATA / "rgb-lossy.j2c").read_bytes(), 16))
    assert img.colorspace == 16 and len(img.planes) == 3
    for c in range(3):
        assert max(abs(a - b) for a, b in zip(img.planes[c], plane(c))) <= 2


JPX_IMG = b"/Type /XObject /Subtype /Image /Width 33 /Height 20 /Filter /JPXDecode"


def test_lossy_jpx_becomes_a_jpeg_in_the_jp2_colour_space():
    doc, im = one_image(JPX_IMG, jp2((DATA / "rgb-lossy.j2c").read_bytes(), 16))
    ext, data = image_data(doc, im)
    w, h, nc, samples = jpeg.jpeg_decode(data)
    assert ext == "jpeg" and (w, h, nc) == (W, H, 3)
    # 4:2:0 chroma loses some of the test picture's pixel-level colour detail
    assert mean_diff(samples[1::3], plane(1)) < 7


def test_lossless_jpx_stays_exact():
    doc, im = one_image(JPX_IMG + b" /ColorSpace /DeviceGray", (DATA / "gray-lossless.j2c").read_bytes())
    ext, png = image_data(doc, im)
    color_type, _, _, rows = png_info(png)
    assert ext == "png" and color_type == 0 and rows == plane(1)


def test_jpx_under_an_indexed_colour_space_gives_palette_indices():
    palette = bytes(v for i in range(256) for v in (i, 255 - i, 0))
    cs = b" /ColorSpace [/Indexed /DeviceRGB 255 <%s>]" % palette.hex().encode()
    doc, im = one_image(JPX_IMG + cs, (DATA / "gray-lossless.j2c").read_bytes())
    color_type, pal, _, rows = png_info(image_data(doc, im)[1])
    assert color_type == 3 and pal == palette and rows == plane(1)


def mean_diff(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def test_jpeg_baseline_gray(kernels):
    w, h, nc, samples = jpeg.jpeg_decode((DATA / "gray-baseline.jpg").read_bytes())
    assert (w, h, nc) == (W, H, 1)
    assert max(abs(a - b) for a, b in zip(samples, plane(1))) <= 3


def test_jpeg_baseline_and_progressive_420(kernels):
    # rgb-baseline.rgb: the pixels ImageIO decodes from rgb-baseline.jpg (its chroma smoothing differs a little)
    ref = (DATA / "rgb-baseline.rgb").read_bytes()
    baseline = jpeg.jpeg_decode((DATA / "rgb-baseline.jpg").read_bytes())
    progressive = jpeg.jpeg_decode((DATA / "rgb-progressive.jpg").read_bytes())
    assert baseline[:3] == progressive[:3] == (W, H, 3)
    assert mean_diff(baseline[3], ref) < 1.5 and mean_diff(progressive[3], ref) < 1.5


def jpeg_image(name, extra=b"", mask=None):
    data = (DATA / name).read_bytes()
    cs = b"/DeviceCMYK" if name.startswith("cmyk") else b"/DeviceRGB" if name.startswith("rgb") else b"/DeviceGray"
    w, h = (16, 8) if name.startswith("cmyk") else (W, H)
    head = (b"/Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s /BitsPerComponent 8 "
            b"/Filter /DCTDecode %s" % (w, h, cs, extra))
    return one_image(head, data, mask)


def test_plain_jpeg_is_embedded_unchanged():
    doc, im = jpeg_image("rgb-baseline.jpg")
    assert image_data(doc, im) == ("jpeg", (DATA / "rgb-baseline.jpg").read_bytes())


def test_jpeg_with_a_soft_mask_becomes_a_transparent_png():
    mask = (b"/Type /XObject /Subtype /Image /Width 33 /Height 20 /ColorSpace /DeviceGray /BitsPerComponent 8",
            bytes(255 if x < 16 else 0 for y in range(H) for x in range(W)))
    doc, im = jpeg_image("rgb-baseline.jpg", mask=mask)
    ext, png = image_data(doc, im)
    color_type, _, _, rows = png_info(png)
    assert ext == "png" and color_type == 6 and rows[3::4] == mask[1]


def test_inverted_gray_jpeg_is_reencoded():
    doc, im = jpeg_image("gray-baseline.jpg", b"/Decode [1 0]")
    ext, data = image_data(doc, im)
    w, h, nc, samples = jpeg.jpeg_decode(data)
    assert ext == "jpeg" and (w, h, nc) == (W, H, 1)
    assert max(abs(255 - a - b) for a, b in zip(samples, plane(1))) <= 8


def test_cmyk_jpeg_becomes_rgb():
    # Adobe-style inverted CMYK, as Photoshop and ImageIO write it, with the Decode array PDF needs for it:
    # cyan on the left, black on the right
    # (re-encoded as an RGB JPEG, so Word shows it the same way every PDF viewer does)
    doc, im = jpeg_image("cmyk-adobe.jpg", b"/Decode [1 0 1 0 1 0 1 0]")
    ext, data = image_data(doc, im)
    w, h, nc, rows = jpeg.jpeg_decode(data)
    assert ext == "jpeg" and nc == 3
    left, right = rows[0:3], rows[13 * 3:14 * 3]
    assert max(left[0], abs(left[1] - 255), abs(left[2] - 255)) <= 12 and max(right) <= 12


def damaged(data, rnd, count):
    """Truncated copies and copies with a few random bytes changed."""
    for _ in range(count):
        d = bytearray(data)
        if rnd.random() < 0.3:
            d = d[:rnd.randrange(len(d))]
        else:
            for _ in range(rnd.randint(1, 4)):
                d[rnd.randrange(len(d))] = rnd.randrange(256)
        yield bytes(d)


def test_damaged_streams_fail_cleanly(kernels):
    # whatever the bytes, a decoder returns or raises: it never crashes the process or hangs
    rnd = random.Random(11)
    page = (page_info(40, 24) + symbol_dictionary(1, [L_SHAPE, BOX])
            + text_region(2, 40, 24, [(0, 2, 1), (1, 7, 1)], [4, 5], refs=[1]))
    cases = [(page, lambda d: jbig2.jbig2_decode(d, b"", 40, 24))]
    cases += [((DATA / name).read_bytes(), lambda d: jpx.jpx_decode(d, (W, H)))
              for name in ("gray-lossless.j2c", "rgb-lossy.j2c")]
    cases += [((DATA / name).read_bytes(), lambda d: jpeg.jpeg_decode(d, None, (W, H)))
              for name in ("gray-baseline.jpg", "rgb-progressive.jpg")]
    for data, decode in cases:
        for d in damaged(data, rnd, 150):
            started = time.monotonic()
            try:
                decode(d)
            except Exception:
                pass
            assert time.monotonic() - started < 60


def test_cmyk_conversion_matches_in_c():
    if _c is None:
        pytest.skip("p2d._speedups is not built")
    from p2d.model.images import _py_cmyk_to_rgb
    data = bytes(random.Random(5).randrange(256) for _ in range(4 * 999 + 3))
    assert _c.cmyk_to_rgb(data) == _py_cmyk_to_rgb(data)


def test_jpeg_encoder_round_trip(kernels):
    rgb = bytes(v for y in range(H) for x in range(W) for v in source(x, y))
    for ncomp, samples in ((1, plane(1)), (3, rgb)):
        data = jpeg.jpeg_encode(W, H, ncomp, samples, 95)
        w, h, nc, decoded = jpeg.jpeg_decode(data)
        assert (w, h, nc) == (W, H, ncomp)
        # the test picture has pixel-level detail, which 4:2:0 chroma can't keep exactly
        assert mean_diff(decoded, samples) < (2 if ncomp == 1 else 7)
