"""Font handling (PDF32000 §9.5-9.10): character code -> unicode text + glyph width,
plus bold/italic/family detection for DOCX run formatting.

ponytail: no AFM metrics for the non-embedded standard-14 fonts (flat 500/600
width guess), no predefined CJK CMaps other than Identity-H/V (2-byte codes)."""
import re

from ..pdf import Lexer, Op, Stream
from .glyphs import _PUA_FIX, _base_table, glyph_to_unicode


def parse_cmap(data):
    """ToUnicode / embedded CMap -> (code->str map, sorted list of code byte lengths)."""
    lx = Lexer(data)
    m, lens = {}, set()
    stack = []
    while True:
        t = lx.token()
        if t is None:
            break
        if isinstance(t, Op):
            if t == "[":
                lx.pos -= 1
                stack.append(lx.obj())
                continue
            if t == "endcodespacerange":
                for i in range(0, len(stack) - 1, 2):
                    if isinstance(stack[i], bytes):
                        lens.add(len(stack[i]))
            elif t == "endbfchar":
                for i in range(0, len(stack) - 1, 2):
                    src, dst = stack[i], stack[i + 1]
                    if isinstance(src, bytes):
                        m[(len(src), int.from_bytes(src, "big"))] = _u16(dst)
            elif t == "endbfrange":
                for i in range(0, len(stack) - 2, 3):
                    lo, hi, dst = stack[i:i + 3]
                    if not isinstance(lo, bytes) or not isinstance(hi, bytes):
                        continue
                    n, a, b = len(lo), int.from_bytes(lo, "big"), int.from_bytes(hi, "big")
                    if b - a > 65535:
                        continue
                    if isinstance(dst, list):
                        for j, dd in enumerate(dst):
                            m[(n, a + j)] = _u16(dd)
                    elif isinstance(dst, bytes) and dst:
                        # increment the last code unit (§9.10.3)
                        head, last = dst[:-2], int.from_bytes(dst[-2:], "big")
                        for j in range(b - a + 1):
                            m[(n, a + j)] = _u16(head + (last + j).to_bytes(2, "big"))
            elif t in ("endcidchar", "endcidrange"):
                pass  # code->CID mapping: CIDs treated as identity below
            stack = []
        else:
            stack.append(t)
    return m, sorted(lens)


def _u16(b):
    if isinstance(b, int):
        return chr(b)
    if not isinstance(b, bytes):
        return ""
    if len(b) % 2:
        b = b"\0" + b
    try:
        s = b.decode("utf-16-be", "replace")
    except Exception:
        return ""
    return "".join(_PUA_FIX.get(c, c) for c in s)


def truetype_names(data):
    """(family, style) from an embedded TrueType/OpenType font's 'name' table, e.g.
    ('Aptos Narrow', 'Bold'); None if there is none. Windows (UTF-16) names preferred."""
    import struct
    try:
        n = struct.unpack(">H", data[4:6])[0]
        tables = {data[12 + 16 * i:16 + 16 * i]: struct.unpack(">II", data[20 + 16 * i:28 + 16 * i])
                  for i in range(n)}
        off, length = tables[b"name"]
        t = data[off:off + length]
        count, strings = struct.unpack(">HH", t[2:6])
        found = {}
        for i in range(count):
            pid, _, _, nid, ln, o = struct.unpack(">HHHHHH", t[6 + 12 * i:18 + 12 * i])
            if nid in (1, 2, 16, 17) and pid in (0, 1, 3):
                raw = t[strings + o:strings + o + ln]
                text = raw.decode("utf-16-be", "replace") if pid in (0, 3) else raw.decode("latin-1")
                if nid not in found or pid == 3:
                    found[nid] = text.strip()
    except (KeyError, struct.error, ValueError):
        return None
    family = found.get(16) or found.get(1)
    return (family, found.get(17) or found.get(2) or "") if family else None


