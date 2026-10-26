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


jpeg_frame = _c.jpeg_frame if _c else _jpeg_frame
