"""PDF image XObjects -> PNG/JPEG bytes Word can embed."""
import struct
import zlib

from ..pdf import Stream, decode_filters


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


_INLINE_ABBR = {"W": "Width", "H": "Height", "BPC": "BitsPerComponent", "CS": "ColorSpace", "F": "Filter",
                "DP": "DecodeParms", "D": "Decode", "IM": "ImageMask", "I": "Interpolate"}


_CS_ABBR = {"G": "DeviceGray", "RGB": "DeviceRGB", "CMYK": "DeviceCMYK", "I": "Indexed"}


def image_data(doc, stream, inline=False):
    """Image XObject -> (ext, bytes) in a format Word can embed, or None.

    ponytail: JPX/JBIG2/CCITT images are skipped, SMask alpha only for 8-bit non-indexed
    images, Lab/DeviceN treated as gray/RGB by component count.
    """
    d = {(_INLINE_ABBR.get(k, k) if inline else k): v for k, v in stream.dict.items()}
    r = lambda k, dflt=None: doc.resolve(d.get(k, dflt))
    w, h = int(r("Width", 0) or 0), int(r("Height", 0) or 0)
    if w <= 0 or h <= 0:
        return None
    filters = r("Filter")
    if isinstance(filters, list):
        filters = [doc.resolve(f) for f in filters]
    parms = r("DecodeParms")
    data, img_filter = decode_filters(stream.raw, filters, parms)
    if img_filter in ("DCTDecode", "DCT"):
        return "jpeg", data
    if img_filter:
        return None
    bpc = int(r("BitsPerComponent", 8) or 8)
    cs = r("ColorSpace", "DeviceGray")
    if inline and isinstance(cs, str):
        cs = _CS_ABBR.get(cs, cs)
        if cs not in ("DeviceGray", "DeviceRGB", "DeviceCMYK", "Indexed"):
            cs = doc.r(doc.r({}, "ColorSpace", {}), cs, "DeviceRGB")
    decode = r("Decode")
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
    if isinstance(decode, list) and len(decode) >= 2 and decode[0] == 1 and decode[1] == 0:
        invert = not invert
    if palette is not None:
        row_bytes = (w * bpc + 7) // 8
        if bpc not in (1, 2, 4, 8):
            return None
        return "png", _png(w, h, 3, bpc, data, row_bytes, palette=palette)
    row_bytes = (w * ncomp * bpc + 7) // 8
    if len(data) < row_bytes * h:
        data = data + b"\0" * (row_bytes * h - len(data))
    data = data[:row_bytes * h]
    if invert:
        data = bytes(255 - b for b in data)
    if ncomp == 4:
        if bpc != 8:
            return None
        data, ncomp = _cmyk_to_rgb(data), 3
        row_bytes = w * 3
    if bpc not in (1, 2, 4, 8, 16) or (ncomp == 3 and bpc < 8):
        return None
    color_type = 0 if ncomp == 1 else 2
    smask = doc.resolve(d.get("SMask"))
    if isinstance(smask, Stream) and bpc == 8 and not inline:
        sw, sh = doc.r(smask, "Width", 0), doc.r(smask, "Height", 0)
        sdata, sf = decode_filters(smask.raw, doc.r(smask, "Filter"), doc.r(smask, "DecodeParms"))
        if not sf and sw == w and sh == h and doc.r(smask, "BitsPerComponent", 8) == 8 and len(sdata) >= w * h:
            merged = bytearray()
            for y in range(h):
                row = data[y * row_bytes:(y + 1) * row_bytes]
                arow = sdata[y * w:(y + 1) * w]
                for x in range(w):
                    merged += row[x * ncomp:(x + 1) * ncomp]
                    merged.append(arow[x])
            return "png", _png(w, h, 4 if ncomp == 1 else 6, 8, bytes(merged), w * (ncomp + 1))
    return "png", _png(w, h, color_type, bpc, data, row_bytes)