def truetype_unicode(data):
    """glyph id -> unicode from an embedded TrueType font's 'cmap' table (formats 4 and 12)."""
    import struct
    try:
        n = struct.unpack(">H", data[4:6])[0]
        tables = {data[12 + 16 * i:16 + 16 * i]: struct.unpack(">II", data[20 + 16 * i:28 + 16 * i])
                  for i in range(n)}
        off = tables[b"cmap"][0]
        nsub = struct.unpack(">H", data[off + 2:off + 4])[0]
        subs = [struct.unpack(">HHI", data[off + 4 + 8 * i:off + 12 + 8 * i]) for i in range(nsub)]
    except (KeyError, struct.error):
        return {}
    subs.sort(key=lambda s: {(3, 10): 0, (3, 1): 1, (0, 4): 2, (0, 3): 3}.get(s[:2], 9))
    for plat, enc, so in subs:
        if (plat, enc) not in ((3, 10), (3, 1), (0, 4), (0, 3)):
            continue
        p = off + so
        fmt = struct.unpack(">H", data[p:p + 2])[0]
        out = {}
        if fmt == 4:
            seg2 = struct.unpack(">H", data[p + 6:p + 8])[0]
            ends = struct.unpack(">%dH" % (seg2 // 2), data[p + 14:p + 14 + seg2])
            starts = struct.unpack(">%dH" % (seg2 // 2), data[p + 16 + seg2:p + 16 + 2 * seg2])
            deltas = struct.unpack(">%dh" % (seg2 // 2), data[p + 16 + 2 * seg2:p + 16 + 3 * seg2])
            ro_pos = p + 16 + 3 * seg2
            ranges = struct.unpack(">%dH" % (seg2 // 2), data[ro_pos:ro_pos + seg2])
            for i, (st, en) in enumerate(zip(starts, ends)):
                for ch in range(st, min(en, 0xFFFE) + 1):
                    if ranges[i]:
                        gp = ro_pos + 2 * i + ranges[i] + 2 * (ch - st)
                        g = struct.unpack(">H", data[gp:gp + 2])[0] if gp + 2 <= len(data) else 0
                        g = (g + deltas[i]) & 0xFFFF if g else 0
                    else:
                        g = (ch + deltas[i]) & 0xFFFF
                    if g and g not in out:
                        out[g] = chr(ch)
        elif fmt == 12:
            ngroups = struct.unpack(">I", data[p + 12:p + 16])[0]
            for i in range(ngroups):
                st, en, g0 = struct.unpack(">III", data[p + 16 + 12 * i:p + 28 + 12 * i])
                for ch in range(st, min(en, st + 65535) + 1):
                    out.setdefault(g0 + ch - st, chr(ch))
        if out:
            return out
    return {}


_STYLE_WORDS = re.compile(r"(?i)(bold|italic|oblique|black|heavy|light|medium|semibold|demibold|"
                          r"regular|roman|book|condensed|narrow|it|bd|bi|mt|ps)$")


# TeX fonts code the style in letters instead of words: CMBX10 is Computer Modern bold extended,
# SFRM1095 an EC (cm-super) roman, LMRoman10-Bold Latin Modern. Word has none of them; Latin Modern
# is their maintained successor, so they all map to its three families.
_TEX_FONT = re.compile(r"^(CM[A-Z]*\d|CMU[A-Z]|(SF|EC|TC)[A-Z]{2}\d|LM(ROMAN|SANS|MONO|MATH))")
_TEX_SANS = re.compile(r"^(CMSS|CMUSANS|SFSS|SFSX|SFSI|ECSS|ECSX|ECSI|LMSANS)")
_TEX_MONO = re.compile(r"^(CMTT|CMITT|CMSLTT|CMTCSC|CMUTYPEWRITER|SFTT|SFIT|SFST|ECTT|ECIT|ECST|LMMONO)")
_TEX_BOLD = re.compile(r"^(CMBX|CMB\d|CMSSBX|CMMIB|CMBSY|SFBX|SFBI|SFSX|ECBX|ECBI|ECSX)")


def tex_font(base):
    """TeX font name -> (Latin Modern family, bold), or None for other fonts."""
    name = re.sub(r"^[A-Z]{6}\+", "", base or "").upper()
    if not _TEX_FONT.match(name):
        return None
    family = ("Latin Modern Sans" if _TEX_SANS.match(name) else
              "Latin Modern Mono" if _TEX_MONO.match(name) else "Latin Modern Roman")
    return family, bool(_TEX_BOLD.match(name))


# fonts drawn to the exact widths of the Microsoft core fonts: naming the core font keeps the
# PDF's line breaks and works on every machine with Word
_METRIC_TWINS = {"Liberation Serif": "Times New Roman", "Liberation Sans": "Arial", "Liberation Mono": "Courier New",
                 "Liberation Sans Narrow": "Arial Narrow", "Tinos": "Times New Roman", "Arimo": "Arial",
                 "Cousine": "Courier New",
                 # the PDF standard-14 fonts, which Windows only has under these names
                 "Times": "Times New Roman", "Helvetica": "Arial", "Courier": "Courier New"}


def clean_family(base):
    tex = tex_font(base)
    if tex:
        return tex[0]
    family = _clean_family(base)
    return _METRIC_TWINS.get(family, family)


def _clean_family(base):
    name = re.sub(r"^[A-Z]{6}\+", "", base or "")
    name = re.split(r"[,\-]", name)[0]
    for _ in range(3):
        name2 = re.sub(r"(?i)(PSMT|MT|PS)$", "", name)
        if name2 == name:
            break
        name = name2
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    return name.strip() or "Calibri"


_PLACEHOLDER = re.compile(r"(?i)(cidfont\+)?(f|t|tt|font)?_?\d*")


class Font:
    def __init__(self, doc, fdict):
        self.doc = doc
        r = lambda k, d=None: doc.r(fdict, k, d)
        self.subtype = r("Subtype", "Type1")
        base = r("BaseFont", "") or ""
        desc_font = None
        if self.subtype == "Type0":
            dfs = r("DescendantFonts", [])
            desc_font = doc.resolve(dfs[0]) if dfs else {}
            base = base or doc.r(desc_font, "BaseFont", "")
        self.basefont = str(base)
        fd = doc.r(desc_font if desc_font is not None else fdict, "FontDescriptor", {}) or {}
        self.family = clean_family(self.basefont)
        lower = self.basefont.lower()
        if _PLACEHOLDER.fullmatch(re.sub(r"^[A-Z]{6}\+", "", self.basefont)):
            # a made-up name ('CIDFont+F2', 'F4'): the embedded font file still knows its real one
            ff = doc.r(fd, "FontFile2") or doc.r(fd, "FontFile3")
            names = truetype_names(doc.stream_data(ff)) if isinstance(ff, Stream) else None
            if names:
                self.family = clean_family(names[0].replace(" ", ""))
                # the style name is localised in some fonts ("Gras", "Fett", "Negrita", "Kursiv"...)
                style = names[1].lower()
                for words, en in ((("gras", "fett", "negrita", "grassetto", "negrito", "vet", "pogrubiony",
                                    "tučné", "félkövér", "lihavoitu", "fed", "halvfet"), "bold"),
                                  (("italique", "kursiv", "cursiva", "corsivo", "itálico", "cursief", "kursywa",
                                    "dőlt"), "italic")):
                    if any(w in style.split() for w in words):
                        style += " " + en
                lower = (names[0] + " " + style).lower()
        flags = doc.r(fd, "Flags", 0) or 0
        weight = doc.r(fd, "FontWeight", 400) or 400
        self.bold = (any(w in lower for w in ("bold", "black", "heavy", "semibold", "demi"))
                     or weight >= 600 or bool(flags & (1 << 18)) or bool((tex_font(self.basefont) or (0, 0))[1]))
        self.italic = ("italic" in lower or "oblique" in lower or bool(flags & (1 << 6))
                       or abs(float(doc.r(fd, "ItalicAngle", 0) or 0)) > 0.5)
        self.symbolic = bool(flags & 4) and not (flags & 32)
        self.vertical = False
        self.matrix_scale = 0.001
        if self.subtype == "Type3":
            fm = r("FontMatrix", [0.001, 0, 0, 0.001, 0, 0])
            self.matrix_scale = float(fm[0]) if fm else 0.001

        tu = r("ToUnicode")
        self.tounicode, self.code_lens = parse_cmap(doc.stream_data(tu)) if isinstance(tu, Stream) else ({}, [])

        if self.subtype == "Type0":
            enc = r("Encoding", "Identity-H")
            self.cid = True
            self.vertical = isinstance(enc, str) and enc.endswith("-V")
            if isinstance(enc, Stream):
                _, lens = parse_cmap(doc.stream_data(enc))
                self.code_lens = lens or self.code_lens
            if not self.code_lens:
                self.code_lens = [2]
            vals = list(self.tounicode.values())
            if not vals or sum(1 for v in vals if not v.strip()) > 0.8 * len(vals):
                # missing or junk ToUnicode (all blanks, typical of converted metafiles):
                # recover the text from the embedded TrueType font's own cmap
                ff = doc.r(fd, "FontFile2")
                if isinstance(ff, Stream):
                    g2u = truetype_unicode(doc.stream_data(ff))
                    cmap = doc.r(desc_font, "CIDToGIDMap", "Identity")
                    if isinstance(cmap, Stream):
                        raw = doc.stream_data(cmap)
                        cid2gid = {i // 2: int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw) - 1, 2)}
                    else:
                        cid2gid = None
                    if g2u:
                        self.tounicode = {}
                        for cid in range(0, 65536):
                            g = cid2gid.get(cid) if cid2gid is not None else cid
                            if g in g2u:
                                self.tounicode[(2, cid)] = g2u[g]
            self.dw = doc.r(desc_font, "DW", 1000) or 1000
            self.widths = {}
            w = doc.r(desc_font, "W", []) or []
            w = [doc.resolve(x) for x in w]
            i = 0
            while i < len(w) - 1:
                first = w[i]
                if isinstance(w[i + 1], list):
                    for j, val in enumerate(w[i + 1]):
                        self.widths[first + j] = doc.resolve(val)
                    i += 2
                elif i + 2 < len(w):
                    for c in range(w[i], min(w[i + 1], w[i] + 65535) + 1):
                        self.widths[c] = w[i + 2]
                    i += 3
                else:
                    break
            self.encoding = None
        else:
            self.cid = False
            self.code_lens = [1]
            enc = r("Encoding")
            base_name, diffs = None, []
            if isinstance(enc, str):
                base_name = enc
            elif isinstance(enc, dict):
                base_name = doc.r(enc, "BaseEncoding")
                diffs = doc.r(enc, "Differences", []) or []
            if base_name is None and not self.symbolic and self.subtype == "TrueType":
                base_name = "WinAnsiEncoding"
            self.encoding = _base_table(base_name)
            code = 0
            for d in diffs:
                d = doc.resolve(d)
                if isinstance(d, int):
                    code = d
                elif isinstance(d, str):
                    u = glyph_to_unicode(d)
                    if u or code not in self.encoding:
                        self.encoding[code] = u
                    code += 1
            fc = r("FirstChar", 0) or 0
            ws = r("Widths", []) or []
            self.widths = {fc + i: float(doc.resolve(x) or 0) for i, x in enumerate(ws)}
            mono = "courier" in lower
            self.dw = doc.r(fd, "MissingWidth", 0) or (600 if mono else 500)
            if not ws:
                self.dw = 600 if mono else 500

    def decode(self, s):
        """bytes -> list of (unicode, width_in_text_space_per_unit_size, is_single_byte_space)."""
        out = []
        i, n = 0, len(s)
        lens = self.code_lens
        while i < n:
            if len(lens) == 1:
                k = lens[0]
            else:  # variable-length codes: pick the shortest length that has a mapping
                k = next((L for L in lens if (L, int.from_bytes(s[i:i + L], "big")) in self.tounicode), lens[-1])
            chunk = s[i:i + k]
            i += k
            code = int.from_bytes(chunk, "big")
            u = self.tounicode.get((k, code))
            if u is None:
                if self.cid:
                    u = ""  # ponytail: no ToUnicode for a CID font -> glyph is unrecoverable
                else:
                    u = self.encoding.get(code, "")
                    u = _PUA_FIX.get(u, u)
            w = self.widths.get(code, self.dw)
            out.append((u, (w or 0) * self.matrix_scale, k == 1 and code == 32))
        return out
