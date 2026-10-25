"""PDF tokenizer and object parser (PDF32000-2008 §7.2-7.3)."""
import re

from .objects import Name, Op, Ref

WS = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"
_REGULAR_END = set(WS + DELIM)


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
