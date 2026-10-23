"""Minimal pure-stdlib PDF parser: byte-stream tokenizer, object/content-stream
decoding, image + text extraction. No pypdf / pymupdf.

ponytail: supports the common case only -- no encryption, no PNG/TIFF predictor
on Flate streams, no indexed/ICC colorspaces for images. Type0/Identity-H CID
fonts are decoded via their /ToUnicode CMap (bfchar/bfrange only, no array
destinations) -- a font with no /ToUnicode and non-WinAnsi simple fonts with a
custom /Differences encoding both fall back to a raw cp1252 guess.
"""
import re
import struct
import zlib

WHITESPACE = b"\x00\t\n\x0c\r "
DELIMS = b"()<>[]{}/%"


class Ref:
    __slots__ = ("num", "gen")

    def __init__(self, num, gen):
        self.num, self.gen = num, gen

    def __repr__(self):
        return f"Ref({self.num},{self.gen})"


class Stream:
    __slots__ = ("dict", "raw")

    def __init__(self, d, raw):
        self.dict = d
        self.raw = raw


class Tokenizer:
    def __init__(self, data, pos=0):
        self.data = data
        self.pos = pos
        self.n = len(data)

    def skip_ws(self):
        d, n = self.data, self.n
        while self.pos < n:
            c = d[self.pos]
            if c in WHITESPACE:
                self.pos += 1
            elif c == 0x25:  # '%' comment to EOL
                while self.pos < n and d[self.pos] not in b"\r\n":
                    self.pos += 1
            else:
                break

    def parse_value(self):
        self.skip_ws()
        d = self.data
        if self.pos >= self.n:
            return None
        c = d[self.pos]
        if c == 0x2F:  # '/'
            return self._parse_name()
        if c == 0x28:  # '('
            return self._parse_literal_string()
        if c == 0x3C:  # '<'
            if d[self.pos + 1 : self.pos + 2] == b"<":
                return self._parse_dict_or_stream()
            return self._parse_hex_string()
        if c == 0x5B:  # '['
            return self._parse_array()
        if c in b"+-.0123456789":
            return self._parse_number_or_ref()
        if d[self.pos : self.pos + 4] == b"true":
            self.pos += 4
            return True
        if d[self.pos : self.pos + 5] == b"false":
            self.pos += 5
            return False
        if d[self.pos : self.pos + 4] == b"null":
            self.pos += 4
            return None
        start = self.pos
        while self.pos < self.n and d[self.pos] not in WHITESPACE and d[self.pos] not in DELIMS:
            self.pos += 1
        if self.pos == start:  # stray delimiter (e.g. ']' '}' '>') -- consume one byte
            self.pos += 1
            return ("kw", chr(d[start]))
        return ("kw", d[start : self.pos].decode("latin-1"))

    def _parse_name(self):
        self.pos += 1
        start = self.pos
        d = self.data
        out = bytearray()
        while self.pos < self.n and d[self.pos] not in WHITESPACE and d[self.pos] not in DELIMS:
            if d[self.pos] == 0x23 and self.pos + 2 < self.n:  # '#XX' escape
                try:
                    out.append(int(d[self.pos + 1 : self.pos + 3], 16))
                    self.pos += 3
                    continue
                except ValueError:
                    pass
            out.append(d[self.pos])
            self.pos += 1
        return ("name", out.decode("latin-1"))

    def _parse_literal_string(self):
        d = self.data
        self.pos += 1
        depth = 1
        out = bytearray()
        while self.pos < self.n and depth > 0:
            c = d[self.pos]
            if c == 0x5C:  # backslash
                self.pos += 1
                if self.pos >= self.n:
                    break
                e = d[self.pos]
                esc = {0x6E: 0x0A, 0x72: 0x0D, 0x74: 0x09, 0x62: 0x08, 0x66: 0x0C,
                       0x28: 0x28, 0x29: 0x29, 0x5C: 0x5C}
                if e in esc:
                    out.append(esc[e])
                    self.pos += 1
                elif e in b"01234567":
                    digits = d[self.pos : self.pos + 3]
                    m = re.match(rb"[0-7]{1,3}", digits)
                    val = int(m.group(), 8) & 0xFF
                    out.append(val)
                    self.pos += len(m.group())
                elif e in b"\r\n":
                    self.pos += 1
                    if d[self.pos - 1 : self.pos] == b"\r" and d[self.pos : self.pos + 1] == b"\n":
                        self.pos += 1
                else:
                    out.append(e)
                    self.pos += 1
                continue
            if c == 0x28:
                depth += 1
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    self.pos += 1
                    break
            out.append(c)
            self.pos += 1
        return ("str", bytes(out))

    def _parse_hex_string(self):
        self.pos += 1
        start = self.pos
        d = self.data
        while self.pos < self.n and d[self.pos] != 0x3E:
            self.pos += 1
        hexstr = d[start : self.pos].translate(None, delete=WHITESPACE)
        self.pos += 1
        if len(hexstr) % 2:
            hexstr += b"0"
        try:
            return ("str", bytes.fromhex(hexstr.decode("ascii")))
        except ValueError:
            return ("str", b"")

    def _parse_array(self):
        self.pos += 1
        out = []
        while True:
            self.skip_ws()
            if self.pos >= self.n or self.data[self.pos] == 0x5D:
                self.pos += 1
                break
            v = self.parse_value()
            if isinstance(v, tuple) and v[0] == "kw" and v[1] == "]":
                break
            out.append(_unwrap(v))
        return out

    def _parse_dict_or_stream(self):
        self.pos += 2
        d = {}
        while True:
            self.skip_ws()
            if self.data[self.pos : self.pos + 2] == b">>":
                self.pos += 2
                break
            key = self.parse_value()
            if not (isinstance(key, tuple) and key[0] == "name"):
                break
            val = self.parse_value()
            d[key[1]] = _unwrap(val)
        save = self.pos
        self.skip_ws()
        if self.data[self.pos : self.pos + 6] == b"stream":
            self.pos += 6
            if self.data[self.pos : self.pos + 2] == b"\r\n":
                self.pos += 2
            elif self.data[self.pos : self.pos + 1] in (b"\n", b"\r"):
                self.pos += 1
            data_start = self.pos
            length = d.get("Length")
            end_idx = None
            if isinstance(length, int):
                candidate = data_start + length
                tail = self.data[candidate : candidate + 20]
                if b"endstream" in tail:
                    end_idx = candidate
            if end_idx is None:
                m = re.search(rb"endstream", self.data[data_start:])
                end_idx = data_start + m.start() if m else self.n
                raw = self.data[data_start:end_idx]
                raw = raw[:-2] if raw.endswith(b"\r\n") else (raw[:-1] if raw.endswith((b"\n", b"\r")) else raw)
            else:
                raw = self.data[data_start:end_idx]
            m2 = re.search(rb"endstream", self.data[end_idx:])
            self.pos = end_idx + m2.end() if m2 else self.n
            return Stream(d, raw)
        self.pos = save
        return d

    def _parse_number_or_ref(self):
        save = self.pos
        n1 = self._read_number()
        if isinstance(n1, int) and n1 >= 0:
            save2 = self.pos
            self.skip_ws()
            start = self.pos
            if self.pos < self.n and self.data[self.pos] in b"0123456789":
                n2 = self._read_number()
                self.skip_ws()
                if self.data[self.pos : self.pos + 1] == b"R" and (
                    self.pos + 1 >= self.n or self.data[self.pos + 1] in WHITESPACE or self.data[self.pos + 1] in DELIMS
                ):
                    self.pos += 1
                    return Ref(n1, n2)
            self.pos = save2
        return n1

    def _read_number(self):
        d = self.data
        start = self.pos
        if d[self.pos] in b"+-":
            self.pos += 1
        while self.pos < self.n and d[self.pos] in b"0123456789.":
            self.pos += 1
        text = d[start : self.pos].decode("latin-1")
        try:
            return int(text)
        except ValueError:
            try:
                return float(text)
            except ValueError:
                return 0


