"""JPXDecode (JPEG 2000 Part 1, ITU-T T.800): a JP2 file or a raw codestream -> 8-bit planes.

Covers the codestream syntax of Part 1: any number of tiles and tile-parts, all five progression
orders, precincts, quality layers, code-block styles (bypass, reset, termination, vertically
causal, segmentation symbols), the 5/3 and 9/7 wavelets, RCT/ICT, scalar quantisation, ROI
max-shift, PPM/PPT packed headers, component subsampling and any bit depth.

ponytail: progression order changes (POC) raise `Unsupported`; Part 2 extensions are not read.

The hot loops (`t1_block`, `idwt_level`, `inverse_mct`, `to_samples`) run in the compiled
`_speedups` module when present.
"""
import math
import struct
from functools import lru_cache

from .mq import MQDecoder
from .speedups import _c


class Unsupported(ValueError):
    pass


class JPXImage:
    """Decoded image: `planes` are w*h bytes per channel (codestream components, or the JP2
    palette's channels once `apply_palette()` ran), with their bit depths in `depths` (deeper
    components come scaled to 8 bits). `colorspace` is the JP2 enumerated colour
    space (16 sRGB, 17 grey, 18 sYCC, 12 CMYK) or None; `alpha` the index of an opacity channel;
    `lossy` whether any component uses the irreversible 9/7 wavelet (a photo, not exact pixels)."""
    __slots__ = ("width", "height", "planes", "depths", "colorspace", "palette", "cmap", "alpha", "premultiplied",
                 "lossy")

    def plane8(self, i):
        """Channel i scaled to 0..255 (planes of fewer bits hold their raw values)."""
        d = self.depths[i]
        if d >= 8:
            return self.planes[i]
        top = (1 << d) - 1
        return self.planes[i].translate(bytes(min(255, round(v * 255 / top)) for v in range(256)))

    def apply_palette(self):
        """Map a JP2 palette (pclr + cmap boxes) to its channels."""
        if not self.palette:
            return
        entries, pdepths = self.palette
        planes, depths = [], []
        for comp, mtyp, col in self.cmap or [(0, 1, i) for i in range(len(pdepths))]:
            src = self.planes[comp]
            if mtyp == 1:
                top = (1 << pdepths[col]) - 1
                lut = bytes(round(min(e[col], top) * 255 / top) for e in entries[:256]).ljust(256, b"\0")
                planes.append(src.translate(lut))
                depths.append(8)
            else:
                planes.append(src)
                depths.append(self.depths[comp])
        self.planes, self.depths, self.palette = planes, depths, None


# ---------------------------------------------------------------- JP2 boxes (T.800 Annex I)

def _boxes(data, pos=0, end=None):
    end = len(data) if end is None else end
    while pos + 8 <= end:
        length, kind = struct.unpack_from(">I4s", data, pos)
        head = 8
        if length == 1:
            length, head = struct.unpack_from(">Q", data, pos + 8)[0], 16
        elif length == 0:
            length = end - pos
        if length < head:
            return
        yield kind, pos + head, min(pos + length, end)
        pos += length


