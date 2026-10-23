"""Byte-level PDF object layer (PDF32000-2008 §7): lexer, xref tables/streams,
object streams, stream filters, page tree. Pure stdlib.

ponytail: no decryption (§7.6) -- encrypted files raise. Upgrade: RC4/AES
standard security handler.
"""
import base64
import re
import zlib

WS = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"
_REGULAR_END = set(WS + DELIM)


class Name(str):
    """PDF name object (/Foo) -- a str so dict lookups by plain 'Foo' work."""
    __slots__ = ()

    def __repr__(self):
        return "/" + self


class Op(str):
    """Bare keyword: content-stream operator, or true/false/null/R/obj/... ."""
    __slots__ = ()


class Ref:
    __slots__ = ("num", "gen")

    def __init__(self, num, gen=0):
        self.num, self.gen = num, gen

    def __eq__(self, o):
        return isinstance(o, Ref) and o.num == self.num

    def __hash__(self):
        return self.num

    def __repr__(self):
        return f"{self.num} {self.gen} R"


class Stream:
    __slots__ = ("dict", "raw", "_decoded")

    def __init__(self, d, raw):
        self.dict, self.raw, self._decoded = d, raw, None

    def get(self, k, default=None):
        return self.dict.get(k, default)

    def __repr__(self):
        return f"Stream({self.dict!r}, {len(self.raw)} bytes)"


class PDFError(Exception):
    pass


# ---------------------------------------------------------------- lexer §7.2/7.3

_ESC = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12,
        ord("("): 40, ord(")"): 41, ord("\\"): 92}


class Lexer:
    def __init__(self, data, pos=0):
        self.data, self.pos, self.n = data, pos, len(data)

    def skip_ws(self):
        d, n, p = self.data, self.n, self.pos
        while p < n:
            c = d[p]
            if c in WS:
                p += 1
            elif c == 37:  # % comment
                while p < n and d[p] not in (10, 13):
                    p += 1
            else:
                break
        self.pos = p

    def token(self):
        """Next primitive token, or None at EOF. Arrays/dicts delimiters come back as Op."""
        self.skip_ws()
        d, p = self.data, self.pos
        if p >= self.n:
            return None
        c = d[p]
        if c == 47:  # /name
            p += 1
            s = p
            while p < self.n and d[p] not in _REGULAR_END:
                p += 1
            raw = d[s:p]
            self.pos = p
            if b"#" in raw:
                raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
            return Name(raw.decode("latin-1"))
        if c == 40:
            return self._literal()
        if c == 60:
            if d[p + 1:p + 2] == b"<":
                self.pos = p + 2
                return Op("<<")
            e = d.find(b">", p)
            e = self.n if e < 0 else e
            h = bytes(x for x in d[p + 1:e] if x not in WS)
            self.pos = e + 1
            if len(h) % 2:
                h += b"0"
            try:
                return bytes.fromhex(h.decode("ascii"))
            except ValueError:
                return b""
        if c == 62 and d[p + 1:p + 2] == b">":
            self.pos = p + 2
            return Op(">>")
        if c in b"[]{}":
            self.pos = p + 1
            return Op(chr(c))
        s = p
        while p < self.n and d[p] not in _REGULAR_END:
            p += 1
        if p == s:  # stray delimiter like ')' or '>'
            self.pos = p + 1
            return Op(chr(c))
        self.pos = p
        w = d[s:p]
        if c in b"+-.0123456789":
            try:
                return int(w)
            except ValueError:
                try:
                    return float(w)
                except ValueError:
                    # malformed numbers like "--5" or "0.0.1" -- be lenient
                    m = re.match(rb"[+-]*(\d*\.?\d*)", w)
                    try:
                        return float(m.group(1) or 0) * (-1 if w.startswith(b"-") else 1)
                    except ValueError:
                        return 0
        return Op(w.decode("latin-1"))

    def _literal(self):
        d, p, n = self.data, self.pos + 1, self.n
        out = bytearray()
        depth = 1
        while p < n:
            c = d[p]
            if c == 92:
                p += 1
                if p >= n:
                    break
                e = d[p]
                if e in _ESC:
                    out.append(_ESC[e])
                    p += 1
                elif 48 <= e <= 55:
                    q = p
                    while q < p + 3 and q < n and 48 <= d[q] <= 55:
                        q += 1
                    out.append(int(d[p:q], 8) & 0xFF)
                    p = q
                elif e == 13:
                    p += 2 if d[p + 1:p + 2] == b"\n" else 1
                elif e == 10:
                    p += 1
                else:
                    out.append(e)
                    p += 1
                continue
            if c == 40:
                depth += 1
            elif c == 41:
                depth -= 1
                if depth == 0:
                    p += 1
                    break
            out.append(c)
            p += 1
        self.pos = p
        return bytes(out)

    def obj(self, tok=None):
        """Parse one complete object. `N G R` becomes Ref. Streams are NOT handled here."""
        t = self.token() if tok is None else tok
        if isinstance(t, Op):
            if t == "[":
                arr = []
                while True:
                    x = self.token()
                    if x is None or x == "]" and isinstance(x, Op):
                        return arr
                    arr.append(self.obj(x))
                    self._fold_ref(arr)
            if t == "<<":
                items = []
                while True:
                    x = self.token()
                    if x is None or (isinstance(x, Op) and x == ">>"):
                        break
                    items.append(self.obj(x))
                    self._fold_ref(items)
                return {items[i]: items[i + 1] for i in range(0, len(items) - 1, 2) if isinstance(items[i], str)}
            if t == "true":
                return True
            if t == "false":
                return False
            if t == "null":
                return None
        return t

    @staticmethod
    def _fold_ref(seq):
        if len(seq) >= 3 and isinstance(seq[-1], Op) and seq[-1] == "R" \
                and type(seq[-2]) is int and type(seq[-3]) is int:
            g, num = seq.pop(-2), seq.pop(-2)
            seq[-1] = Ref(num, g)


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


