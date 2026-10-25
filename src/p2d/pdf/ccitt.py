"""CCITTFaxDecode (ITU-T T.4 / T.6): Group 3 1-D, Group 3 2-D and Group 4 -> packed 1-bit rows.

Output follows the PDF convention: with BlackIs1 false a 0 bit is black, so the rows can be
used directly as a 1-bit DeviceGray image.
"""

# terminating codes 0..63, then make-up codes 64..1728 in steps of 64
_WHITE = (
    "00110101 000111 0111 1000 1011 1100 1110 1111 10011 10100 00111 01000 001000 000011 110100 110101 "
    "101010 101011 0100111 0001100 0001000 0010111 0000011 0000100 0101000 0101011 0010011 0100100 0011000 "
    "00000010 00000011 00011010 00011011 00010010 00010011 00010100 00010101 00010110 00010111 00101000 "
    "00101001 00101010 00101011 00101100 00101101 00000100 00000101 00001010 00001011 01010010 01010011 "
    "01010100 01010101 00100100 00100101 01011000 01011001 01011010 01011011 01001010 01001011 00110010 "
    "00110011 00110100 "
    "11011 10010 010111 0110111 00110110 00110111 01100100 01100101 01101000 01100111 011001100 011001101 "
    "011010010 011010011 011010100 011010101 011010110 011010111 011011000 011011001 011011010 011011011 "
    "010011000 010011001 010011010 011000 010011011").split()
_BLACK = (
    "0000110111 010 11 10 011 0011 0010 00011 000101 000100 0000100 0000101 0000111 00000100 00000111 "
    "000011000 0000010111 0000011000 0000001000 00001100111 00001101000 00001101100 00000110111 00000101000 "
    "00000010111 00000011000 000011001010 000011001011 000011001100 000011001101 000001101000 000001101001 "
    "000001101010 000001101011 000011010010 000011010011 000011010100 000011010101 000011010110 000011010111 "
    "000001101100 000001101101 000011011010 000011011011 000001010100 000001010101 000001010110 000001010111 "
    "000001100100 000001100101 000001010010 000001010011 000000100100 000000110111 000000111000 000000100111 "
    "000000101000 000001011000 000001011001 000000101011 000000101100 000001011010 000001100110 000001100111 "
    "0000001111 000011001000 000011001001 000001011011 000000110011 000000110100 000000110101 0000001101100 "
    "0000001101101 0000001001010 0000001001011 0000001001100 0000001001101 0000001110010 0000001110011 "
    "0000001110100 0000001110101 0000001110110 0000001110111 0000001010010 0000001010011 0000001010100 "
    "0000001010101 0000001011010 0000001011011 0000001100100 0000001100101").split()
# make-up codes 1792..2560 shared by both colours
_EXTENDED = ("00000001000 00000001100 00000001101 000000010010 000000010011 000000010100 000000010101 "
             "000000010110 000000010111 000000011100 000000011101 000000011110 000000011111").split()
# 2-D modes: pass, horizontal, vertical a1 - b1 = -3..3
_MODES = {"0001": "P", "001": "H", "1": 0, "011": 1, "000011": 2, "0000011": 3, "010": -1, "000010": -2,
          "0000010": -3}

_BITS = 13


def _table(codes):
    """{code bits: value} -> list indexed by the next 13 bits, of (length, value)."""
    t = [None] * (1 << _BITS)
    for bits, value in codes.items():
        n = len(bits)
        base = int(bits, 2) << (_BITS - n)
        for i in range(1 << (_BITS - n)):
            t[base + i] = (n, value)
    return t


def _runs(terminating):
    codes = {c: i for i, c in enumerate(terminating[:64])}
    codes.update({c: 64 * (i + 1) for i, c in enumerate(terminating[64:])})
    codes.update({c: 1792 + 64 * i for i, c in enumerate(_EXTENDED)})
    return _table(codes)


_WHITE_T, _BLACK_T, _MODE_T = _runs(_WHITE), _runs(_BLACK), _table(_MODES)


