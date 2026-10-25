"""PDF image XObjects -> PNG/JPEG bytes Word can embed."""
import operator
import struct
import zlib

from ..pdf import Stream, decode_filters
from ..pdf.ccitt import ccitt_decode


def _png(w, h, color_type, bit_depth, raw_rows, row_bytes, palette=None, trns=None):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    lines = bytearray()
    for r in range(h):
        lines.append(0)
        lines += raw_rows[r * row_bytes:(r + 1) * row_bytes]
    out = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, bit_depth, color_type, 0, 0, 0))
    if palette:
        out += chunk(b"PLTE", palette)
    if trns:
        out += chunk(b"tRNS", trns)
    return out + chunk(b"IDAT", zlib.compress(bytes(lines), 6)) + chunk(b"IEND", b"")


def _cmyk_to_rgb(buf):
    out = bytearray(len(buf) // 4 * 3)
    j = 0
    for i in range(0, len(buf) - 3, 4):
        c, m, y, k = buf[i], buf[i + 1], buf[i + 2], buf[i + 3]
        out[j] = 255 - min(255, c + k)
        out[j + 1] = 255 - min(255, m + k)
        out[j + 2] = 255 - min(255, y + k)
        j += 3
    return bytes(out)


_INVERT = bytes(range(255, -1, -1))
# byte -> its samples, raw or scaled to 0..255, for 1/2/4 bits per component
_UNPACK = {(bpc, scale): [bytes(((b >> s) & ((1 << bpc) - 1)) * (255 // ((1 << bpc) - 1) if scale else 1)
                                for s in range(8 - bpc, -1, -bpc)) for b in range(256)]
           for bpc in (1, 2, 4) for scale in (False, True)}


def _samples(data, w, h, ncomp, bpc, scale=True):
    """Packed rows -> one byte per sample (scaled to 0..255 unless `scale` is false)."""
    row_bytes = (w * ncomp * bpc + 7) // 8
    data = bytes(data[:row_bytes * h]).ljust(row_bytes * h, b"\0")
    if bpc == 8:
        return data
    if bpc == 16:
        return data[0::2]
    table, n = _UNPACK[bpc, scale], w * ncomp
    return b"".join(b"".join(map(table.__getitem__, data[r * row_bytes:(r + 1) * row_bytes]))[:n]
                    for r in range(h))


def _resample(a, sw, sh, w, h):
    """Nearest-neighbour scale of a one-byte-per-pixel plane from sw x sh to w x h."""
    pick = operator.itemgetter(*[x * sw // w for x in range(w)])
    rows, cache = [], {}
    for y in range(h):
        sy = y * sh // h
        if sy not in cache:
            row = pick(a[sy * sw:(sy + 1) * sw])
            cache[sy] = bytes(row if isinstance(row, tuple) else (row,))
        rows.append(cache[sy])
    return b"".join(rows)


def _mask_plane(doc, m, w, h, stencil):
    """SMask (soft mask) or Mask stream (stencil mask) -> w*h alpha bytes, or None if unreadable."""
    mw, mh = int(doc.r(m, "Width", 0) or 0), int(doc.r(m, "Height", 0) or 0)
    if mw <= 0 or mh <= 0:
        return None
    bpc = 1 if stencil else int(doc.r(m, "BitsPerComponent", 8) or 8)
    filters, parms = doc.r(m, "Filter"), doc.r(m, "DecodeParms")
    data, f = decode_filters(m.raw, filters, parms)
    if f in ("CCITTFaxDecode", "CCF"):
        data, f = ccitt_decode(data, _parms_for(doc, filters, parms, f), mh), None
    if f or bpc not in (1, 2, 4, 8, 16):
        return None
    a = _samples(data, mw, mh, 1, bpc)
    decode = doc.r(m, "Decode")
    flipped = isinstance(decode, list) and len(decode) >= 2 and decode[0] == 1 and decode[1] == 0
    if stencil != flipped:  # a stencil sample of 1 (or a soft one of 0 after [1 0]) is see-through
        a = a.translate(_INVERT)
    return a if (mw, mh) == (w, h) else _resample(a, mw, mh, w, h)


def _unmatte(color, alpha, matte, nc):
    """Undo colours premultiplied against the SMask's Matte colour."""
    m = [max(0, min(255, int(round(float(v) * 255)))) for v in matte[:nc]]
    out = bytearray(color)
    for i, a in enumerate(alpha):
        if 0 < a < 255:
            for j in range(nc):
                k = i * nc + j
                out[k] = max(0, min(255, m[j] + (color[k] - m[j]) * 255 // a))
    return bytes(out)


def _with_alpha(w, h, color, nc, alpha):
    out = bytearray(w * h * (nc + 1))
    for i in range(nc):
        out[i::nc + 1] = color[i::nc]
    out[nc::nc + 1] = alpha
    return _png(w, h, 4 if nc == 1 else 6, 8, bytes(out), w * (nc + 1))


def _parms_for(doc, filters, parms, name):
    """The DecodeParms entry belonging to filter `name` in a filter chain."""
    if not isinstance(filters, list):
        return doc.resolve(parms)
    parms = doc.resolve(parms)
    i = [doc.resolve(f) for f in filters].index(name)
    return doc.resolve(parms[i]) if isinstance(parms, list) and i < len(parms) else None


_INLINE_ABBR = {"W": "Width", "H": "Height", "BPC": "BitsPerComponent", "CS": "ColorSpace", "F": "Filter",
                "DP": "DecodeParms", "D": "Decode", "IM": "ImageMask", "I": "Interpolate"}


_CS_ABBR = {"G": "DeviceGray", "RGB": "DeviceRGB", "CMYK": "DeviceCMYK", "I": "Indexed"}
_FILTER_ABBR = {"AHx": "ASCIIHexDecode", "A85": "ASCII85Decode", "LZW": "LZWDecode", "Fl": "FlateDecode",
                "RL": "RunLengthDecode", "CCF": "CCITTFaxDecode", "DCT": "DCTDecode"}


def image_data(doc, stream, inline=False, fill=None):
    """Image XObject -> (ext, bytes) in a format Word can embed, or None.

    A stencil mask (ImageMask) is painted in `fill` ("RRGGBB", the fill color when it was drawn).
    Soft masks (SMask), stencil masks (Mask stream) and color-key masks on palette images become
    PNG transparency.

    ponytail: JPX/JBIG2 images are skipped; a JPEG keeps no transparency (it would have to be
    decoded); Lab/DeviceN treated as gray/RGB by component count.
    """
    d = {(_INLINE_ABBR.get(k, k) if inline else k): v for k, v in stream.dict.items()}
    r = lambda k, dflt=None: doc.resolve(d.get(k, dflt))
    w, h = int(r("Width", 0) or 0), int(r("Height", 0) or 0)
    if w <= 0 or h <= 0:
        return None
    filters = r("Filter")
    if isinstance(filters, list):
        filters = [doc.resolve(f) for f in filters]
    if inline:
        filters = [_FILTER_ABBR.get(f, f) for f in filters] if isinstance(filters, list) \
            else _FILTER_ABBR.get(filters, filters)
    parms = r("DecodeParms")
    data, img_filter = decode_filters(stream.raw, filters, parms)
    if img_filter == "CCITTFaxDecode":
        data, img_filter = ccitt_decode(data, _parms_for(doc, filters, parms, img_filter), h), None
    if img_filter == "DCTDecode":
        return "jpeg", data
    if img_filter:
        return None
    decode = r("Decode")
    flipped = isinstance(decode, list) and len(decode) >= 2 and decode[0] == 1 and decode[1] == 0
    if r("ImageMask"):
        # 1-bit palette image: both entries in the fill color, the unpainted one fully transparent
        color = bytes.fromhex(fill or "000000")
        return "png", _png(w, h, 3, 1, data, (w + 7) // 8, palette=color * 2,
                           trns=b"\x00\xff" if flipped else b"\xff\x00")
    bpc = int(r("BitsPerComponent", 8) or 8)
    cs = r("ColorSpace", "DeviceGray")
    if inline and isinstance(cs, str):
        cs = _CS_ABBR.get(cs, cs)
        if cs not in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Indexed"):
            cs = doc.r(doc.r({}, "ColorSpace", {}), cs, "DeviceRGB")
    palette = None
    ncomp, invert = 1, False
    kind = cs[0] if isinstance(cs, list) and cs else cs
    kind = doc.resolve(kind)
    if kind == "Indexed" and isinstance(cs, list) and len(cs) >= 4:
        base = doc.resolve(cs[1])
        base_kind = doc.resolve(base[0]) if isinstance(base, list) else base
        bn = 3
        if base_kind in ("DeviceGray", "CalGray", "G"):
            bn = 1
        elif base_kind in ("DeviceCMYK", "CMYK"):
            bn = 4
        elif base_kind == "ICCBased":
            bn = doc.r(doc.resolve(base[1]), "N", 3)
        look = doc.resolve(cs[3])
        look = doc.stream_data(look) if isinstance(look, Stream) else (look or b"")
        hival = int(doc.resolve(cs[2]) or 0)
        look = look[:(hival + 1) * bn]
        if bn == 4:
            look = _cmyk_to_rgb(look)
        elif bn == 1:
            look = bytes(b for g in look for b in (g, g, g))
        palette = look or b"\0\0\0"
    elif kind in ("DeviceRGB", "CalRGB", "Lab", "RGB"):
        ncomp = 3
    elif kind in ("DeviceCMYK", "CMYK"):
        ncomp = 4
    elif kind == "ICCBased":
        ncomp = doc.r(doc.resolve(cs[1]), "N", 3)
    elif kind in ("Separation",):
        ncomp, invert = 1, True
    elif kind == "DeviceN" and isinstance(cs, list):
        ncomp = len(doc.resolve(cs[1]) or [1])
        if ncomp not in (1, 3, 4):
            return None
    if flipped:
        invert = not invert
    if bpc not in (1, 2, 4, 8, 16) or (palette is not None and bpc == 16):
        return None

    alpha, matte = None, None
    smask, mask = r("SMask"), r("Mask")
    if isinstance(smask, Stream) and not inline:
        alpha, matte = _mask_plane(doc, smask, w, h, False), doc.r(smask, "Matte")
    elif isinstance(mask, Stream) and not inline:
        alpha = _mask_plane(doc, mask, w, h, True)
    if alpha is not None:
        if alpha.count(0) == len(alpha):
            return None  # nothing of it shows
        if alpha.count(255) == len(alpha):
            alpha = None

    if alpha is not None:
        if palette is not None:
            pal = [palette[i * 3:i * 3 + 3].ljust(3, b"\0") for i in range(256)]
            color, nc = b"".join(map(pal.__getitem__, _samples(data, w, h, 1, bpc, scale=False))), 3
        else:
            color, nc = _samples(data, w, h, ncomp, bpc), ncomp
            if invert:
                color = color.translate(_INVERT)
            if nc == 4:
                color, nc = _cmyk_to_rgb(color), 3
        if nc not in (1, 3):
            return None
        if isinstance(matte, list) and len(matte) >= nc:
            color = _unmatte(color, alpha, matte, nc)
        return "png", _with_alpha(w, h, color, nc, alpha)

    trns = None
    if isinstance(mask, list) and palette is not None:  # color key: index ranges that are see-through
        key = [int(doc.resolve(v) or 0) for v in mask[:2]]
        if len(key) == 2:
            trns = bytes(0 if key[0] <= i <= key[1] else 255 for i in range(len(palette) // 3))
    if palette is not None:
        return "png", _png(w, h, 3, bpc, data, (w * bpc + 7) // 8, palette=palette, trns=trns)
    row_bytes = (w * ncomp * bpc + 7) // 8
    if len(data) < row_bytes * h:
        data = data + b"\0" * (row_bytes * h - len(data))
    data = data[:row_bytes * h]
    if invert:
        data = data.translate(_INVERT)
    if ncomp == 4:
        if bpc != 8:
            return None
        data, ncomp = _cmyk_to_rgb(data), 3
        row_bytes = w * 3
    if ncomp == 3 and bpc < 8:
        return None
    color_type = 0 if ncomp == 1 else 2
    return "png", _png(w, h, color_type, bpc, data, row_bytes)