# ---------------------------------------------------------------- document §7.5

_OBJ_HDR = re.compile(rb"(\d+)\s+(\d+)\s+obj\b")


class PDFDocument:
    def __init__(self, data: bytes):
        start = data.find(b"%PDF-")
        if start < 0:
            raise PDFError("Not a PDF file (missing %PDF- header)")
        self.data = data[start:] if start else data
        self.xref = {}      # num -> ("o", offset) | ("c", objstm_num, index)
        self.trailer = {}
        self._cache = {}
        self._objstm_cache = {}
        try:
            self._load_xref()
        except Exception:
            self.xref, self.trailer = {}, {}
        if not self.xref or "Root" not in self.trailer:
            self._rebuild_xref()
        if self.trailer.get("Encrypt") is not None:
            raise PDFError("Encrypted PDF -- decryption is not supported")

    # -- xref
    def _load_xref(self):
        tail = self.data[-2048:]
        m = list(re.finditer(rb"startxref\s+(\d+)", tail))
        if not m:
            raise PDFError("no startxref")
        off = int(m[-1].group(1))
        seen = set()
        while off is not None and off not in seen and 0 <= off < len(self.data):
            seen.add(off)
            lx = Lexer(self.data, off)
            lx.skip_ws()
            if self.data.startswith(b"xref", lx.pos):
                trailer = self._read_xref_table(lx)
            else:
                trailer = self._read_xref_stream(off)
            for k, v in trailer.items():
                self.trailer.setdefault(k, v)
            # hybrid-reference files: /XRefStm points at an xref stream with the
            # compressed-object entries the classic table omits (§7.5.8.4)
            if isinstance(trailer.get("XRefStm"), int):
                try:
                    self._read_xref_stream(trailer["XRefStm"])
                except Exception:
                    pass
            prev = trailer.get("Prev")
            off = prev if isinstance(prev, int) else None

    def _read_xref_table(self, lx):
        lx.pos += 4
        while True:
            lx.skip_ws()
            if self.data.startswith(b"trailer", lx.pos):
                lx.pos += 7
                return lx.obj()
            start, count = lx.token(), lx.token()
            if not isinstance(start, int) or not isinstance(count, int):
                raise PDFError("bad xref subsection")
            lx.skip_ws()
            for i in range(count):
                line = self.data[lx.pos:lx.pos + 20]
                parts = line.split()
                if len(parts) < 3:
                    raise PDFError("bad xref entry")
                num = start + i
                if parts[2][:1] == b"n" and num not in self.xref:
                    self.xref[num] = ("o", int(parts[0]))
                elif num not in self.xref:
                    self.xref[num] = ("f",)
                lx.pos += 20
                lx.skip_ws()

    def _read_xref_stream(self, off):
        s = self._parse_indirect_at(off)
        if not isinstance(s, Stream):
            raise PDFError("xref offset is not a stream")
        d = s.dict
        data = self.stream_data(s)
        w = d.get("W", [1, 2, 1])
        size = d.get("Size", 0)
        index = d.get("Index", [0, size])
        entry_len = sum(w)
        pos = 0
        for j in range(0, len(index) - 1, 2):
            first, count = index[j], index[j + 1]
            for i in range(count):
                if pos + entry_len > len(data):
                    break
                f = []
                for width in w:
                    f.append(int.from_bytes(data[pos:pos + width], "big") if width else None)
                    pos += width
                t = 1 if f[0] is None else f[0]
                num = first + i
                if num in self.xref:
                    continue
                if t == 1:
                    self.xref[num] = ("o", f[1])
                elif t == 2:
                    self.xref[num] = ("c", f[1], f[2] or 0)
                else:
                    self.xref[num] = ("f",)
        return d

    def _rebuild_xref(self):
        """Damaged/missing xref: scan the whole file for 'N G obj' headers."""
        self.xref = {}
        for m in _OBJ_HDR.finditer(self.data):
            self.xref[int(m.group(1))] = ("o", m.start())
        trailers = [m.end() for m in re.finditer(rb"trailer", self.data)]
        for t in reversed(trailers):
            d = Lexer(self.data, t).obj()
            if isinstance(d, dict):
                for k, v in d.items():
                    self.trailer.setdefault(k, v)
        if "Root" not in self.trailer:
            for num in list(self.xref):
                o = self.get(num)
                dd = o.dict if isinstance(o, Stream) else o
                if isinstance(dd, dict):
                    if dd.get("Type") == "Catalog":
                        self.trailer["Root"] = Ref(num)
                    if dd.get("Type") == "XRef" and "Root" in dd:
                        self.trailer.setdefault("Root", dd["Root"])
                        self.trailer.setdefault("Info", dd.get("Info"))

    # -- objects
    def _parse_indirect_at(self, off):
        lx = Lexer(self.data, off)
        _, _, kw = lx.token(), lx.token(), lx.token()  # N G obj
        if kw != "obj":
            raise PDFError(f"no object at offset {off}")
        val = lx.obj()
        lx.skip_ws()
        if isinstance(val, dict) and self.data.startswith(b"stream", lx.pos):
            p = lx.pos + 6
            if self.data[p:p + 2] == b"\r\n":
                p += 2
            elif self.data[p:p + 1] in (b"\n", b"\r"):
                p += 1
            length = val.get("Length")
            if isinstance(length, Ref):
                length = self._length_ref(length)
            end = None
            if isinstance(length, int) and length >= 0:
                tail = self.data[p + length:p + length + 32]
                if b"endstream" in tail:
                    end = p + length
            if end is None:
                e = self.data.find(b"endstream", p)
                end = len(self.data) if e < 0 else e
                while end > p and self.data[end - 1] in (10, 13):
                    end -= 1
            return Stream(val, self.data[p:end])
        return val

    def _length_ref(self, ref):
        # avoid recursion loops: a /Length ref is always a plain direct integer object
        ent = self.xref.get(ref.num)
        if ent and ent[0] == "o":
            try:
                v = self._parse_indirect_at(ent[1])
                return v if isinstance(v, int) else None
            except Exception:
                return None
        v = self.get(ref.num)
        return v if isinstance(v, int) else None

    def get(self, num):
        if num in self._cache:
            return self._cache[num]
        ent = self.xref.get(num)
        val = None
        if ent and ent[0] == "o":
            try:
                val = self._parse_indirect_at(ent[1])
            except Exception:
                m = re.compile(rb"(?<!\d)%d\s+\d+\s+obj\b" % num).search(self.data)
                val = self._parse_indirect_at(m.start()) if m else None
        elif ent and ent[0] == "c":
            val = self._from_objstm(ent[1], ent[2], num)
        self._cache[num] = val
        return val

    def _from_objstm(self, stm_num, index, num):
        objs = self._objstm_cache.get(stm_num)
        if objs is None:
            objs = {}
            s = self.get(stm_num)
            if isinstance(s, Stream):
                data = self.stream_data(s)
                n, first = s.get("N", 0), s.get("First", 0)
                lx = Lexer(data)
                pairs = [(lx.token(), lx.token()) for _ in range(n)]
                for onum, rel in pairs:
                    if isinstance(onum, int) and isinstance(rel, int):
                        objs[onum] = Lexer(data, first + rel).obj()
            self._objstm_cache[stm_num] = objs
        return objs.get(num)

    def resolve(self, o, depth=0):
        while isinstance(o, Ref) and depth < 32:
            o = self.get(o.num)
            depth += 1
        return o

    def r(self, d, key, default=None):
        """Resolved dict lookup: works on dict or Stream."""
        if isinstance(d, Stream):
            d = d.dict
        if not isinstance(d, dict):
            return default
        v = self.resolve(d.get(key, default))
        return default if v is None else v

    def stream_data(self, s, stop_at_image=False):
        if not isinstance(s, Stream):
            return b""
        if s._decoded is None:
            f = self.resolve(s.dict.get("Filter"))
            p = self.resolve(s.dict.get("DecodeParms", s.dict.get("DP")))
            if isinstance(f, list):
                f = [self.resolve(x) for x in f]
            if isinstance(p, list):
                p = [self.resolve(x) for x in p]
            s._decoded = decode_filters(s.raw, f, p)[0]
        return s._decoded

    # -- pages §7.7.3
    @property
    def catalog(self):
        return self.resolve(self.trailer.get("Root")) or {}

    def pages(self):
        out = []
        root = self.r(self.catalog, "Pages")
        self._walk(self.catalog.get("Pages"), root, {}, out, set())
        if not out:  # broken tree: take every /Type /Page in object order
            for num in sorted(self.xref):
                o = self.get(num)
                if isinstance(o, dict) and o.get("Type") == "Page":
                    out.append(Page(self, num, o, {}))
        return out

    def _walk(self, ref, node, inh, out, seen):
        if not isinstance(node, dict) or id(node) in seen:
            return
        seen.add(id(node))
        inh = dict(inh)
        for k in ("Resources", "MediaBox", "CropBox", "Rotate"):
            if k in node:
                inh[k] = node[k]
        kids = self.resolve(node.get("Kids"))
        if node.get("Type") == "Page" or (kids is None and "Contents" in node):
            out.append(Page(self, ref.num if isinstance(ref, Ref) else None, node, inh))
            return
        for k in kids or []:
            self._walk(k, self.resolve(k), inh, out, seen)


