"""Stream filters (PDF32000-2008 §7.4): Flate, LZW, ASCII85, ASCIIHex, RunLength,
plus PNG/TIFF predictors. Image codecs (DCT, JPX, ...) are passed through."""
import base64
import zlib

from .lexer import WS

# ---------------------------------------------------------------- filters §7.4

def _png_unpredict(data, columns, colors, bpc):
    bpp = max(1, colors * bpc // 8)
    row = (columns * colors * bpc + 7) // 8
    out = bytearray()
    prev = bytearray(row)
    for i in range(0, len(data), row + 1):
        ft = data[i]
        cur = bytearray(data[i + 1:i + 1 + row])
        cur.extend(b"\0" * (row - len(cur)))
        if ft == 1:
            for j in range(bpp, row):
                cur[j] = (cur[j] + cur[j - bpp]) & 0xFF
        elif ft == 2:
            for j in range(row):
                cur[j] = (cur[j] + prev[j]) & 0xFF
        elif ft == 3:
            for j in range(row):
                a = cur[j - bpp] if j >= bpp else 0
                cur[j] = (cur[j] + ((a + prev[j]) >> 1)) & 0xFF
        elif ft == 4:
            for j in range(row):
                a = cur[j - bpp] if j >= bpp else 0
                b = prev[j]
                c = prev[j - bpp] if j >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                cur[j] = (cur[j] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        out += cur
        prev = cur
    return bytes(out)


def _tiff_unpredict(data, columns, colors, bpc):
    if bpc != 8:
        return data  # ponytail: TIFF predictor only for 8-bit samples
    row = columns * colors
    out = bytearray(data)
    for r in range(0, len(out), row):
        for j in range(r + colors, min(r + row, len(out))):
            out[j] = (out[j] + out[j - colors]) & 0xFF
    return bytes(out)


def _predict(data, parms):
    if not isinstance(parms, dict):
        return data
    pred = parms.get("Predictor", 1)
    cols, colors, bpc = parms.get("Columns", 1), parms.get("Colors", 1), parms.get("BitsPerComponent", 8)
    if pred >= 10:
        return _png_unpredict(data, cols, colors, bpc)
    if pred == 2:
        return _tiff_unpredict(data, cols, colors, bpc)
    return data


def _flate(data):
    try:
        return zlib.decompress(data)
    except zlib.error:
        d = zlib.decompressobj()
        try:
            return d.decompress(data)  # truncated / trailing-garbage streams
        except zlib.error:
            # some writers omit the zlib header
            try:
                return zlib.decompressobj(-15).decompress(data)
            except zlib.error:
                return b""


def _ascii85(data):
    data = bytes(c for c in data if c not in WS)
    if data.startswith(b"<~"):
        data = data[2:]
    try:
        return base64.a85decode(data.split(b"~>")[0])
    except ValueError:
        return b""


def _lzw(data, early=1):
    out = bytearray()
    table = [bytes([i]) for i in range(256)] + [b"", b""]
    bits, buf, nbits, prev = 9, 0, 0, None
    for byte in data:
        buf = (buf << 8) | byte
        nbits += 8
        while nbits >= bits:
            nbits -= bits
            code = (buf >> nbits) & ((1 << bits) - 1)
            if code == 256:
                table = table[:258]
                bits, prev = 9, None
                continue
            if code == 257:
                return bytes(out)
            if prev is None:
                entry = table[code]
            elif code < len(table):
                entry = table[code]
                table.append(prev + entry[:1])
            else:
                entry = prev + prev[:1]
                table.append(entry)
            out += entry
            prev = entry
            if len(table) + early >= (1 << bits) and bits < 12:
                bits += 1
    return bytes(out)


def _runlength(data):
    out = bytearray()
    i = 0
    while i < len(data):
        n = data[i]
        if n == 128:
            break
        if n < 128:
            out += data[i + 1:i + 2 + n]
            i += n + 2
        else:
            out += data[i + 1:i + 2] * (257 - n)
            i += 2
    return bytes(out)


IMAGE_FILTERS = {"DCTDecode", "JPXDecode", "CCITTFaxDecode", "JBIG2Decode", "DCT", "CCF"}


def decode_filters(raw, filters, parms, stop_at_image=True):
    """Apply a filter chain. Returns (data, remaining_image_filter_or_None)."""
    if not isinstance(filters, list):
        filters = [filters] if filters else []
    if not isinstance(parms, list):
        parms = [parms] * len(filters)
    data = raw
    for i, f in enumerate(filters):
        p = parms[i] if i < len(parms) else None
        if f in ("FlateDecode", "Fl"):
            data = _predict(_flate(data), p)
        elif f in ("LZWDecode", "LZW"):
            data = _predict(_lzw(data, (p or {}).get("EarlyChange", 1) if isinstance(p, dict) else 1), p)
        elif f in ("ASCII85Decode", "A85"):
            data = _ascii85(data)
        elif f in ("ASCIIHexDecode", "AHx"):
            h = bytes(c for c in data.split(b">")[0] if c not in WS)
            data = bytes.fromhex((h + b"0" * (len(h) % 2)).decode("ascii", "ignore"))
        elif f in ("RunLengthDecode", "RL"):
            data = _runlength(data)
        elif f in IMAGE_FILTERS and stop_at_image:
            return data, f
        else:
            return data, f  # ponytail: unknown filter, hand back as-is
    return data, None
