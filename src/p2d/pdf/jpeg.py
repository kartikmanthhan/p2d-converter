"""DCTDecode (JPEG, ITU-T T.81): Huffman-coded baseline, extended and progressive frames -> samples.

JPEGs are normally embedded in the .docx as they are; this decoder is only for the cases where
the pixels are needed (transparency, CMYK, Decode arrays, spot colours).

ponytail: arithmetic-coded, lossless and 12-bit JPEGs return None (left to the caller as-is);
chroma subsampled other than 2x1 or 2x2 is upsampled by pixel replication.
"""
import math
import struct

from .speedups import _c

ZIGZAG = (0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7,
          14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59, 52, 45, 38, 31, 39,
          46, 53, 60, 61, 54, 47, 55, 62, 63)


def jpeg_decode(data, color_transform=None, size=None):
    """JPEG bytes -> (width, height, ncomp, interleaved 8-bit samples), or None if unsupported
    (or, with `size` (w, h), when the frame has another size).

    3 components come out RGB and 4 CMYK when the colour transform applies (Adobe APP14 marker,
    overridden by the PDF ColorTransform parameter); otherwise as stored.
    """
    frame = _parse(bytes(data))
    if frame is None:
        return None
    width, height, comps, scans, adobe = frame
    if size and (width, height) != tuple(size):
        return None
    if color_transform is None:
        color_transform = adobe if adobe is not None else int(len(comps) == 3)
    out = jpeg_frame(width, height, comps, scans, int(color_transform))
    return width, height, len(comps), out


def _parse(data):
    """Markers -> (width, height, [(h, v, qtable natural order)], [scan], adobe transform or None).

    A scan is (component indices, [(dc table, ac table)], ss, se, ah, al, restart interval,
    entropy-coded bytes with the RST markers still in). Huffman tables are (16 counts, values).
    """
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    pos = 2
    qt, dc, ac = {}, {}, {}
    frame = None
    scans = []
    restart = 0
    adobe = None
    n = len(data)
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xFF, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 1 if marker == 0xFF else 2
            continue
        if marker == 0xD9:
            break
        length = struct.unpack_from(">H", data, pos + 2)[0]
        seg = data[pos + 4:pos + 2 + length]
        pos += 2 + length
        if marker == 0xDB:
            p = 0
            while p < len(seg):
                pq, tq = seg[p] >> 4, seg[p] & 15
                vals = struct.unpack_from(">64H", seg, p + 1) if pq else seg[p + 1:p + 65]
                table = [0] * 64
                for i, v in enumerate(vals):
                    table[ZIGZAG[i]] = v
                qt[tq] = tuple(table)
                p += 129 if pq else 65
        elif marker == 0xC4:
            p = 0
            while p + 17 <= len(seg):
                tc, th = seg[p] >> 4, seg[p] & 15
                counts = tuple(seg[p + 1:p + 17])
                total = sum(counts)
                (ac if tc else dc)[th] = (counts, bytes(seg[p + 17:p + 17 + total]))
                p += 17 + total
        elif marker in (0xC0, 0xC1, 0xC2):
            precision, height, width, nf = struct.unpack_from(">BHHB", seg)
            if precision != 8 or not width or not height or width * height > 1 << 28:
                return None
            ids = {}
            comps = []
            for i in range(nf):
                cid, hv, tq = seg[6 + 3 * i:9 + 3 * i]
                ids[cid] = i
                comps.append([hv >> 4, hv & 15, tq])
            frame = (width, height, comps, ids, marker == 0xC2)
        elif 0xC3 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return None  # lossless, hierarchical or arithmetic coding
        elif marker == 0xDD:
            restart = struct.unpack_from(">H", seg)[0]
        elif marker == 0xEE and seg[:5] == b"Adobe" and len(seg) >= 12:
            adobe = seg[11]
        elif marker == 0xDA:
            if frame is None:
                raise ValueError("JPEG scan before frame header")
            ns = seg[0]
            idx, tables = [], []
            for i in range(ns):
                cid, t = seg[1 + 2 * i:3 + 2 * i]
                idx.append(frame[3][cid] if cid in frame[3] else i)
                tables.append((dc.get(t >> 4), ac.get(t & 15)))
            ss, se, a = seg[1 + 2 * ns:4 + 2 * ns]
            # entropy-coded data: up to the next marker other than RSTn
            end = pos
            while True:
                end = data.find(b"\xff", end)
                if end < 0 or end + 1 >= n:
                    end = n
                    break
                m = data[end + 1]
                if m == 0 or 0xD0 <= m <= 0xD7 or m == 0xFF:
                    end += 1 if m == 0xFF else 2
                    continue
                break
            if not frame[4]:
                ss, se, a = 0, 63, 0
            scans.append((tuple(idx), tuple(tables), ss, se, a >> 4, a & 15, restart, data[pos:end]))
            pos = end
    if frame is None or not scans:
        raise ValueError("JPEG without frame or scans")
    width, height, comps, _, progressive = frame
    comps = [(h, v, qt.get(tq, (1,) * 64)) for h, v, tq in comps]
    return width, height, comps, scans, adobe