class Page:
    def __init__(self, doc, num, d, inh):
        self.doc, self.num, self.dict = doc, num, d
        g = lambda k, dflt=None: doc.resolve(d.get(k, inh.get(k, dflt)))
        self.resources = g("Resources", {}) or {}
        box = g("CropBox") or g("MediaBox") or [0, 0, 612, 792]
        box = [float(doc.resolve(x) or 0) for x in box]
        self.box = (min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3]))
        self.width, self.height = self.box[2] - self.box[0], self.box[3] - self.box[1]
        self.rotate = int(g("Rotate", 0) or 0) % 360

    def contents(self):
        c = self.doc.resolve(self.dict.get("Contents"))
        parts = c if isinstance(c, list) else [c]
        return b"\n".join(self.doc.stream_data(self.doc.resolve(p)) for p in parts)


if __name__ == "__main__":
    # self-check: lexer + filters
    lx = Lexer(b"<< /A 1 0 R /B [1 2.5 (x\\)y) <414>] /C#20D true >>")
    o = lx.obj()
    assert o["A"] == Ref(1) and o["B"] == [1, 2.5, b"x)y", b"A@"] and o["C D"] is True, o
    assert _ascii85(b"87cURD]i,\"Ebo7~>") == b"Hello World"
    assert _runlength(b"\x02abc\xfdz\x80") == b"abczzzz"
    assert decode_filters(zlib.compress(b"hi"), "FlateDecode", None)[0] == b"hi"
    print("pdf_parser OK")