def jpx_decode(data, size=None):
    """JPX stream -> JPXImage; with `size` (w, h), a codestream of another size is rejected
    before any decoding work."""
    data = bytes(data)
    img = JPXImage()
    img.colorspace = img.palette = img.cmap = img.alpha = None
    img.premultiplied = False
    codestream = data if data[:2] == b"\xff\x4f" else None
    for kind, a, b in ([] if codestream else _boxes(data)):
        if kind == b"jp2c":
            codestream = data[a:b]
        elif kind == b"jp2h":
            for k, s, e in _boxes(data, a, b):
                if k == b"colr" and img.colorspace is None and data[s] == 1:
                    img.colorspace = struct.unpack_from(">I", data, s + 3)[0]
                elif k == b"pclr":
                    n, npc = struct.unpack_from(">HB", data, s)
                    depths = [(d & 0x7F) + 1 for d in data[s + 3:s + 3 + npc]]
                    sizes = [(d + 7) // 8 for d in depths]
                    p, entries = s + 3 + npc, []
                    for _ in range(n):
                        row = []
                        for z in sizes:
                            row.append(int.from_bytes(data[p:p + z], "big"))
                            p += z
                        entries.append(row)
                    img.palette = (entries, depths)
                elif k == b"cmap":
                    img.cmap = [struct.unpack_from(">HBB", data, p) for p in range(s, e - 3, 4)]
                elif k == b"cdef":
                    n = struct.unpack_from(">H", data, s)[0]
                    for i in range(n):
                        cn, typ, _ = struct.unpack_from(">HHH", data, s + 2 + 6 * i)
                        if typ in (1, 2):
                            img.alpha, img.premultiplied = cn, typ == 2
    if not codestream:
        raise ValueError("no JPEG 2000 codestream")
    img.width, img.height, img.planes, img.depths, img.lossy = _decode_codestream(codestream, size)
    return img


# ---------------------------------------------------------------- codestream markers (Annex A)

def _cod_params(seg, pos, precincts):
    levels, cbw, cbh, style, transform = seg[pos:pos + 5]
    pp = [(b & 15, b >> 4) for b in seg[pos + 5:pos + 6 + levels]] if precincts else [(15, 15)] * (levels + 1)
    if levels > 32 or len(pp) < levels + 1 or cbw + cbh > 8 or cbw > 8 or cbh > 8:
        raise ValueError("bad JPEG 2000 coding style")
    return {"levels": levels, "cbw": cbw + 2, "cbh": cbh + 2, "style": style, "rev": transform == 1, "pp": pp}


def _qcd_params(seg, pos):
    sq = seg[pos]
    style, guard = sq & 31, sq >> 5
    if style == 0:
        steps = [(b >> 3, 0) for b in seg[pos + 1:]]
    else:
        steps = [(v >> 11, v & 0x7FF) for v in struct.unpack_from(">%dH" % ((len(seg) - pos - 1) // 2), seg, pos + 1)]
    return {"guard": guard, "derived": style == 1, "steps": steps}


class _Tile:
    __slots__ = ("index", "cod", "coc", "qcd", "qcc", "rgn", "data", "ppt", "parts")

    def __init__(self, index):
        self.index, self.cod, self.coc, self.qcd, self.qcc, self.rgn = index, None, {}, None, {}, {}
        self.data, self.ppt, self.parts = [], [], 0


def _decode_codestream(cs, size=None):
    if cs[:4] != b"\xff\x4f\xff\x51":
        raise ValueError("not a JPEG 2000 codestream")
    lsiz = struct.unpack_from(">H", cs, 4)[0]
    _, xs, ys, xo, yo, xt, yt, xto, yto, nc = struct.unpack_from(">HIIIIIIIIH", cs, 6)
    comps = [(cs[42 + 3 * i], cs[43 + 3 * i], cs[44 + 3 * i]) for i in range(nc)]
    siz = (xs, ys, xo, yo, xt, yt, xto, yto)
    if not (xs > xo and ys > yo and xt and yt and nc) or (xs - xo) * (ys - yo) > 1 << 28:
        raise ValueError("bad JPEG 2000 image size")
    if size and (xs - xo, ys - yo) != tuple(size):
        raise ValueError("JPEG 2000 size differs from the image dictionary")
    cbytes = 1 if nc < 257 else 2
    main = _Tile(-1)
    tiles, ppm = {}, []
    pos = 4 + lsiz
    cur = main
    while pos + 4 <= len(cs):
        marker = struct.unpack_from(">H", cs, pos)[0]
        if marker == 0xFFD9:
            break
        length = struct.unpack_from(">H", cs, pos + 2)[0]
        seg = cs[pos + 4:pos + 2 + length]
        if marker == 0xFF90:  # SOT: a tile-part header follows, then its data up to Psot
            isot, psot = struct.unpack_from(">HI", seg)
            cur = tiles.setdefault(isot, _Tile(isot))
            cur.parts += 1
            start = pos
            pos += 2 + length
            while pos + 2 <= len(cs):
                m = struct.unpack_from(">H", cs, pos)[0]
                if m == 0xFF93:
                    pos += 2
                    break
                ln = struct.unpack_from(">H", cs, pos + 2)[0]
                _marker(cur, m, cs[pos + 4:pos + 2 + ln], cbytes)
                pos += 2 + ln
            end = start + psot if psot else len(cs) - 2
            cur.data.append(cs[pos:end])
            if ppm:
                cur.ppt.append(ppm.pop(0))
            pos = max(end, pos)
            continue
        if marker == 0xFF60:  # PPM: packed headers of every tile-part, in order
            p = 1
            while p + 4 <= len(seg):
                n = struct.unpack_from(">I", seg, p)[0]
                ppm.append(seg[p + 4:p + 4 + n])
                p += 4 + n
        else:
            _marker(main, marker, seg, cbytes)
        pos += 2 + length
    if main.cod is None or main.qcd is None:
        raise ValueError("JPEG 2000 codestream without COD/QCD")
    nxt = -(-(xs - xto) // xt)
    nyt = -(-(ys - yto) // yt)
    cw = [-(-xs // c[1]) - -(-xo // c[1]) for c in comps]
    ch = [-(-ys // c[2]) - -(-yo // c[2]) for c in comps]
    planes = [bytearray(cw[i] * ch[i]) for i in range(nc)]
    for t in tiles.values():
        if t.index >= nxt * nyt:
            continue
        p, q = t.index % nxt, t.index // nxt
        tx0, ty0 = max(xto + p * xt, xo), max(yto + q * yt, yo)
        tx1, ty1 = min(xto + (p + 1) * xt, xs), min(yto + (q + 1) * yt, ys)
        samples = _decode_tile(t, main, comps, (tx0, ty0, tx1, ty1), siz)
        for i, (rows, x0, y0) in enumerate(samples):
            ox, oy = x0 - -(-xo // comps[i][1]), y0 - -(-yo // comps[i][2])
            w = cw[i]
            for j, row in enumerate(rows):
                if 0 <= oy + j < ch[i]:
                    a = (oy + j) * w + ox
                    planes[i][a:a + len(row)] = row
    # subsampled components are scaled up to the full image size
    w, h = xs - xo, ys - yo
    out = []
    for i, (_, dx, dy) in enumerate(comps):
        plane = bytes(planes[i])
        if (cw[i], ch[i]) != (w, h):
            plane = _upsample(plane, cw[i], ch[i], w, h, dx, dy, xo, yo)
        out.append(plane)
    lossy = any(not c["rev"] for t in [main, *tiles.values()] for c in ([t.cod] if t.cod else []) + list(t.coc.values()))
    return w, h, out, [min((c[0] & 0x7F) + 1, 8) for c in comps], lossy


def _upsample(plane, cw, ch, w, h, dx, dy, xo, yo):
    cx0, cy0 = -(-xo // dx), -(-yo // dy)
    cols = [min(cw - 1, max(0, (xo + x) // dx - cx0)) for x in range(w)]
    out = bytearray()
    for y in range(h):
        sy = min(ch - 1, max(0, (yo + y) // dy - cy0))
        row = plane[sy * cw:(sy + 1) * cw]
        out += bytes(row[c] for c in cols)
    return out


def _marker(t, m, seg, cbytes):
    if m == 0xFF52:  # COD
        scod = seg[0]
        t.cod = {"sop": scod >> 1 & 1, "eph": scod >> 2 & 1, "prog": seg[1], "layers": struct.unpack_from(">H", seg, 2)[0],
                 "mct": seg[4], **_cod_params(seg, 5, scod & 1)}
    elif m == 0xFF53:  # COC
        c = int.from_bytes(seg[:cbytes], "big")
        t.coc[c] = _cod_params(seg, cbytes + 1, seg[cbytes] & 1)
    elif m == 0xFF5C:
        t.qcd = _qcd_params(seg, 0)
    elif m == 0xFF5D:
        t.qcc[int.from_bytes(seg[:cbytes], "big")] = _qcd_params(seg, cbytes)
    elif m == 0xFF5E:  # RGN
        t.rgn[int.from_bytes(seg[:cbytes], "big")] = seg[cbytes + 1]
    elif m == 0xFF5F:
        raise Unsupported("JPEG 2000 progression order change (POC)")
    elif m == 0xFF61:  # PPT
        t.ppt.append(seg[1:])


# ---------------------------------------------------------------- tier 2: packets (Annex B)

class _TagTree:
    __slots__ = ("w", "offsets", "widths", "value", "low")

    def __init__(self, w, h):
        self.w, self.offsets, self.widths = w, [], []
        n = 0
        while True:
            self.offsets.append(n)
            self.widths.append(w)
            n += w * h
            if w <= 1 and h <= 1:
                break
            w, h = (w + 1) // 2, (h + 1) // 2
        self.value, self.low = [1 << 30] * n, [0] * n

    def decode(self, bits, leaf, threshold):
        x, y = leaf % self.w, leaf // self.w
        value, lows = self.value, self.low
        low = 0
        node = 0
        for lvl in range(len(self.offsets) - 1, -1, -1):
            node = self.offsets[lvl] + (y >> lvl) * self.widths[lvl] + (x >> lvl)
            if low > lows[node]:
                lows[node] = low
            else:
                low = lows[node]
            while low < threshold and low < value[node]:
                if bits.bit():
                    value[node] = low
                else:
                    low += 1
            lows[node] = low
        return value[node] < threshold


class _Bits:
    """Packet-header bits: MSB first, a byte after 0xFF carries only 7 bits (B.10.1)."""
    __slots__ = ("data", "pos", "buf", "ct")

    def __init__(self, data, pos=0):
        self.data, self.pos, self.buf, self.ct = data, pos, 0, 0

    def bit(self):
        if self.ct == 0:
            self.ct = 7 if self.buf == 0xFF else 8
            self.buf = self.data[self.pos]
            self.pos += 1
        self.ct -= 1
        return self.buf >> self.ct & 1

    def bits(self, n):
        v = 0
        for _ in range(n):
            v = v << 1 | self.bit()
        return v

    def align(self):
        if self.buf == 0xFF:  # the byte after 0xFF holds a stuffed 0 bit: skip it
            self.pos += 1
        self.buf = self.ct = 0


class _Block:
    __slots__ = ("x0", "y0", "x1", "y1", "included", "lblock", "zbp", "segs", "passes")

    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.included, self.lblock, self.zbp, self.segs, self.passes = False, 3, 0, [], 0


def _seg_max(style, start):
    """Most coding passes a codeword segment starting at pass `start` can hold."""
    if style & 4:
        return 1
    if style & 1:
        if start < 10:
            return 10 - start
        return 2 if (start - 10) % 3 == 0 else 1
    return 1 << 30


def _read_packet(hbits, body, bpos, prec, layer, style, sop, eph, same_stream):
    """Read one packet; returns the body position after it. With headers in the body stream
    `hbits` reads from `body` and `same_stream` is true."""
    if sop and body[bpos:bpos + 2] == b"\xff\x91":
        bpos += 6
    if same_stream:
        hbits.pos, hbits.buf, hbits.ct = bpos, 0, 0
    if not hbits.bit():
        hbits.align()
        pending = []
    else:
        pending = []
        for blocks, cw, incl, zbp in prec:
            for idx, blk in enumerate(blocks):
                if not blk.included:
                    if not incl.decode(hbits, idx, layer + 1):
                        continue
                    i = 1
                    while not zbp.decode(hbits, idx, i):
                        i += 1
                    blk.zbp = i - 1
                    blk.included = True
                elif not hbits.bit():
                    continue
                if not hbits.bit():
                    n = 1
                elif not hbits.bit():
                    n = 2
                else:
                    n = hbits.bits(2)
                    if n < 3:
                        n += 3
                    else:
                        n = hbits.bits(5)
                        n = n + 6 if n < 31 else hbits.bits(7) + 37
                while hbits.bit():
                    blk.lblock += 1
                while n:
                    if not blk.segs or blk.segs[-1][1] >= blk.segs[-1][3]:
                        blk.segs.append([blk.passes, 0, bytearray(), _seg_max(style, blk.passes)])
                    seg = blk.segs[-1]
                    take = min(n, seg[3] - seg[1])
                    length = hbits.bits(blk.lblock + take.bit_length() - 1)
                    pending.append((seg, length))
                    seg[1] += take
                    blk.passes += take
                    n -= take
        hbits.align()
    if eph:
        src = body if same_stream else hbits.data
        if src[hbits.pos:hbits.pos + 2] == b"\xff\x92":
            hbits.pos += 2
    if same_stream:
        bpos = hbits.pos
    for seg, length in pending:
        seg[2] += body[bpos:bpos + length]
        bpos += length
    return bpos


# ---------------------------------------------------------------- tile geometry and decoding

def _ceil_div(a, b):
    return -(-a // b)


def _decode_tile(t, main, comps, tile_rect, siz):
    tx0, ty0, tx1, ty1 = tile_rect
    cod = t.cod or main.cod
    nc = len(comps)
    layers, prog, mct, sop, eph = cod["layers"], cod["prog"], cod["mct"], cod["sop"], cod["eph"]
    ccods, cqcds, crois = [], [], []
    for c in range(nc):  # precedence: tile COC, tile COD, main COC, main COD (A.6.1); the same for QCC/QCD
        ccods.append(t.coc[c] if c in t.coc else t.cod if t.cod else main.coc.get(c, main.cod))
        cqcds.append(t.qcc[c] if c in t.qcc else t.qcd if t.qcd else main.qcc.get(c, main.qcd))
        crois.append(t.rgn.get(c, main.rgn.get(c, 0)))
    # resolutions, precincts and code-blocks of every component (B.5-B.7)
    comp_res = []
    for c, (depth, dx, dy) in enumerate(comps):
        cc = ccods[c]
        nl = cc["levels"]
        tcx0, tcy0, tcx1, tcy1 = _ceil_div(tx0, dx), _ceil_div(ty0, dy), _ceil_div(tx1, dx), _ceil_div(ty1, dy)
        res_list = []
        for r in range(nl + 1):
            f = 1 << (nl - r)
            rx0, ry0, rx1, ry1 = _ceil_div(tcx0, f), _ceil_div(tcy0, f), _ceil_div(tcx1, f), _ceil_div(tcy1, f)
            ppx, ppy = cc["pp"][r]
            npw = (_ceil_div(rx1, 1 << ppx) - (rx0 >> ppx)) if rx1 > rx0 else 0
            nph = (_ceil_div(ry1, 1 << ppy) - (ry0 >> ppy)) if ry1 > ry0 else 0
            if r == 0:
                bands = [(0, nl, rx0, ry0, rx1, ry1)]
            else:
                nb = nl - r + 1
                bands = []
                for orient, (xob, yob) in ((1, (1, 0)), (2, (0, 1)), (3, (1, 1))):
                    h = 1 << (nb - 1)
                    bands.append((orient, nb, _ceil_div(tcx0 - h * xob, 1 << nb), _ceil_div(tcy0 - h * yob, 1 << nb),
                                  _ceil_div(tcx1 - h * xob, 1 << nb), _ceil_div(tcy1 - h * yob, 1 << nb)))
            bppx, bppy = (ppx, ppy) if r == 0 else (ppx - 1, ppy - 1)
            xcb, ycb = min(cc["cbw"], bppx), min(cc["cbh"], bppy)
            precincts = []
            band_blocks = [[] for _ in bands]
            for k in range(npw * nph):
                i, j = k % npw, k // npw
                prec = []
                for bi, (orient, nb, bx0, by0, bx1, by1) in enumerate(bands):
                    gx = ((rx0 >> ppx) + i) << bppx if r == 0 else (((rx0 >> ppx) + i) << ppx) >> 1
                    gy = ((ry0 >> ppy) + j) << bppy if r == 0 else (((ry0 >> ppy) + j) << ppy) >> 1
                    px0, py0 = max(bx0, gx), max(by0, gy)
                    px1, py1 = min(bx1, gx + (1 << bppx)), min(by1, gy + (1 << bppy))
                    if px1 <= px0 or py1 <= py0:
                        continue
                    cbx0, cby0 = px0 >> xcb, py0 >> ycb
                    cw, chh = _ceil_div(px1, 1 << xcb) - cbx0, _ceil_div(py1, 1 << ycb) - cby0
                    blocks = []
                    for v in range(chh):
                        for u in range(cw):
                            bx, by = (cbx0 + u) << xcb, (cby0 + v) << ycb
                            blk = _Block(max(bx, px0), max(by, py0), min(bx + (1 << xcb), px1), min(by + (1 << ycb), py1))
                            blocks.append(blk)
                    band_blocks[bi] += blocks
                    prec.append((blocks, cw, _TagTree(cw, chh), _TagTree(cw, chh)))
                # canvas position of the precinct, for the position-driven progressions
                cx = max(tcx0, ((rx0 >> ppx) + i) << ppx << (nl - r)) * dx
                cy = max(tcy0, ((ry0 >> ppy) + j) << ppy << (nl - r)) * dy
                precincts.append((prec, cx, cy))
            res_list.append(((rx0, ry0, rx1, ry1), bands, band_blocks, precincts))
        comp_res.append(((tcx0, tcy0, tcx1, tcy1), res_list))
    # packet order (B.12)
    maxr = max(cc["levels"] for cc in ccods) + 1
    order = []
    for c in range(nc):
        for r, (_, _, _, precincts) in enumerate(comp_res[c][1]):
            for k, (_, cx, cy) in enumerate(precincts):
                order.append((c, r, k, cx, cy))
    if prog == 0:  # LRCP
        seq = [(l, c, r, k) for l in range(layers) for r in range(maxr) for c, rr, k, _, _ in order if rr == r]
    elif prog == 1:  # RLCP
        seq = [(l, c, r, k) for r in range(maxr) for l in range(layers) for c, rr, k, _, _ in order if rr == r]
    else:
        key = {2: lambda o: (o[1], o[4], o[3], o[0]),  # RPCL
               3: lambda o: (o[4], o[3], o[0], o[1]),  # PCRL
               4: lambda o: (o[0], o[4], o[3], o[1])}.get(prog)  # CPRL
        if key is None:
            raise ValueError("bad JPEG 2000 progression order")
        seq = [(l, c, r, k) for c, r, k, _, _ in sorted(order, key=key) for l in range(layers)]
    body = b"".join(t.data)
    packed = b"".join(t.ppt)
    hbits = _Bits(packed if packed else body)
    bpos = 0
    try:
        for l, c, r, k in seq:
            bpos = _read_packet(hbits, body, bpos, comp_res[c][1][r][3][k][0], l, ccods[c]["style"], sop, eph,
                                not packed)
    except IndexError:
        pass  # ponytail: truncated tile data, decode what arrived
    # tier 1, dequantisation and the inverse wavelet transform per component
    out = []
    for c, (depth_byte, dx, dy) in enumerate(comps):
        depth, signed = (depth_byte & 0x7F) + 1, depth_byte >> 7
        (tcx0, tcy0, tcx1, tcy1), res_list = comp_res[c]
        cc, q, roi = ccods[c], cqcds[c], crois[c]
        rev = cc["rev"]
        nl = cc["levels"]
        level = None
        for r, ((rx0, ry0, rx1, ry1), bands, band_blocks, _) in enumerate(res_list):
            arrays = []
            for (orient, nb, bx0, by0, bx1, by1), blocks in zip(bands, band_blocks):
                bw, bh = bx1 - bx0, by1 - by0
                arr = [0 if rev else 0.0] * (bw * bh)
                qi = 0 if r == 0 else 1 + 3 * (nl - nb) + orient - 1
                if q["derived"]:
                    eps, mu = q["steps"][0][0] - nl + nb, q["steps"][0][1]
                else:
                    eps, mu = q["steps"][min(qi, len(q["steps"]) - 1)]
                mb = q["guard"] + eps - 1
                gain = (0, 1, 1, 2)[orient]
                scale = 2.0 ** (depth + gain - eps) * (1 + mu / 2048) / 2  # per half unit, irreversible only
                for blk in blocks:
                    if not blk.segs:
                        continue
                    w, h = blk.x1 - blk.x0, blk.y1 - blk.y0
                    data = b"".join(bytes(s[2]) for s in blk.segs)
                    segs = [(len(s[2]), s[1]) for s in blk.segs]
                    vals = t1_block(data, segs, w, h, orient, mb + roi - blk.zbp, cc["style"], roi, rev, scale)
                    base = (blk.y0 - by0) * bw + blk.x0 - bx0
                    for y in range(h):
                        arr[base + y * bw:base + y * bw + w] = vals[y * w:(y + 1) * w]
                arrays.append((arr, bw, bh))
            if r == 0:
                level = arrays[0][0]
            else:
                level = idwt_level(level, arrays[0][0], arrays[1][0], arrays[2][0], rx0, ry0, rx1, ry1, rev)
        out.append((level, tcx1 - tcx0, tcy1 - tcy0, depth, signed, rev))
    # inverse multiple-component transform, DC level shift, 8-bit output (G.2, G.3)
    if mct and nc >= 3 and len({(o[1], o[2]) for o in out[:3]}) == 1:
        planes3 = inverse_mct(out[0][0], out[1][0], out[2][0], out[0][5])
        out[:3] = [(v,) + o[1:] for v, o in zip(planes3, out)]
    result = []
    for c, (vals, w, h, depth, signed, rev) in enumerate(out):
        plane = to_samples(vals, depth, signed, rev)
        (tcx0, tcy0, _, _) = comp_res[c][0]
        result.append(([plane[y * w:(y + 1) * w] for y in range(h)], tcx0, tcy0))
    return result


# ---------------------------------------------------------------- tier 1: code-blocks (Annex D)

def _zc_table(orient):
    t = bytearray(256)
    for n in range(256):
        h, v, d = (n & 1) + (n >> 1 & 1), (n >> 2 & 1) + (n >> 3 & 1), bin(n >> 4).count("1")
        if orient == 1:
            h, v = v, h
        if orient == 3:
            hv = h + v
            if d >= 3:
                t[n] = 8
            elif d == 2:
                t[n] = 7 if hv else 6
            elif d == 1:
                t[n] = 5 if hv >= 2 else 4 if hv else 3
            else:
                t[n] = 2 if hv >= 2 else hv
        elif h == 2:
            t[n] = 8
        elif h == 1:
            t[n] = 7 if v else 6 if d else 5
        else:
            t[n] = 4 if v == 2 else 3 if v else 2 if d >= 2 else d
    return bytes(t)


ZC = tuple(_zc_table(o) for o in range(4))


def _sc_table():
    """(neighbour significance bits 0-3 | their sign bits << 4) -> sign context << 1 | XOR bit."""
    t = bytearray(256)
    table = {(1, 1): (13, 0), (1, 0): (12, 0), (1, -1): (11, 0), (0, 1): (10, 0), (0, 0): (9, 0),
             (0, -1): (10, 1), (-1, 1): (11, 1), (-1, 0): (12, 1), (-1, -1): (13, 1)}
    for n in range(256):
        def c(a, b):
            s = sum((-1 if n >> (4 + k) & 1 else 1) for k in (a, b) if n >> k & 1)
            return max(-1, min(1, s))
        ctx, x = table[c(0, 1), c(2, 3)]
        t[n] = ctx << 1 | x
    return bytes(t)


SC = _sc_table()


@lru_cache(maxsize=64)
def _columns(w, h):
    """Stripe-column scan order of a w x h block in padded (w + 2 wide) indices."""
    stride = w + 2
    return tuple(tuple((y + 1) * stride + x + 1 for y in range(y0, min(y0 + 4, h))) for y0 in range(0, h, 4)
                 for x in range(w))


class _Raw:
    """Raw (bypass) segment bits (D.6), with the same decode() signature as the MQ decoder."""
    __slots__ = ("data", "pos", "c", "ct")

    def __init__(self, data, start, end):
        self.data, self.pos, self.c, self.ct = bytes(data[start:end]) + b"\xff\xff", 0, 0, 0

    def decode(self, cx=None, i=0):
        if self.ct == 0:
            if self.c == 0xFF:
                if self.data[self.pos] > 0x8F:
                    self.c, self.ct = 0xFF, 8
                else:
                    self.c, self.ct = self.data[self.pos], 7
                    self.pos += 1
            else:
                self.c, self.ct = self.data[self.pos], 8
                self.pos += 1
        self.ct -= 1
        return self.c >> self.ct & 1


def _t1_block(data, segs, w, h, orient, numbps, style, roi, rev, scale):
    """EBCOT decoding of one code-block (D.3-D.6), ROI and dequantisation (E.1) -> w*h
    coefficients in raster order: ints for the reversible path, else floats (half units * scale)."""
    if numbps <= 0 or numbps > 30 or not w or not h:
        return [0] * (w * h) if rev else [0.0] * (w * h)
    stride = w + 2
    size = stride * (h + 2)
    sig = bytearray(size)       # significant
    seen = bytearray(size)      # coded in this bitplane's significance pass
    refined = bytearray(size)
    nb = bytearray(size)        # significant neighbours: W E N S NW NE SW SE
    sg = bytearray(size)        # negative neighbours:    W E N S
    mag = [0] * size
    neg = bytearray(size)
    cols = _columns(w, h)
    zc = ZC[orient]
    vc = style & 8
    top = bytearray(size)
    if vc:
        for col in cols:
            top[col[0]] = 1

    def significant(i, s):
        sig[i] = 1
        neg[i] = s
        nb[i - 1] |= 2
        sg[i - 1] |= s << 1
        nb[i + 1] |= 1
        sg[i + 1] |= s
        nb[i + stride] |= 4
        sg[i + stride] |= s << 2
        nb[i + stride - 1] |= 32
        nb[i + stride + 1] |= 16
        if not top[i]:
            nb[i - stride] |= 8
            sg[i - stride] |= s << 3
            nb[i - stride - 1] |= 128
            nb[i - stride + 1] |= 64

    def new_cx():
        cx = bytearray(19)
        cx[0], cx[17], cx[18] = 4 << 1, 3 << 1, 46 << 1
        return cx

    cx = new_cx()
    total = sum(n for _, n in segs)
    k = 0  # coding pass index: 0 is the first cleanup pass
    pos = 0
    for length, npasses in segs:
        dec = None
        for _ in range(npasses):
            if k >= total or k >= 3 * numbps - 2:
                break
            kind = (k + 2) % 3  # 0 significance, 1 refinement, 2 cleanup
            bp = numbps - 1 - (k + 2) // 3
            raw = style & 1 and k >= 10 and kind != 2
            if dec is None:
                dec = _Raw(data, pos, pos + length) if raw else MQDecoder(data, pos, pos + length)
            decode = dec.decode
            one = 3 << bp  # value * 2: significant at bitplane bp means [2^bp, 2^(bp+1)), midpoint 1.5 * 2^bp
            half = 1 << bp  # a refinement bit moves the estimate by a quarter of the old interval
            if kind == 0:
                for col in cols:
                    for i in col:
                        if sig[i] or not nb[i]:
                            continue
                        seen[i] = 1
                        if decode(cx, zc[nb[i]]):
                            if raw:
                                s = decode(cx, 0)
                            else:
                                v = SC[nb[i] & 15 | sg[i] << 4]
                                s = decode(cx, v >> 1) ^ (v & 1)
                            significant(i, s)
                            mag[i] = one
            elif kind == 1:
                for col in cols:
                    for i in col:
                        if sig[i] and not seen[i]:
                            b = decode(cx, 16 if refined[i] else 15 if nb[i] else 14)
                            mag[i] += half if b else -half
                            refined[i] = 1
            else:
                for col in cols:
                    j = 0
                    if len(col) == 4:
                        a, b, c, d = col
                        if not (sig[a] or sig[b] or sig[c] or sig[d] or seen[a] or seen[b] or seen[c] or seen[d]
                                or nb[a] or nb[b] or nb[c] or nb[d]):
                            if not decode(cx, 17):
                                continue
                            j = decode(cx, 18) << 1
                            j |= decode(cx, 18)
                            i = col[j]
                            v = SC[nb[i] & 15 | sg[i] << 4]
                            significant(i, decode(cx, v >> 1) ^ (v & 1))
                            mag[i] = one
                            j += 1
                    for i in col[j:]:
                        if sig[i] or seen[i]:
                            continue
                        if decode(cx, zc[nb[i]]):
                            v = SC[nb[i] & 15 | sg[i] << 4]
                            significant(i, decode(cx, v >> 1) ^ (v & 1))
                            mag[i] = one
                seen = bytearray(size)
                if style & 32:  # segmentation symbol
                    for _ in range(4):
                        decode(cx, 18)
            if style & 2:
                cx = new_cx()
            k += 1
        pos += length  # each codeword segment starts a fresh decoder (termination, bypass switching)
    out = []
    for y in range(h):
        base = (y + 1) * stride + 1
        out += [-mag[i] if neg[i] else mag[i] for i in range(base, base + w)]
    # magnitudes are in half units (value * 2, plus 1 for the midpoint of the last bitplane)
    if roi:  # max-shift: ROI coefficients were scaled up past every background one
        lim = 2 << roi
        out = [v if -lim < v < lim else (v >> roi if v > 0 else -((-v) >> roi)) for v in out]
    if rev:
        return [v >> 1 if v >= 0 else -((-v) >> 1) for v in out]
    return [v * scale for v in out]


def _inverse_mct(y0, y1, y2, rev):
    """Inverse RCT (reversible) or ICT of three component planes (G.2)."""
    if rev:
        g = [a - ((b + c) >> 2) for a, b, c in zip(y0, y1, y2)]
        return [c + v for c, v in zip(y2, g)], g, [b + v for b, v in zip(y1, g)]
    return ([a + 1.402 * c for a, c in zip(y0, y2)],
            [a - 0.344136 * b - 0.714136 * c for a, b, c in zip(y0, y1, y2)],
            [a + 1.772 * b for a, b in zip(y0, y1)])


def _to_samples(vals, depth, signed, rev):
    """DC level shift, rounding and clipping (G.1) -> bytes; deeper than 8 bits scaled to 8."""
    top = (1 << depth) - 1
    shift = 0 if signed else 1 << (depth - 1)
    if rev:
        s = [min(max(v + shift, 0), top) for v in vals]
    else:
        s = [min(max(int(math.floor(v + shift + 0.5)), 0), top) for v in vals]
    if depth > 8:
        s = [(v * 255 + top // 2) // top for v in s]
    return bytes(s)


# ---------------------------------------------------------------- inverse wavelet (Annex F)

_A, _B, _G, _D, _K = -1.586134342059924, -0.052980118572961, 0.882911075530934, 0.443506852043971, 1.230174104914001


def _mirror(n, pad):
    """Indices of a length-n signal extended by `pad` samples on each side (whole-sample symmetric)."""
    if n == 1:
        return [0] * (n + 2 * pad)
    period = 2 * (n - 1)
    out = []
    for k in range(-pad, n + pad):
        m = k % period
        out.append(m if m < n else period - m)
    return out


@lru_cache(maxsize=256)
def _ext(n, pad):
    return _mirror(n, pad)


def _sr53(x, i0):
    n = len(x)
    if n == 1:
        return [x[0] >> 1 if x[0] >= 0 else -((-x[0]) >> 1)] if i0 & 1 else list(x)
    e = [x[i] for i in _ext(n, 2)]
    off = i0 & 1
    # e[j] holds absolute sample i0 - 2 + j; even absolute samples are low-pass
    s = 2 if off == 0 else 1
    e[s:n + 3:2] = [a - ((b + c + 2) >> 2) for a, b, c in zip(e[s:n + 3:2], e[s - 1:n + 2:2], e[s + 1:n + 4:2])]
    t = 3 if off == 0 else 2
    e[t:n + 2:2] = [a + ((b + c) >> 1) for a, b, c in zip(e[t:n + 2:2], e[t - 1:n + 1:2], e[t + 1:n + 3:2])]
    return e[2:n + 2]


def _sr97(x, i0):
    n = len(x)
    if n == 1:
        return [x[0] / 2] if i0 & 1 else [float(x[0])]
    e = [x[i] for i in _ext(n, 4)]
    L = n + 8
    ev = 0 if (i0 - 4) % 2 == 0 else 1  # first even-absolute index in e
    od = 1 - ev
    e[ev::2] = [v * _K for v in e[ev::2]]
    e[od::2] = [v / _K for v in e[od::2]]
    for first, coef in ((ev, _D), (od, _G), (ev, _B), (od, _A)):
        s = first if first >= 1 else first + 2
        e[s:L - 1:2] = [a - coef * (b + c) for a, b, c in zip(e[s:L - 1:2], e[s - 1:L - 2:2], e[s + 1:L:2])]
    return e[4:n + 4]


def _idwt_level(ll, hl, lh, hh, u0, v0, u1, v1, rev):
    """One level of 2D_SR: interleave the four bands of resolution [u0, u1) x [v0, v1), then
    filter the rows and the columns. Bands are flat lists; returns the flat result."""
    w, h = u1 - u0, v1 - v0
    if not w or not h:
        return []
    lw, hw = _ceil_div(u1, 2) - _ceil_div(u0, 2), u1 // 2 - u0 // 2
    eu = u0 & 1  # 1: the first column is high-pass
    sr = _sr53 if rev else _sr97
    rows = []
    li = hi = 0
    for y in range(h):
        row = [0] * w
        if (v0 + y) & 1 == 0:
            row[eu::2], row[1 - eu::2] = ll[li * lw:(li + 1) * lw], hl[li * hw:(li + 1) * hw]
            li += 1
        else:
            row[eu::2], row[1 - eu::2] = lh[hi * lw:(hi + 1) * lw], hh[hi * hw:(hi + 1) * hw]
            hi += 1
        rows.append(sr(row, u0))
    cols = [sr(list(col), v0) for col in zip(*rows)]
    return [v for row in zip(*cols) for v in row]


t1_block = _c.t1_block if _c else _t1_block
idwt_level = _c.idwt_level if _c else _idwt_level
inverse_mct = _c.inverse_mct if _c else _inverse_mct
to_samples = _c.to_samples if _c else _to_samples