# ---------------------------------------------------------------- the frame kernel

class _Huffman:
    __slots__ = ("lookup",)

    def __init__(self, table):
        if table is None:
            raise ValueError("JPEG scan uses an undefined Huffman table")
        counts, values = table
        lookup = [None] * 65536  # next 16 bits -> (code length, value)
        code = k = 0
        for length in range(1, 17):
            for _ in range(counts[length - 1]):
                if k >= len(values) or code >= 1 << length:
                    raise ValueError("bad JPEG Huffman table")
                span = 1 << (16 - length)
                lookup[code * span:(code + 1) * span] = [(length, values[k])] * span
                code += 1
                k += 1
            code <<= 1
        self.lookup = lookup


class _Bits:
    __slots__ = ("data", "pos", "end")

    def __init__(self, data):
        self.data = data + b"\0\0\0\0"
        self.pos, self.end = 0, len(data) * 8

    def huff(self, table):
        p = self.pos
        hit = table.lookup[(int.from_bytes(self.data[p >> 3:(p >> 3) + 3], "big") >> (8 - (p & 7))) & 0xFFFF]
        if hit is None or p >= self.end:
            raise ValueError("bad JPEG Huffman code")
        self.pos = p + hit[0]
        return hit[1]

    def bits(self, n):
        if not n:
            return 0
        p = self.pos
        self.pos = p + n
        v = int.from_bytes(self.data[p >> 3:(p >> 3) + 4], "big")
        return (v >> (32 - (p & 7) - n)) & ((1 << n) - 1)

    def extend(self, s):
        v = self.bits(s)
        return v - (1 << s) + 1 if v < 1 << (s - 1) else v


def _intervals(data):
    """Entropy-coded data -> its restart intervals, byte stuffing removed."""
    out, start, i = [], 0, 0
    while True:
        i = data.find(b"\xff", i)
        if i < 0 or i + 1 >= len(data):
            break
        if 0xD0 <= data[i + 1] <= 0xD7:
            out.append(data[start:i])
            start = i = i + 2
        else:
            i += 1
    out.append(data[start:])
    return [d.replace(b"\xff\x00", b"\xff") for d in out]


