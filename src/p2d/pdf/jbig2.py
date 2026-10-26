"""JBIG2Decode (ITU-T T.88), embedded stream organisation as used in PDF (§7.4.7).

Supported: page information, generic regions (arithmetic templates 0-3 with TPGDON, and MMR),
generic refinement regions (templates 0/1, TPGRON), symbol dictionaries and text regions
(arithmetic coding, with refinement and aggregation), striped pages of unknown height.

ponytail: Huffman-coded symbol dictionaries and text regions, halftone and pattern regions and
retained bitmap contexts raise `Unsupported`; the caller leaves such an image out.

Bitmaps are kept as one Python int per row, leftmost pixel in the highest bit, 1 = black.
"""
import struct

from .ccitt import ccitt_decode
from .mq import MQDecoder
from .speedups import _c


class Unsupported(ValueError):
    pass


class Bitmap:
    __slots__ = ("w", "h", "rows")

    def __init__(self, w, h, rows=None):
        self.w, self.h = w, h
        self.rows = rows if rows is not None else [0] * h

    @classmethod
    def from_packed(cls, w, h, data):
        stride, pad = (w + 7) // 8, -w % 8
        return cls(w, h, [int.from_bytes(data[r * stride:(r + 1) * stride], "big") >> pad for r in range(h)])

    def packed(self):
        stride, pad = (self.w + 7) // 8, -self.w % 8
        return b"".join((r << pad).to_bytes(stride, "big") for r in self.rows)


def _check_size(w, h, budget=None):
    """Reject impossible sizes; `budget` ([pixels left]) bounds the work one stream may cause, so
    damaged data can't make it decode huge bitmaps."""
    if w < 0 or h < 0 or w * h > 1 << 26:
        raise ValueError("JBIG2 bitmap too large")
    if budget is not None:
        budget[0] -= w * h
        if budget[0] < 0:
            raise ValueError("JBIG2 stream decodes far more than the image holds")


# ---------------------------------------------------------------- generic region (6.2)

_DEFAULT_AT = ((3, -1, -3, -1, 2, -2, -2, -2), (3, -1), (2, -1), (2, -1))
# the context's bits as runs of neighbours: (dy, first dx, last dx, shift of the run's last pixel),
# for rows y-2, y-1 and y; with the default AT pixels they extend the runs (T.88 6.2.5.3)
_RUNS = {
    (0, True): ((-2, -2, 2, 11), (-1, -3, 3, 4), (0, -4, -1, 0)),
    (0, False): ((-2, -1, 1, 12), (-1, -2, 2, 5), (0, -4, -1, 0)),
    (1, True): ((-2, -1, 2, 9), (-1, -2, 3, 3), (0, -3, -1, 0)),
    (1, False): ((-2, -1, 2, 9), (-1, -2, 2, 4), (0, -3, -1, 0)),
    (2, True): ((-2, -1, 1, 7), (-1, -2, 2, 2), (0, -2, -1, 0)),
    (2, False): ((-2, -1, 1, 7), (-1, -2, 1, 3), (0, -2, -1, 0)),
    (3, True): ((-2, 0, -1, 0), (-1, -3, 2, 4), (0, -4, -1, 0)),
    (3, False): ((-2, 0, -1, 0), (-1, -3, 1, 5), (0, -4, -1, 0)),
}
_AT_BITS = ((4, 10, 11, 15), (3,), (2,), (4,))
_TPGD_CX = (0x9B25, 0x0795, 0x00E5, 0x0195)  # context of the "same as the row above" flag
_TO_01 = bytes.maketrans(b"\0\1", b"01")