def _unwrap(v):
    if isinstance(v, tuple):
        if v[0] == "name":
            return "/" + v[1]
        if v[0] == "str":
            return v[1]
    return v


class PDFDocument:
    def __init__(self, data: bytes):
        if not data.startswith(b"%PDF-"):
            raise ValueError("Not a PDF file (missing %PDF- header)")
        self.data = data
        self.objects = {}
        self._scan_objects()
        self._load_object_streams()

    def _scan_objects(self):
        for m in re.finditer(rb"(?<![0-9])(\d+)[ \t]+(\d+)[ \t]+obj\b", self.data):
            num = int(m.group(1))
            tok = Tokenizer(self.data, m.end())
            try:
                val = tok.parse_value()
            except Exception:
                continue
            self.objects[num] = _unwrap(val)

    def _load_object_streams(self):
        """PDF 1.5+ may pack small objects (fonts, Pages nodes, ...) inside a
        compressed /ObjStm instead of writing them as literal 'N 0 obj', so
        the regex scan above never sees them. Decode those streams too.
        ponytail: no xref-stream parsing, so an object that exists only via
        /XRef (never referenced by any ObjStm either) stays unresolved.
        """
        for obj in list(self.objects.values()):
            if not (isinstance(obj, Stream) and obj.dict.get("Type") == "/ObjStm"):
                continue
            try:
                data = self._decode_stream(obj)
            except Exception:
                continue
            first = obj.dict.get("First", 0)
            header_nums = [int(x) for x in re.findall(rb"\d+", data[:first])]
            for num, rel_off in zip(header_nums[0::2], header_nums[1::2]):
                if num in self.objects:
                    continue
                try:
                    val = Tokenizer(data, first + rel_off).parse_value()
                except Exception:
                    continue
                self.objects[num] = _unwrap(val)

    def resolve(self, obj):
        seen = 0
        while isinstance(obj, Ref) and seen < 32:
            obj = self.objects.get(obj.num)
            seen += 1
        return obj

    def get_catalog(self):
        for obj in self.objects.values():
            d = obj.dict if isinstance(obj, Stream) else obj
            if isinstance(d, dict) and d.get("Type") == "/Catalog":
                return d
        return None

    def get_pages(self):
        pages = []
        catalog = self.get_catalog()
        root_pages = self.resolve(catalog.get("Pages")) if catalog else None
        if isinstance(root_pages, dict):
            self._walk_pages(root_pages, pages, inherited={})
        if not pages:
            for num in sorted(self.objects):
                obj = self.objects[num]
                if isinstance(obj, dict) and obj.get("Type") == "/Page":
                    pages.append(obj)
        return pages

    def _walk_pages(self, node, out, inherited, depth=0):
        if depth > 50 or not isinstance(node, dict):
            return
        inherited = dict(inherited)
        for key in ("Resources", "MediaBox"):
            if key in node:
                inherited[key] = node[key]
        if node.get("Type") == "/Page":
            page = dict(node)
            for k, v in inherited.items():
                page.setdefault(k, v)
            out.append(page)
            return
        kids = self.resolve(node.get("Kids", []))
        if isinstance(kids, list):
            for kid in kids:
                self._walk_pages(self.resolve(kid), out, inherited, depth + 1)

    def get_content_bytes(self, page):
        contents = self.resolve(page.get("Contents"))
        if isinstance(contents, Stream):
            contents = [contents]
        elif isinstance(contents, list):
            contents = [self.resolve(c) for c in contents]
        else:
            contents = []
        parts = []
        for c in contents:
            if isinstance(c, Stream):
                parts.append(self._decode_stream(c))
        return b"\n".join(parts)

    def _decode_stream(self, stream: Stream) -> bytes:
        data = stream.raw
        filt = stream.dict.get("Filter")
        if filt is None:
            return data
        filters = filt if isinstance(filt, list) else [filt]
        for f in filters:
            if f == "/FlateDecode":
                try:
                    data = zlib.decompress(data)
                except zlib.error:
                    try:
                        data = zlib.decompressobj().decompress(data)
                    except zlib.error:
                        pass
            elif f == "/ASCIIHexDecode":
                data = bytes.fromhex(re.sub(rb"[^0-9a-fA-F]", b"", data).decode("ascii"))
            # DCTDecode / JPXDecode / CCITTFaxDecode left as-is (handled by image extractor)
        return data

    def get_resource(self, page, category, name):
        res = self.resolve(page.get("Resources", {}))
        cat = self.resolve(res.get(category, {})) if isinstance(res, dict) else {}
        if not isinstance(cat, dict):
            return None
        return self.resolve(cat.get(name))

    def get_tounicode(self, font_dict):
        """CID(int) -> unicode string map for a Type0 font, cached per font dict."""
        cache = self.__dict__.setdefault("_cmap_cache", {})
        key = id(font_dict)
        if key not in cache:
            tu = self.resolve(font_dict.get("ToUnicode"))
            cache[key] = _parse_tounicode(self._decode_stream(tu)) if isinstance(tu, Stream) else {}
        return cache[key]