def _decode_scan(scan, comps, coefs, geom, mcus_x, mcus_y):
    idx, tables, ss, se, ah, al, restart, data = scan
    huffs = [(_Huffman(dct) if ss == 0 and ah == 0 else None, _Huffman(act) if se > 0 else None)
             for dct, act in tables]
    if len(idx) == 1:
        c = idx[0]
        bpl, bpc = geom[c][0], geom[c][1]
        stride = geom[c][2]
        units = [((n // bpl) * stride + n % bpl,) for n in range(bpl * bpc)]
        unit_comps = (0,)
    else:
        units = []
        for my in range(mcus_y):
            for mx in range(mcus_x):
                u = []
                for c in idx:
                    h, v = comps[c][0], comps[c][1]
                    stride = geom[c][2]
                    u += [(my * v + j) * stride + mx * h + k for j in range(v) for k in range(h)]
                units.append(tuple(u))
        unit_comps = tuple(i for i, c in enumerate(idx) for _ in range(comps[c][0] * comps[c][1]))
    per = restart or len(units)
    eobrun = 0
    for n, seg in enumerate(_intervals(data)):
        chunk = units[n * per:(n + 1) * per]
        if not chunk:
            break
        bits = _Bits(seg)
        preds = [0] * len(idx)
        eobrun = 0
        try:
            for u in chunk:
                for k, b in enumerate(u):
                    i = unit_comps[k]
                    blk = coefs[idx[i]]
                    off = b * 64
                    dct, act = huffs[i]
                    if ss == 0:  # DC (and, sequential, the whole block)
                        if ah == 0:
                            t = bits.huff(dct)
                            preds[i] += bits.extend(t) if t else 0
                            blk[off] = preds[i] << al
                        elif bits.bits(1):
                            blk[off] |= 1 << al
                        if se == 0:
                            continue
                    if ah == 0:  # AC first pass
                        if eobrun:
                            eobrun -= 1
                            continue
                        z = max(ss, 1)
                        while z <= se:
                            rs = bits.huff(act)
                            s, r = rs & 15, rs >> 4
                            if not s:
                                if r < 15:
                                    eobrun = bits.bits(r) + (1 << r) - 1
                                    break
                                z += 16
                                continue
                            z += r
                            if z > 63:
                                break
                            blk[off + ZIGZAG[z]] = bits.extend(s) * (1 << al)
                            z += 1
                    else:  # AC refinement (G.1.2.3)
                        eobrun = _refine_ac(bits, act, blk, off, ss, se, al, eobrun)
        except ValueError:
            continue  # ponytail: a damaged interval keeps what was decoded
    return eobrun


def _refine_ac(bits, act, blk, off, ss, se, al, eobrun):
    p1, m1 = 1 << al, -1 << al
    z = ss
    if not eobrun:
        while z <= se:
            rs = bits.huff(act)
            s, r = rs & 15, rs >> 4
            val = 0
            if s:
                val = p1 if bits.bits(1) else m1
            elif r != 15:
                eobrun = (1 << r) + bits.bits(r)
                break
            while z <= se:
                pos = off + ZIGZAG[z]
                if blk[pos]:
                    if bits.bits(1) and blk[pos] & p1 == 0:
                        blk[pos] += p1 if blk[pos] >= 0 else m1
                elif r == 0:
                    if val:
                        blk[pos] = val
                    z += 1
                    break
                else:
                    r -= 1
                z += 1
    if eobrun:
        while z <= se:
            pos = off + ZIGZAG[z]
            if blk[pos] and bits.bits(1) and blk[pos] & p1 == 0:
                blk[pos] += p1 if blk[pos] >= 0 else m1
            z += 1
        eobrun -= 1
    return eobrun


_COS = [[(math.sqrt(0.5) if k == 0 else 1.0) * math.cos((2 * n + 1) * k * math.pi / 16) / 2 for n in range(8)]
        for k in range(8)]


def _idct_plane(blk, q, bpl, bpc):
    """Dequantise and inverse-DCT every block -> a (bpl*8) x (bpc*8) plane of bytes."""
    width = bpl * 8
    plane = bytearray(width * bpc * 8)
    cos = _COS
    for b in range(bpl * bpc):
        off = b * 64
        coef = [blk[off + i] * q[i] for i in range(64)]
        x0, y0 = (b % bpl) * 8, (b // bpl) * 8
        if not any(coef[1:]):
            v = min(255, max(0, int(math.floor(coef[0] / 8 + 128.5))))
            row = bytes((v,)) * 8
            for y in range(8):
                p = (y0 + y) * width + x0
                plane[p:p + 8] = row
            continue
        rows = []
        for v in range(8):  # horizontal pass on each row of vertical frequency v
            r = coef[v * 8:v * 8 + 8]
            if not any(r):
                rows.append(None)
                continue
            acc = [0.0] * 8
            for u in range(8):
                if r[u]:
                    cu, c = cos[u], r[u]
                    acc = [a + c * k for a, k in zip(acc, cu)]
            rows.append(acc)
        for y in range(8):
            acc = [0.0] * 8
            for v in range(8):
                if rows[v] is not None:
                    c = cos[v][y]
                    acc = [a + c * k for a, k in zip(acc, rows[v])]
            p = (y0 + y) * width + x0
            plane[p:p + 8] = bytes(min(255, max(0, int(math.floor(a + 128.5)))) for a in acc)
    return plane


def _fancy(plane, pw, cw, ch, width, height, v2):
    """libjpeg's h2v1 / h2v2 "fancy" upsampling (jdsample.c)."""
    rows = [list(plane[y * pw:y * pw + cw]) for y in range(ch)]
    out = []
    for y in range(height):
        if v2:
            sy = min(y >> 1, ch - 1)
            far = rows[max(0, min(ch - 1, sy + (1 if y & 1 else -1)))]
            cs = [3 * a + b for a, b in zip(rows[sy], far)]
            even = [(cs[0] * 4 + 8) >> 4] + [(3 * c + q + 8) >> 4 for c, q in zip(cs[1:], cs)]
            odd = [(3 * c + q + 7) >> 4 for c, q in zip(cs, cs[1:])] + [(cs[-1] * 4 + 7) >> 4]
        else:
            r = rows[min(y, ch - 1)]
            even = [r[0]] + [(3 * c + q + 1) >> 2 for c, q in zip(r[1:], r)]
            odd = [(3 * c + q + 2) >> 2 for c, q in zip(r, r[1:])] + [r[-1]]
        row = bytearray(2 * cw)
        row[0::2], row[1::2] = even, odd
        out.append(bytes(row[:width]))
    return b"".join(out)


def _jpeg_frame(width, height, comps, scans, transform):
    """Decode all scans of a frame -> interleaved samples at full size, colour-converted."""
    hmax, vmax = max(c[0] for c in comps), max(c[1] for c in comps)
    mcus_x, mcus_y = -(-width // (8 * hmax)), -(-height // (8 * vmax))
    geom, coefs = [], []
    for h, v, _ in comps:
        bpl, bpc = -(-(-(-width * h // hmax)) // 8), -(-(-(-height * v // vmax)) // 8)
        geom.append((bpl, bpc, mcus_x * h, mcus_y * v))
        coefs.append([0] * (64 * mcus_x * h * mcus_y * v))
    for scan in scans:
        _decode_scan(scan, comps, coefs, geom, mcus_x, mcus_y)
    planes = [(_idct_plane(coefs[i], comps[i][2], geom[i][2], geom[i][3]), geom[i][2] * 8, h, v)
              for i, (h, v, _) in enumerate(comps)]
    # chroma upsampling to the full size: libjpeg's triangle filter for 2x1 and 2x2, else replication
    full = []
    for plane, pw, h, v in planes:
        if h == hmax and v == vmax:
            full.append(b"".join(plane[y * pw:y * pw + width] for y in range(height)))
            continue
        if hmax == 2 * h and vmax in (v, 2 * v):
            cw, ch = -(-width * h // hmax), -(-height * v // vmax)
            full.append(_fancy(plane, pw, cw, ch, width, height, vmax == 2 * v))
            continue
        cols = [x * h // hmax for x in range(width)]
        rows = {}
        out = []
        for y in range(height):
            sy = y * v // vmax
            if sy not in rows:
                src = plane[sy * pw:(sy + 1) * pw]
                rows[sy] = bytes(src[c] for c in cols)
            out.append(rows[sy])
        full.append(b"".join(out))
    n = len(full)
    if transform and n in (3, 4):
        y_, cb, cr = full[0], full[1], full[2]
        r = bytes(min(255, max(0, int(a + 1.402 * (c - 128) + 0.5))) for a, c in zip(y_, cr))
        g = bytes(min(255, max(0, int(a - 0.344136 * (b - 128) - 0.714136 * (c - 128) + 0.5)))
                  for a, b, c in zip(y_, cb, cr))
        b_ = bytes(min(255, max(0, int(a + 1.772 * (b - 128) + 0.5))) for a, b in zip(y_, cb))
        if n == 4:  # YCCK: the colour channels are inverted CMY
            inv = bytes(range(255, -1, -1))
            r, g, b_ = r.translate(inv), g.translate(inv), b_.translate(inv)
        full[:3] = [r, g, b_]
    if n == 1:
        return bytes(full[0])
    out = bytearray(width * height * n)
    for i, p in enumerate(full):
        out[i::n] = p
    return bytes(out)


# ---------------------------------------------------------------- baseline encoder (T.81 Annex K tables)

_Q_LUMA = (16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
           14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
           49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99)
_Q_CHROMA = (17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99, 24, 26, 56, 99, 99, 99, 99, 99,
             47, 66, 99, 99, 99, 99, 99, 99) + (99,) * 32
_AC_VALUES = bytes.fromhex(
    "01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a34"
    "35363738393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a9293949596"
    "9798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1"
    "f2f3f4f5f6f7f8f9fa")
_AC_VALUES_CHROMA = bytes.fromhex(
    "0001020311040521" "3106124151076171" "1322328108144291" "a1b1c109233352f0" "156272d10a162434"
    "e125f11718191a26" "2728292a35363738" "393a434445464748" "494a535455565758" "595a636465666768"
    "696a737475767778" "797a828384858687" "88898a9293949596" "9798999aa2a3a4a5" "a6a7a8a9aab2b3b4"
    "b5b6b7b8b9bac2c3" "c4c5c6c7c8c9cad2" "d3d4d5d6d7d8d9da" "e2e3e4e5e6e7e8e9" "eaf2f3f4f5f6f7f8"
    "f9fa")
# (DC counts, DC values, AC counts, AC values) for luma and chroma
_HUFFMAN = (((0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0), bytes(range(12)),
             (0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D), _AC_VALUES),
            ((0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0), bytes(range(12)),
             (0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77), _AC_VALUES_CHROMA))


def _codes(counts, values):
    """Canonical Huffman codes (C.2): -> (codes, lengths) indexed by value."""
    codes, lengths = [0] * 256, [0] * 256
    code = k = 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            codes[values[k]], lengths[values[k]] = code, length
            code += 1
            k += 1
        code <<= 1
    return tuple(codes), tuple(lengths)


def _scaled(table, quality):
    """IJG quality scaling of a quantisation table."""
    scale = 5000 // quality if quality < 50 else 200 - 2 * quality
    return tuple(min(255, max(1, (v * scale + 50) // 100)) for v in table)


def jpeg_encode(width, height, ncomp, samples, quality=90):
    """Interleaved 8-bit gray (ncomp 1) or RGB (ncomp 3) samples -> a baseline JFIF JPEG.

    Colour is stored as YCbCr with 2x2 subsampled chroma, as most JPEG writers do.
    """
    if ncomp not in (1, 3) or len(samples) < width * height * ncomp or not width or not height:
        raise ValueError("bad image for the JPEG encoder")
    quality = min(100, max(1, quality))
    tables = (_scaled(_Q_LUMA, quality), _scaled(_Q_CHROMA, quality))[:1 if ncomp == 1 else 2]
    huffs = tuple((_codes(dc_n, dc_v), _codes(ac_n, ac_v)) for dc_n, dc_v, ac_n, ac_v in _HUFFMAN[:len(tables)])
    data = jpeg_encode_scan(width, height, ncomp, bytes(samples), tables, huffs)

    def segment(marker, body):
        return struct.pack(">BBH", 0xFF, marker, len(body) + 2) + body

    out = b"\xff\xd8" + segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0")
    out += segment(0xDB, b"".join(bytes([i]) + bytes(t[z] for z in ZIGZAG) for i, t in enumerate(tables)))
    comps = [(1, 0x22 if ncomp == 3 else 0x11, 0), (2, 0x11, 1), (3, 0x11, 1)][:ncomp]
    out += segment(0xC0, struct.pack(">BHHB", 8, height, width, ncomp) + b"".join(bytes(c) for c in comps))
    dht = b""
    for i, (dc_n, dc_v, ac_n, ac_v) in enumerate(_HUFFMAN[:len(tables)]):
        dht += bytes([i]) + bytes(dc_n) + dc_v + bytes([0x10 | i]) + bytes(ac_n) + ac_v
    out += segment(0xC4, dht)
    sos = bytes([ncomp]) + b"".join(bytes([c[0], c[2] * 0x11]) for c in comps) + b"\0\x3f\0"
    return out + segment(0xDA, sos) + data + b"\xff\xd9"


def _jpeg_encode_scan(width, height, ncomp, samples, tables, huffs):
    """Colour conversion, chroma subsampling, forward DCT, quantisation and Huffman coding of one
    interleaved baseline scan -> entropy-coded bytes (byte-stuffed, padded with 1 bits)."""
    clamp = lambda v: 0 if v < 0 else 255 if v > 255 else v
    if ncomp == 1:
        planes = [(bytes(samples[:width * height]), width, height)]
        layout = [(0, 0, 0)]  # (plane, x block, y block) per block of the MCU
        mcu_w = mcu_h = 8
    else:
        r, g, b = samples[0::3], samples[1::3], samples[2::3]
        y = bytes(clamp(int(math.floor(0.299 * R + 0.587 * G + 0.114 * B + 0.5))) for R, G, B in zip(r, g, b))
        cb = bytes(clamp(int(math.floor(-0.168736 * R - 0.331264 * G + 0.5 * B + 128.5))) for R, G, B in zip(r, g, b))
        cr = bytes(clamp(int(math.floor(0.5 * R - 0.418688 * G - 0.081312 * B + 128.5))) for R, G, B in zip(r, g, b))
        cw, ch = (width + 1) // 2, (height + 1) // 2
        sub = []
        for plane in (cb, cr):
            out = bytearray(cw * ch)
            for j in range(ch):
                r0 = plane[2 * j * width:(2 * j + 1) * width]
                r1 = plane[min(2 * j + 1, height - 1) * width:][:width]
                for i in range(cw):
                    a, b2 = 2 * i, min(2 * i + 1, width - 1)
                    out[j * cw + i] = (r0[a] + r0[b2] + r1[a] + r1[b2] + 2) >> 2
            sub.append(bytes(out))
        planes = [(y, width, height), (sub[0], cw, ch), (sub[1], cw, ch)]
        layout = [(0, 0, 0), (0, 1, 0), (0, 0, 1), (0, 1, 1), (1, 0, 0), (2, 0, 0)]
        mcu_w = mcu_h = 16
    cos = _COS
    out = bytearray()
    acc = nbits = 0
    preds = [0, 0, 0]

    def put(code, n):
        nonlocal acc, nbits
        acc = acc << n | code
        nbits += n
        while nbits >= 8:
            nbits -= 8
            byte = acc >> nbits & 255
            out.append(byte)
            if byte == 255:
                out.append(0)
        acc &= (1 << nbits) - 1

    for my in range(0, height, mcu_h):
        for mx in range(0, width, mcu_w):
            for p, bx, by in layout:
                plane, pw, ph = planes[p]
                scale = 1 if p == 0 else 2  # chroma planes are half size
                x0, y0 = (mx // scale) + 8 * bx, (my // scale) + 8 * by
                # forward DCT of the 8x8 block, edges repeated past the plane
                cols = [min(x0 + i, pw - 1) for i in range(8)]
                rows = []
                for j in range(8):
                    src = plane[min(y0 + j, ph - 1) * pw:][:pw]
                    f = [src[c] - 128 for c in cols]
                    row = []
                    for u in range(8):
                        acc_u = 0.0  # a plain running sum: sum() rounds differently from C (Python 3.12+)
                        for x in range(8):
                            acc_u = acc_u + f[x] * cos[u][x]
                        row.append(acc_u)
                    rows.append(row)
                q = tables[0 if p == 0 else 1]
                zz = []
                for k in range(64):
                    z = ZIGZAG[k]
                    v, u = z >> 3, z & 7
                    coef = 0.0
                    for j in range(8):
                        coef = coef + cos[v][j] * rows[j][u]
                    t = coef / q[z]
                    m = int(math.floor(abs(t) + 0.5))
                    zz.append(min(m, 1023) if t >= 0 else -min(m, 1023))
                (dc_codes, dc_lens), (ac_codes, ac_lens) = huffs[0 if p == 0 else 1]
                ci = p
                diff = zz[0] - preds[ci]
                preds[ci] = zz[0]
                n = abs(diff).bit_length()
                put(dc_codes[n], dc_lens[n])
                if n:
                    put(diff if diff >= 0 else diff + (1 << n) - 1, n)
                run = 0
                for k in range(1, 64):
                    v = zz[k]
                    if not v:
                        run += 1
                        continue
                    while run > 15:
                        put(ac_codes[0xF0], ac_lens[0xF0])
                        run -= 16
                    n = abs(v).bit_length()
                    put(ac_codes[run << 4 | n], ac_lens[run << 4 | n])
                    put(v if v >= 0 else v + (1 << n) - 1, n)
                    run = 0
                if run:
                    put(ac_codes[0], ac_lens[0])
    if nbits:
        put((1 << (8 - nbits)) - 1, 8 - nbits)
    return bytes(out)


jpeg_frame = _c.jpeg_frame if _c else _jpeg_frame
jpeg_encode_scan = _c.jpeg_encode_scan if _c else _jpeg_encode_scan