class _Bits:
    def __init__(self, data):
        self.data = bytes(data) + b"\0\0\0\0"
        self.end = len(data) * 8
        self.pos = 0

    def peek(self, n=_BITS):
        p = self.pos
        chunk = int.from_bytes(self.data[p >> 3:(p >> 3) + 3], "big")
        return (chunk >> (24 - (p & 7) - n)) & ((1 << n) - 1)

    def code(self, table):
        hit = table[self.peek()]
        if hit is None:
            raise ValueError("bad CCITT code")
        self.pos += hit[0]
        return hit[1]

    def run(self, table):
        total = 0
        while True:
            n = self.code(table)
            total += n
            if n < 64:
                return total

    def align(self):
        self.pos = (self.pos + 7) & ~7

    def eol(self):
        """Skip zero fill and an end-of-line code (eleven 0s then a 1); True if one was there."""
        p = self.pos
        while self.pos < self.end and self.peek(1) == 0:
            self.pos += 1
        if self.pos - p >= 11 and self.pos < self.end:
            self.pos += 1
            return True
        self.pos = p
        return False


def _row_1d(bits, columns):
    changes, a0, color = [], 0, 0
    while a0 < columns:
        a0 += bits.run(_BLACK_T if color else _WHITE_T)
        changes.append(min(a0, columns))
        color ^= 1
    return changes


def _row_2d(bits, ref, columns):
    ref = ref + [columns, columns, columns]
    changes, a0, color, i = [], -1, 0, 0
    while a0 < columns:
        # b1: first change on the reference line right of a0 that turns to the opposite colour
        i = max(i - 2, 0)
        while ref[i] <= a0 or (i & 1) != color:
            i += 1
        b1, b2 = ref[i], ref[i + 1]
        mode = bits.code(_MODE_T)
        if mode == "P":
            a0 = b2
        elif mode == "H":
            start = max(a0, 0)
            a1 = start + bits.run(_BLACK_T if color else _WHITE_T)
            a2 = a1 + bits.run(_WHITE_T if color else _BLACK_T)
            changes += [min(a1, columns), min(a2, columns)]
            a0 = a2
        else:
            a1 = min(max(b1 + mode, a0, 0), columns)
            changes.append(a1)
            a0, color = a1, color ^ 1
    return changes


def _pack(changes, columns, black_is_1):
    """Change positions (colour flips, starting white) -> one packed row."""
    white, black = ("0", "1") if black_is_1 else ("1", "0")
    parts, pos, color = [], 0, 0
    for c in changes:
        if c > pos:
            parts.append((black if color else white) * (c - pos))
            pos = c
        color ^= 1
    if pos < columns:
        parts.append((black if color else white) * (columns - pos))
    pad = -columns % 8
    return int("".join(parts) + "0" * pad, 2).to_bytes((columns + pad) // 8, "big")


def ccitt_decode(data, parms, rows):
    """Decode CCITT fax data into `rows` rows of packed bits (missing rows come out white)."""
    p = parms if isinstance(parms, dict) else {}
    k = int(p.get("K", 0) or 0)
    columns = int(p.get("Columns", 1728) or 1728)
    rows = int(p.get("Rows", 0) or 0) or rows
    align = bool(p.get("EncodedByteAlign", False))
    black_is_1 = bool(p.get("BlackIs1", False))
    bits = _Bits(data)
    out, ref = [], []
    try:
        while len(out) < rows and bits.pos < bits.end:
            if align:
                bits.align()
            two_d = k < 0
            if bits.eol():
                if k < 0 and bits.eol():
                    break  # end of block
                if k > 0:
                    two_d = bits.peek(1) == 0
                    bits.pos += 1
            elif k > 0:
                two_d = bits.peek(1) == 0
                bits.pos += 1
            ref = _row_2d(bits, ref, columns) if two_d else _row_1d(bits, columns)
            out.append(_pack(ref, columns, black_is_1))
    except (ValueError, IndexError):
        pass  # ponytail: damaged data, keep the rows decoded so far
    blank = _pack([], columns, black_is_1)
    return b"".join(out[:rows]) + blank * (rows - len(out))