# ---- content-stream operator parsing -------------------------------------

def _mat_mul(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _apply(m, x, y):
    a, b, c, d, e, f = m
    return x * a + y * c + e, x * b + y * d + f


IDENTITY = (1, 0, 0, 1, 0, 0)

# WinAnsi-ish approximation for simple base-14 fonts.
_DECODE = "cp1252"


def _parse_tounicode(data: bytes) -> dict:
    text = data.decode("latin-1", errors="ignore")
    mapping = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            src = int(m.group(1), 16)
            try:
                mapping[src] = bytes.fromhex(m.group(2)).decode("utf-16-be", errors="replace")
            except ValueError:
                pass
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            lo, hi = int(m.group(1), 16), int(m.group(2), 16)
            try:
                base = int(m.group(3), 16)
            except ValueError:
                continue
            for i, cid in enumerate(range(lo, min(hi, lo + 65535) + 1)):
                mapping[cid] = chr(base + i)
    return mapping


def parse_content_stream(doc: "PDFDocument", page: dict, data: bytes, max_form_depth=4):
    """Yields dicts: {'type':'text','x','y','size','text'} or
    {'type':'image','x','y','w','h','xobj'} in stream order."""
    items = []
    _run(doc, page, data, IDENTITY, items, max_form_depth)
    return items


def _run(doc, page, data, base_ctm, items, depth):
    tok = Tokenizer(data)
    stack = []
    ctm_stack = []
    ctm = base_ctm
    tm = tlm = IDENTITY
    font_size = 1.0
    leading = 0.0
    font_bold = False
    font_italic = False
    font_is_cid = False
    font_tounicode = None

    def show(text_bytes):
        nonlocal tm
        if font_is_cid:
            # Identity-H: 2-byte CIDs, decoded via the font's /ToUnicode CMap.
            chars = []
            for i in range(0, len(text_bytes) - 1, 2):
                code = (text_bytes[i] << 8) | text_bytes[i + 1]
                chars.append(font_tounicode.get(code, "") if font_tounicode else "")
            text = "".join(chars)
            char_count = max(len(text_bytes) // 2, 1)
        else:
            try:
                text = text_bytes.decode(_DECODE, errors="replace")
            except LookupError:
                text = text_bytes.decode("latin-1", errors="replace")
            char_count = max(len(text_bytes), 1)
        if text.strip():
            x, y = _apply(_mat_mul(tm, ctm), 0, 0)
            scale = (tm[0] ** 2 + tm[1] ** 2) ** 0.5
            items.append({
                "type": "text", "x": x, "y": y, "size": font_size * scale, "text": text,
                "bold": font_bold, "italic": font_italic,
            })
        advance = 0.001 * font_size * char_count * 500
        tm = _mat_mul((1, 0, 0, 1, advance, 0), tm)

    while True:
        tok.skip_ws()
        if tok.pos >= tok.n:
            break
        v = tok.parse_value()
        if isinstance(v, tuple) and v[0] == "kw":
            op = v[1]
            if op == "q":
                ctm_stack.append(ctm)
            elif op == "Q":
                if ctm_stack:
                    ctm = ctm_stack.pop()
            elif op == "cm" and len(stack) >= 6:
                ctm = _mat_mul(tuple(stack[-6:]), ctm)
            elif op == "BT":
                tm = tlm = IDENTITY
            elif op == "ET":
                pass
            elif op == "Tf" and len(stack) >= 1:
                font_size = stack[-1] if isinstance(stack[-1], (int, float)) else font_size
                font_bold = font_italic = font_is_cid = False
                font_tounicode = None
                if len(stack) >= 2 and isinstance(stack[-2], str) and stack[-2].startswith("/"):
                    fdict = doc.get_resource(page, "Font", stack[-2][1:])
                    if isinstance(fdict, dict):
                        basefont = (fdict.get("BaseFont", "") or "").lower()
                        font_bold = "bold" in basefont
                        font_italic = "italic" in basefont or "oblique" in basefont
                        if fdict.get("Subtype") == "/Type0":
                            font_is_cid = True
                            font_tounicode = doc.get_tounicode(fdict)
            elif op in ("Td", "TD") and len(stack) >= 2:
                tx, ty = stack[-2], stack[-1]
                tlm = _mat_mul((1, 0, 0, 1, tx, ty), tlm)
                tm = tlm
                if op == "TD":
                    leading = -ty
            elif op == "Tm" and len(stack) >= 6:
                tlm = tm = tuple(stack[-6:])
            elif op == "T*":
                tlm = _mat_mul((1, 0, 0, 1, 0, -leading), tlm)
                tm = tlm
            elif op == "Tj" and stack and isinstance(stack[-1], bytes):
                show(stack[-1])
            elif op in ("'", '"') and stack and isinstance(stack[-1], bytes):
                tlm = _mat_mul((1, 0, 0, 1, 0, -leading), tlm)
                tm = tlm
                show(stack[-1])
            elif op == "TJ" and stack and isinstance(stack[-1], list):
                for el in stack[-1]:
                    if isinstance(el, bytes):
                        show(el)
                    elif isinstance(el, (int, float)):
                        tm = _mat_mul((1, 0, 0, 1, -el / 1000.0 * font_size, 0), tm)
            elif op == "Do" and stack:
                _do_xobject(doc, page, stack[-1], ctm, items, depth)
            stack = []
        else:
            stack.append(_unwrap(v))


def _do_xobject(doc, page, name, ctm, items, depth):
    if not isinstance(name, str) or not name.startswith("/"):
        return
    xobj = doc.get_resource(page, "XObject", name[1:])
    if not isinstance(xobj, Stream):
        return
    subtype = xobj.dict.get("Subtype")
    x0, y0 = _apply(ctm, 0, 0)
    x1, y1 = _apply(ctm, 1, 1)
    if subtype == "/Image":
        items.append({"type": "image", "x": min(x0, x1), "y": min(y0, y1),
                      "w": abs(x1 - x0), "h": abs(y1 - y0), "xobj": xobj})
    elif subtype == "/Form" and depth > 0:
        fm = xobj.dict.get("Matrix", IDENTITY)
        sub_ctm = _mat_mul(tuple(fm), ctm)
        content = doc._decode_stream(xobj)
        fake_page = dict(page)
        if "Resources" in xobj.dict:
            fake_page["Resources"] = xobj.dict["Resources"]
        _run(doc, fake_page, content, sub_ctm, items, depth - 1)


# ---- image extraction ------------------------------------------------------

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _write_png(width, height, ncomp, rows: bytes) -> bytes:
    color_type = {1: 0, 3: 2, 4: 6}.get(ncomp, 2)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    stride = width * ncomp
    scanlines = bytearray()
    for r in range(height):
        scanlines.append(0)
        scanlines += rows[r * stride : (r + 1) * stride]
    idat = zlib.compress(bytes(scanlines), 6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def extract_image(doc: "PDFDocument", xobj: Stream):
    """Returns (ext, bytes) or None if the image colorspace/filter isn't supported."""
    d = xobj.dict
    filt = d.get("Filter")
    filters = filt if isinstance(filt, list) else ([filt] if filt else [])
    width, height = d.get("Width", 0), d.get("Height", 0)
    if not width or not height:
        return None
    if filters and filters[-1] in ("/DCTDecode",):
        # JPEG already in final byte form -- keep as-is.
        return "jpg", xobj.raw
    raw = xobj.raw
    for f in filters:
        if f == "/FlateDecode":
            try:
                raw = zlib.decompress(raw)
            except zlib.error:
                return None
        elif f in ("/DCTDecode", "/JPXDecode", "/CCITTFaxDecode"):
            return None  # ponytail: unsupported compressed image format, skip
    cs = doc.resolve(d.get("ColorSpace"))
    bpc = d.get("BitsPerComponent", 8)
    if bpc != 8:
        return None  # ponytail: only 8-bit samples supported
    if cs in ("/DeviceGray", "/CalGray") or cs is None:
        ncomp = 1
    elif cs in ("/DeviceRGB", "/CalRGB"):
        ncomp = 3
    elif cs == "/DeviceCMYK":
        ncomp = 4
    else:
        return None  # ponytail: indexed/ICC colorspaces unsupported, skip image
    expected = width * height * ncomp
    if len(raw) < expected:
        return None
    raw = raw[:expected]
    if ncomp == 4:
        rgb = bytearray(width * height * 3)
        for i in range(width * height):
            c, m, y, k = raw[i * 4 : i * 4 + 4]
            rgb[i * 3] = 255 - min(255, c + k)
            rgb[i * 3 + 1] = 255 - min(255, m + k)
            rgb[i * 3 + 2] = 255 - min(255, y + k)
        raw = bytes(rgb)
        ncomp = 3
    return "png", _write_png(width, height, ncomp, raw)


def jpeg_size(data: bytes):
    """ponytail: minimal SOFx marker scan, no EXIF/thumbnail handling."""
    i = 2
    n = len(data)
    while i < n - 9:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD9:
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        i += 2 + length
    return None
