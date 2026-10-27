"""A small MQ / JBIG2 encoder for the tests (T.88 Annex E and the segment syntax of 7.2-7.4).

It shares only the state table with the decoder; the encoding procedure and the context
numbering of generic regions are written out directly from the standard, pixel by pixel.
"""
import struct

from p2d.pdf.mq import AFTER_LPS, AFTER_MPS, QE


class MQEncoder:
    def __init__(self):
        self.a, self.c, self.ct = 0x8000, 0, 12
        self.out = bytearray([0])  # out[-1] is the byte B; the leading 0 stands in for BPST - 1

    def encode(self, cx, i, d):
        st = cx[i]
        qe = QE[st >> 1]
        self.a -= qe
        if d == st & 1:
            if self.a & 0x8000:
                self.c += qe
                return
            if self.a < qe:
                self.a = qe
            else:
                self.c += qe
            cx[i] = AFTER_MPS[st]
        else:
            if self.a < qe:
                self.c += qe
            else:
                self.a = qe
            cx[i] = AFTER_LPS[st]
        while True:
            self.a <<= 1
            self.c <<= 1
            self.ct -= 1
            if self.ct == 0:
                self._byte_out()
            if self.a & 0x8000:
                break

    def _byte_out(self):
        o = self.out
        if o[-1] == 0xFF:
            o.append(self.c >> 20)
            self.c &= 0xFFFFF
            self.ct = 7
            return
        if self.c >= 0x8000000:
            o[-1] += 1
            if o[-1] == 0xFF:
                self.c &= 0x7FFFFFF
                o.append(self.c >> 20)
                self.c &= 0xFFFFF
                self.ct = 7
                return
        o.append((self.c >> 19) & 0xFF)
        self.c &= 0x7FFFF
        self.ct = 8

    def flush(self):
        temp = self.c + self.a
        self.c |= 0xFFFF
        if self.c >= temp:
            self.c -= 0x8000
        self.c <<= self.ct
        self._byte_out()
        self.c <<= self.ct
        self._byte_out()
        if self.out[-1] != 0xFF:
            self.out.append(0xFF)
        self.out.append(0xAC)
        return bytes(self.out[1:])

    def integer(self, cx, v):
        """IAx; v None encodes out-of-band."""
        prev = 1

        def bits(val, n):
            nonlocal prev
            for k in range(n - 1, -1, -1):
                b = val >> k & 1
                self.encode(cx, prev, b)
                prev = (prev << 1 | b) if prev < 256 else ((prev << 1 | b) & 511 | 256)

        sign, m = (1, 0) if v is None else (int(v < 0), abs(v))
        bits(sign, 1)
        for prefix, lo, n in ((0b0, 0, 2), (0b10, 4, 4), (0b110, 20, 6), (0b1110, 84, 8), (0b11110, 340, 12)):
            if m < lo + (1 << n):
                bits(prefix, prefix.bit_length() or 1)
                bits(m - lo, n)
                return
        bits(0b11111, 5)
        bits(m - 4436, 32)

    def iaid(self, cx, v, n):
        prev = 1
        for k in range(n - 1, -1, -1):
            b = v >> k & 1
            self.encode(cx, prev, b)
            prev = prev << 1 | b


# template 0 context, bit 15 down to bit 0 (A4, A3, A2, A1 at their default places)
_T0 = [(-2, -2), (-1, -2), (0, -2), (1, -2), (2, -2), (-3, -1), (-2, -1), (-1, -1), (0, -1), (1, -1), (2, -1),
       (3, -1), (-4, 0), (-3, 0), (-2, 0), (-1, 0)]


def encode_generic(enc, bitmap, cx, tpgdon=False):
    """Template 0 with default AT pixels; bitmap is a list of rows of 0/1."""
    h, w = len(bitmap), len(bitmap[0]) if bitmap else 0
    get = lambda x, y: bitmap[y][x] if 0 <= y and 0 <= x < w else 0
    ltp = 0
    for y in range(h):
        if tpgdon:
            same = bitmap[y] == (bitmap[y - 1] if y else [0] * w)
            enc.encode(cx, 0x9B25, int(same) ^ ltp)
            ltp = int(same)
            if same:
                continue
        for x in range(w):
            ctx = 0
            for dx, dy in _T0:
                ctx = ctx << 1 | get(x + dx, y + dy)
            enc.encode(cx, ctx, bitmap[y][x])


def segment(num, kind, data, refs=()):
    return struct.pack(">IBB", num, kind, len(refs) << 5) + bytes(refs) + b"\x01" + struct.pack(">I", len(data)) + data


def region_info(w, h, x, y, op=0):
    return struct.pack(">IIIIB", w, h, x, y, op)


DEFAULT_AT = struct.pack(">8b", 3, -1, -3, -1, 2, -2, -2, -2)


def page_info(w, h):
    return segment(0, 48, struct.pack(">IIIIBH", w, h, 0, 0, 0, 0))


def generic_segment(num, bitmap, x, y, tpgdon=False):
    enc = MQEncoder()
    encode_generic(enc, bitmap, bytearray(1 << 16), tpgdon)
    flags = 8 if tpgdon else 0
    return segment(num, 38, region_info(len(bitmap[0]), len(bitmap), x, y) + bytes([flags]) + DEFAULT_AT + enc.flush())


def symbol_dictionary(num, symbols):
    """All symbols of one height class, all exported."""
    enc, cx = MQEncoder(), {}
    ctx = lambda name: cx.setdefault(name, bytearray(1 << 16 if name == "GB" else 512))
    height = len(symbols[0])
    enc.integer(ctx("IADH"), height)
    width = 0
    for s in symbols:
        enc.integer(ctx("IADW"), len(s[0]) - width)
        width = len(s[0])
        encode_generic(enc, s, ctx("GB"))
    enc.integer(ctx("IADW"), None)
    enc.integer(ctx("IAEX"), 0)
    enc.integer(ctx("IAEX"), len(symbols))
    head = struct.pack(">H", 0) + DEFAULT_AT + struct.pack(">II", len(symbols), len(symbols))
    return segment(num, 0, head + enc.flush())


def text_region(num, w, h, placements, widths, refs):
    """One strip per placement row; placements: [(symbol id, x, y)] with y the top (TOPLEFT corner),
    sorted by y then x, symbols in the same strip sharing y."""
    enc, cx = MQEncoder(), {}
    ctx = lambda name, size=512: cx.setdefault(name, bytearray(size))
    codelen = (len(widths) - 1).bit_length()
    strips = {}
    for sid, x, y in placements:
        strips.setdefault(y, []).append((x, sid))
    enc.integer(ctx("IADT"), 0)
    strip_t, first_s = 0, 0
    for y in sorted(strips):
        enc.integer(ctx("IADT"), y - strip_t)
        strip_t = y
        cur = None
        for x, sid in sorted(strips[y]):
            if cur is None:
                enc.integer(ctx("IAFS"), x - first_s)
                first_s = x
            else:
                enc.integer(ctx("IADS"), x - cur)
            enc.iaid(ctx("IAID", 2 << codelen), sid, codelen)
            cur = x + widths[sid] - 1
        enc.integer(ctx("IADS"), None)
    flags = 1 << 4  # REFCORNER TOPLEFT, one strip of height 1, OR
    data = region_info(w, h, 0, 0) + struct.pack(">HI", flags, len(placements)) + enc.flush()
    return segment(num, 6, data, refs)