def _pack01(row, start, w):
    """Bytes of 0/1 values -> packed bits, MSB first."""
    pad = -w % 8
    return (int(row[start:start + w].translate(_TO_01), 2) << pad).to_bytes((w + pad) // 8, "big") if w else b""


def generic_region(dec, w, h, template, at, tpgdon, cx):
    """Arithmetic generic region decoding -> packed rows. `cx` holds 65536 contexts."""
    at = tuple(at) or _DEFAULT_AT[template]
    default = at == _DEFAULT_AT[template]
    (_, lo2, hi2, s2), (_, lo1, hi1, s1), (_, lo0, _, _) = _RUNS[template, default]
    m2, m1, m0 = (1 << (hi2 - lo2 + 1)) - 1, (1 << (hi1 - lo1 + 1)) - 1, (1 << -lo0) - 1
    extra = () if default else tuple((bit, at[2 * k], at[2 * k + 1]) for k, bit in enumerate(_AT_BITS[template]))
    pad = max([4] + [abs(dx) + 1 for _, dx, _ in extra])
    zero = bytearray(w + 2 * pad)
    rows, out = [], []
    decode = dec.decode
    ltp = 0
    for y in range(h):
        if tpgdon:
            ltp ^= decode(cx, _TPGD_CX[template])
            if ltp:
                rows.append(rows[-1] if rows else zero)
                out.append(out[-1] if out else bytes((w + 7) // 8))
                continue
        r1 = rows[y - 1] if y >= 1 else zero
        r2 = rows[y - 2] if y >= 2 else zero
        row = bytearray(w + 2 * pad)
        a2 = a1 = a0 = 0
        for k in range(lo2, hi2 + 1):
            a2 = a2 << 1 | r2[pad + k]
        for k in range(lo1, hi1 + 1):
            a1 = a1 << 1 | r1[pad + k]
        n2, n1 = pad + hi2 + 1, pad + hi1 + 1
        for x in range(w):
            ctx = a2 << s2 | a1 << s1 | a0
            for bit, dx, dy in extra:
                if y + dy >= 0:
                    ctx |= (rows[y + dy] if dy else row)[pad + x + dx] << bit
            b = decode(cx, ctx)
            row[pad + x] = b
            a0 = (a0 << 1 | b) & m0
            a1 = (a1 << 1 | r1[n1 + x]) & m1
            a2 = (a2 << 1 | r2[n2 + x]) & m2
        rows.append(row)
        out.append(_pack01(row, pad, w))
    return b"".join(out)


# ---------------------------------------------------------------- refinement region (6.3)

_TPGR_CX = (0x100, 0x80)  # only the reference pixel under the one being decoded is set


def refinement_region(dec, w, h, template, ref, rw, rh, dx, dy, at, tpgron, cx):
    """Generic refinement decoding of a w x h bitmap against `ref` (packed, rw x rh) placed at
    (dx, dy) -> packed rows. `cx` holds 8192 contexts."""
    at = tuple(at) or (-1, -1, -1, -1)
    pad = 2 + max(abs(v) for v in at)
    width = w + 2 * pad
    # g[y + pad][x + pad] = reference pixel (x - dx, y - dy)
    rstride, zero = (rw + 7) // 8, bytes(width)
    g = []
    for yy in range(-pad, h + pad):
        ry = yy - dy
        if 0 <= ry < rh and rw:
            bits = format(int.from_bytes(ref[ry * rstride:(ry + 1) * rstride], "big") >> (-rw % 8), "0%db" % rw)
            bits = bits.encode().translate(bytes.maketrans(b"01", b"\0\1"))
            lo = -pad - dx  # reference column at output column -pad
            row = bytes(max(0, -lo)) + bits[max(0, lo):max(0, lo + width)]
            g.append(row.ljust(width, b"\0")[:width])
        else:
            g.append(zero)
    rows = []
    out = []
    decode = dec.decode
    ltp = 0
    ax0, ay0, ax1, ay1 = at[:4] if template == 0 else (0, 0, 0, 0)
    for y in range(h):
        if tpgron:
            ltp ^= decode(cx, _TPGR_CX[template])
        prev = rows[y - 1] if y else zero
        cur = bytearray(width)
        rows.append(cur)
        g0, g1, g2 = g[y + pad - 1], g[y + pad], g[y + pad + 1]
        for x in range(pad, w + pad):
            if ltp:
                s = g0[x - 1] + g0[x] + g0[x + 1] + g1[x - 1] + g1[x] + g1[x + 1] + g2[x - 1] + g2[x] + g2[x + 1]
                if s == 0 or s == 9:
                    cur[x] = s and 1
                    continue
            if template == 0:
                a = rows[y + ay0][x + ax0] if y + ay0 >= 0 else 0
                ctx = (cur[x - 1] | prev[x + 1] << 1 | prev[x] << 2 | a << 3 | g2[x + 1] << 4 | g2[x] << 5
                       | g2[x - 1] << 6 | g1[x + 1] << 7 | g1[x] << 8 | g1[x - 1] << 9 | g0[x + 1] << 10
                       | g0[x] << 11 | g[y + pad + ay1][x + ax1] << 12)
            else:
                ctx = (cur[x - 1] | prev[x + 1] << 1 | prev[x] << 2 | prev[x - 1] << 3 | g2[x + 1] << 4
                       | g2[x] << 5 | g1[x + 1] << 6 | g1[x] << 7 | g1[x - 1] << 8 | g0[x] << 9)
            cur[x] = decode(cx, ctx)
        out.append(_pack01(cur, pad, w))
    return b"".join(out)


class _PyMQ(MQDecoder):
    generic = generic_region
    refine = refinement_region


MQ = _c.MQ if _c else _PyMQ


# ---------------------------------------------------------------- composition

def _draw(dst, bm, x, y, op):
    """Combine `bm` into `dst` with its top-left corner at (x, y): 0 OR, 1 AND, 2 XOR, 3 XNOR, 4 REPLACE."""
    full = (1 << dst.w) - 1
    shift = dst.w - x - bm.w
    m = (((1 << bm.w) - 1) << shift if shift >= 0 else ((1 << bm.w) - 1) >> -shift) & full
    rows = dst.rows
    for i, r in enumerate(bm.rows):
        py = y + i
        if py < 0:
            continue
        if py >= dst.h:
            break
        r = (r << shift if shift >= 0 else r >> -shift) & full
        p = rows[py]
        if op == 0:
            rows[py] = p | r
        elif op == 1:
            rows[py] = p & (r | (full ^ m))
        elif op == 2:
            rows[py] = p ^ r
        elif op == 3:
            rows[py] = p ^ r ^ m
        else:
            rows[py] = (p & (full ^ m)) | r


def _crop(src, x, y, w, h):
    out = Bitmap(w, h)
    for i in range(h):
        if 0 <= y + i < src.h:
            shift = src.w - x - w
            r = src.rows[y + i]
            out.rows[i] = (r >> shift if shift >= 0 else r << -shift) & ((1 << w) - 1)
    return out


# ---------------------------------------------------------------- symbols and text (6.4, 6.5)

class _Contexts(dict):
    """Context sets of one segment, created on first use by name."""

    def __missing__(self, key):
        size = {"GB": 1 << 16, "GR": 1 << 13}.get(key, 512)
        if isinstance(key, tuple):  # ("IAID", code length)
            size = 2 << key[1]
        v = self[key] = bytearray(size)
        return v


def _refine(dec, cx, bm, w, h, template, dx, dy, at, budget):
    _check_size(w, h, budget)
    return Bitmap.from_packed(w, h, dec.refine(w, h, template, bm.packed(), bm.w, bm.h, dx, dy, at, 0, cx["GR"]))


def _text_region(dec, cx, refine, w, h, defpixel, count, strips, syms, codelen, transposed, dsoffset, corner,
                 op, rtemplate, rat, budget):
    """Decode a text region of `count` symbol instances (6.4.5) -> Bitmap."""
    _check_size(w, h, budget)
    full = (1 << w) - 1
    bm = Bitmap(w, h, [full if defpixel else 0] * h)
    integer = dec.integer
    strip_t = -integer(cx["IADT"]) * strips
    first_s = 0
    n = 0
    while n < count:
        strip_t += integer(cx["IADT"]) * strips
        first_s += integer(cx["IAFS"])
        cur_s = first_s
        while True:
            t = strip_t + (integer(cx["IAIT"]) if strips > 1 else 0)
            sid = dec.iaid(cx["IAID", codelen], codelen)
            if sid >= len(syms):
                raise ValueError("JBIG2 symbol ID out of range")
            sym = syms[sid]
            if refine and integer(cx["IARI"]):
                rdw, rdh = integer(cx["IARDW"]), integer(cx["IARDH"])
                rdx, rdy = integer(cx["IARDX"]), integer(cx["IARDY"])
                sym = _refine(dec, cx, sym, sym.w + rdw, sym.h + rdh, rtemplate, (rdw >> 1) + rdx,
                              (rdh >> 1) + rdy, rat, budget)
            # 6.4.5 3c vi-ix: TOPLEFT 1, TOPRIGHT 3, BOTTOMLEFT 0, BOTTOMRIGHT 2
            if not transposed and corner in (2, 3):
                cur_s += sym.w - 1
            elif transposed and corner in (0, 2):
                cur_s += sym.h - 1
            px, py = (t, cur_s) if transposed else (cur_s, t)
            left = px if corner in (0, 1) else px - sym.w + 1
            top = py if corner in (1, 3) else py - sym.h + 1
            _draw(bm, sym, left, top, op)
            if not transposed and corner in (0, 1):
                cur_s += sym.w - 1
            elif transposed and corner in (1, 3):
                cur_s += sym.h - 1
            n += 1
            _check_size(8, 8, budget)  # each instance costs decoding work too
            ds = integer(cx["IADS"])
            if ds is None or n >= count:
                break
            cur_s += ds + dsoffset
    return bm


def _signed_at(body, pos, n):
    return struct.unpack_from(">%db" % n, body, pos), pos + n


def _symbol_dictionary(body, syms, budget):
    flags = struct.unpack_from(">H", body)[0]
    if flags & 1:
        raise Unsupported("Huffman-coded JBIG2 symbol dictionary")
    if flags & 0x100:
        raise Unsupported("JBIG2 retained bitmap contexts")
    refagg, template, rtemplate = flags >> 1 & 1, flags >> 10 & 3, flags >> 12 & 1
    at, pos = _signed_at(body, 2, 8 if template == 0 else 2)
    rat = ()
    if refagg and rtemplate == 0:
        rat, pos = _signed_at(body, pos, 4)
    n_ex, n_new = struct.unpack_from(">II", body, pos)
    if n_new > 1 << 16:
        raise ValueError("JBIG2 symbol count too large")
    dec, cx = MQ(body, pos + 8), _Contexts()
    codelen = (len(syms) + n_new - 1).bit_length()
    new = []
    height = classes = 0
    while len(new) < n_new:
        classes += 1
        if classes > n_new + 1024:  # damaged data: height classes without symbols
            raise ValueError("JBIG2 symbol dictionary does not end")
        height += dec.integer(cx["IADH"])
        width = 0
        while True:
            dw = dec.integer(cx["IADW"])
            if dw is None:
                break
            width += dw
            if len(new) >= n_new:
                raise ValueError("JBIG2 too many symbols")
            _check_size(width, height, budget)
            if refagg:
                count = dec.integer(cx["IAAI"])
                if count is not None and count > 1:
                    bm = _text_region(dec, cx, 1, width, height, 0, count, 1, syms + new, codelen, 0, 0, 1, 0,
                                      rtemplate, rat, budget)
                else:
                    sid = dec.iaid(cx["IAID", codelen], codelen)
                    rdx, rdy = dec.integer(cx["IARDX"]), dec.integer(cx["IARDY"])
                    ref = (syms + new)[sid]
                    bm = _refine(dec, cx, ref, width, height, rtemplate, rdx, rdy, rat, budget)
            else:
                bm = Bitmap.from_packed(width, height, dec.generic(width, height, template, at, 0, cx["GB"]))
            new.append(bm)
    # 6.5.10: export flags as alternating run lengths, starting with "not exported"
    flags, export = [], False
    total = len(syms) + n_new
    for _ in range(2 * total + 2):
        if len(flags) >= total:
            break
        run = dec.integer(cx["IAEX"])
        if run is None or run < 0 or len(flags) + run > total:
            raise ValueError("bad JBIG2 export run")
        flags += [export] * run
        export = not export
    if len(flags) < total:
        raise ValueError("bad JBIG2 export flags")
    return [s for s, f in zip(syms + new, flags) if f][:n_ex]


def _region_info(body):
    w, h, x, y, f = struct.unpack_from(">IIIIB", body)
    return w, h, x, y, f & 7


def _text_segment(body, syms, budget):
    w, h, x, y, op = _region_info(body)
    flags = struct.unpack_from(">H", body, 17)[0]
    if flags & 1:
        raise Unsupported("Huffman-coded JBIG2 text region")
    refine, logstrips, corner, transposed = flags >> 1 & 1, flags >> 2 & 3, flags >> 4 & 3, flags >> 6 & 1
    sbop, defpixel, dsoffset, rtemplate = flags >> 7 & 3, flags >> 9 & 1, flags >> 10 & 31, flags >> 15
    if dsoffset > 15:
        dsoffset -= 32
    pos, rat = 19, ()
    if refine and rtemplate == 0:
        rat, pos = _signed_at(body, pos, 4)
    count = struct.unpack_from(">I", body, pos)[0]
    if count > 1 << 22:
        raise ValueError("JBIG2 text region too large")
    dec = MQ(body, pos + 4)
    codelen = (len(syms) - 1).bit_length() if syms else 0
    bm = _text_region(dec, _Contexts(), refine, w, h, defpixel, count, 1 << logstrips, syms, codelen, transposed,
                      dsoffset, corner, sbop, rtemplate, rat, budget)
    return bm, x, y, op


def _generic_segment(body, budget):
    w, h, x, y, op = _region_info(body)
    _check_size(w, h, budget)
    flags = body[17]
    mmr, template, tpgdon = flags & 1, flags >> 1 & 3, flags >> 3 & 1
    if mmr:
        rows = ccitt_decode(body[18:], {"K": -1, "Columns": w, "BlackIs1": True}, h) if w else b""
    else:
        at, pos = _signed_at(body, 18, 8 if template == 0 else 2)
        rows = MQ(body, pos).generic(w, h, template, at, tpgdon, bytearray(1 << 16))
    return Bitmap.from_packed(w, h, rows), x, y, op


def _refinement_segment(body, ref, budget):
    w, h, x, y, op = _region_info(body)
    _check_size(w, h, budget)
    flags = body[17]
    template, tpgron = flags & 1, flags >> 1 & 1
    at, pos = ((), 18) if template else _signed_at(body, 18, 4)
    rows = MQ(body, pos).refine(w, h, template, ref.packed(), ref.w, ref.h, 0, 0, at, tpgron, bytearray(1 << 13))
    return Bitmap.from_packed(w, h, rows), x, y, op


# ---------------------------------------------------------------- segments and pages (7.2, 7.4.8)

def _segments(buf):
    pos, n = 0, len(buf)
    while pos + 11 <= n:
        num, flags = struct.unpack_from(">IB", buf, pos)
        pos += 5
        count = buf[pos] >> 5
        if count == 7:
            count = struct.unpack_from(">I", buf, pos)[0] & 0x1FFFFFFF
            pos += 4 + (count + 8) // 8
        else:
            pos += 1
        size = 1 if num <= 256 else 2 if num <= 65536 else 4
        refs = [int.from_bytes(buf[pos + i * size:pos + (i + 1) * size], "big") for i in range(count)]
        pos += count * size + (4 if flags & 64 else 1)
        length = struct.unpack_from(">I", buf, pos)[0]
        pos += 4
        if length == 0xFFFFFFFF:
            raise Unsupported("JBIG2 segment of unknown length")
        yield num, flags & 63, refs, buf[pos:pos + length]
        pos += length


class _Page(Bitmap):
    __slots__ = ("default", "op", "override", "grow")

    def ensure(self, h):
        """Pages of unknown height (striping) grow as regions arrive."""
        if self.grow and h > self.h:
            self.rows += [((1 << self.w) - 1) if self.default else 0] * (h - self.h)
            self.h = h


def jbig2_decode(data, globals_data, width, height):
    """Embedded JBIG2 stream (plus its JBIG2Globals) -> width x height packed rows, 1 = white."""
    symbols, regions, page = {}, {}, None
    budget = [16 * width * height + (1 << 20)]
    for buf in (globals_data, data):
        for num, kind, refs, body in _segments(buf or b""):
            if kind == 0:
                symbols[num] = _symbol_dictionary(body, [s for r in refs for s in symbols.get(r, ())], budget)
            elif kind == 48:
                w, h, _, _, f = struct.unpack_from(">IIIIB", body)
                _check_size(w, 0 if h == 0xFFFFFFFF else h)
                if w > 4 * width + 64 or (h != 0xFFFFFFFF and h > 4 * height + 64):
                    raise ValueError("JBIG2 page much larger than the image")
                page = _Page(w, 0 if h == 0xFFFFFFFF else h)
                page.default, page.op, page.override, page.grow = f >> 2 & 1, f >> 3 & 3, f >> 6 & 1, h == 0xFFFFFFFF
                if page.default:
                    page.rows = [(1 << w) - 1] * page.h
            elif kind in (4, 6, 7, 36, 38, 39, 40, 42, 43):
                if kind in (4, 6, 7):
                    bm, x, y, op = _text_segment(body, [s for r in refs for s in symbols.get(r, ())], budget)
                elif kind >= 40:
                    w, h, x, y, _ = _region_info(body)
                    ref = regions.pop(refs[0], None) if refs else None
                    if ref is None and page is not None:
                        ref = _crop(page, x, y, w, h)
                    bm, x, y, op = _refinement_segment(body, ref or Bitmap(w, h), budget)
                else:
                    bm, x, y, op = _generic_segment(body, budget)
                if kind in (4, 36, 40):  # intermediate: kept for a later refinement
                    regions[num] = bm
                elif page is not None:
                    page.ensure(y + bm.h)
                    _draw(page, bm, x, y, op if page.override else page.op)
            elif kind == 50 and page is not None:
                page.ensure(struct.unpack_from(">I", body)[0] + 1)
            elif kind in (49, 51) and page is not None:
                break
            elif kind in (16, 20, 22, 23):
                raise Unsupported("JBIG2 halftone region")
    if page is None:
        raise ValueError("JBIG2 stream without a page")
    stride, pad = (width + 7) // 8, -width % 8
    full = (1 << width) - 1
    out = []
    for y in range(height):
        r = page.rows[y] if y < page.h else 0
        r = r >> (page.w - width) if page.w >= width else r << (width - page.w)
        out.append(((~r & full) << pad).to_bytes(stride, "big"))
    return b"".join(out)
