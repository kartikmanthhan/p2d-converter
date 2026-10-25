"""PDF document (PDF32000-2008 §7.5, §7.7): xref tables/streams, object streams,
indirect objects, page tree.

ponytail: no decryption (§7.6) -- encrypted files raise. Upgrade: RC4/AES
standard security handler."""
import re

from .filters import decode_filters
from .lexer import Lexer
from .objects import PDFError, Ref, Stream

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
        if self.rotate in (90, 270):  # size of the page as displayed
            self.width, self.height = self.height, self.width

    def contents(self):
        c = self.doc.resolve(self.dict.get("Contents"))
        parts = c if isinstance(c, list) else [c]
        return b"\n".join(self.doc.stream_data(self.doc.resolve(p)) for p in parts)
