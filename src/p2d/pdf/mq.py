"""MQ arithmetic decoder (ITU-T T.88 Annex E; JPEG 2000 uses the same coder, T.800 Annex C).

A set of contexts is a bytearray with one byte per context: (state index << 1) | MPS, all 0
at the start. JBIG2 also needs the integer decoders of T.88 Annex A, which live here too.
"""

# Qe value, next state after MPS, next state after LPS, MPS switch (T.88 Table E.1)
_STATES = (
    (0x5601, 1, 1, 1), (0x3401, 2, 6, 0), (0x1801, 3, 9, 0), (0x0AC1, 4, 12, 0), (0x0521, 5, 29, 0),
    (0x0221, 38, 33, 0), (0x5601, 7, 6, 1), (0x5401, 8, 14, 0), (0x4801, 9, 14, 0), (0x3801, 10, 14, 0),
    (0x3001, 11, 17, 0), (0x2401, 12, 18, 0), (0x1C01, 13, 20, 0), (0x1601, 29, 21, 0), (0x5601, 15, 14, 1),
    (0x5401, 16, 14, 0), (0x5101, 17, 15, 0), (0x4801, 18, 16, 0), (0x3801, 19, 17, 0), (0x3401, 20, 18, 0),
    (0x3001, 21, 19, 0), (0x2801, 22, 19, 0), (0x2401, 23, 20, 0), (0x2201, 24, 21, 0), (0x1C01, 25, 22, 0),
    (0x1801, 26, 23, 0), (0x1601, 27, 24, 0), (0x1401, 28, 25, 0), (0x1201, 29, 26, 0), (0x1101, 30, 27, 0),
    (0x0AC1, 31, 28, 0), (0x09C1, 32, 29, 0), (0x08A1, 33, 30, 0), (0x0521, 34, 31, 0), (0x0441, 35, 32, 0),
    (0x02A1, 36, 33, 0), (0x0221, 37, 34, 0), (0x0141, 38, 35, 0), (0x0111, 39, 36, 0), (0x0085, 40, 37, 0),
    (0x0049, 41, 38, 0), (0x0025, 42, 39, 0), (0x0015, 43, 40, 0), (0x0009, 44, 41, 0), (0x0005, 45, 42, 0),
    (0x0001, 45, 43, 0), (0x5601, 46, 46, 0))
QE = tuple(s[0] for s in _STATES)
# context byte after an MPS / an LPS decision, indexed by the context byte before it
AFTER_MPS = tuple(_STATES[cx >> 1][1] << 1 | cx & 1 for cx in range(94))
AFTER_LPS = tuple(_STATES[cx >> 1][2] << 1 | (cx & 1) ^ _STATES[cx >> 1][3] for cx in range(94))


class MQDecoder:
    """Decoder over data[start:end]; past the end it reads 1 bits, as the standard asks."""

    def __init__(self, data, start=0, end=None):
        self.data = bytes(data[start:end]) + b"\xff\xff"
        self.bp = 0
        self.c = self.data[0] << 16
        self._byte_in()
        self.c <<= 7
        self.ct -= 7
        self.a = 0x8000

    def _byte_in(self):
        d, bp = self.data, self.bp
        if d[bp] == 0xFF:
            if d[bp + 1] > 0x8F:  # a marker, or the end: feed 1s and stay put
                self.c += 0xFF00
                self.ct = 8
                return
            self.bp = bp + 1
            self.c += d[bp + 1] << 9
            self.ct = 7
        else:
            self.bp = bp + 1
            self.c += d[bp + 1] << 8
            self.ct = 8

    def decode(self, cx, i):
        """One decision in context cx[i]."""
        st = cx[i]
        qe = QE[st >> 1]
        a = self.a - qe
        c = self.c
        if (c >> 16) < qe:  # LPS interval, with conditional exchange
            if a < qe:
                d = st & 1
                cx[i] = AFTER_MPS[st]
            else:
                d = (st & 1) ^ 1
                cx[i] = AFTER_LPS[st]
            a = qe
        else:
            c -= qe << 16
            if a & 0x8000:
                self.a, self.c = a, c
                return st & 1
            if a < qe:
                d = (st & 1) ^ 1
                cx[i] = AFTER_LPS[st]
            else:
                d = st & 1
                cx[i] = AFTER_MPS[st]
        ct = self.ct
        while True:
            if ct == 0:
                self.c = c
                self._byte_in()
                c, ct = self.c, self.ct
            a <<= 1
            c = (c << 1) & 0xFFFFFFFF
            ct -= 1
            if a & 0x8000:
                break
        self.a, self.c, self.ct = a, c, ct
        return d

    def integer(self, cx):
        """IAx integer decoding (T.88 A.2) with a 512-byte context set; None is out-of-band."""
        decode = self.decode
        prev = 1

        def bits(n):
            nonlocal prev
            v = 0
            for _ in range(n):
                b = decode(cx, prev)
                prev = (prev << 1 | b) if prev < 256 else ((prev << 1 | b) & 511 | 256)
                v = v << 1 | b
            return v

        sign = bits(1)
        if not bits(1):
            v = bits(2)
        elif not bits(1):
            v = bits(4) + 4
        elif not bits(1):
            v = bits(6) + 20
        elif not bits(1):
            v = bits(8) + 84
        elif not bits(1):
            v = bits(12) + 340
        else:
            v = bits(32) + 4436
        if sign:
            return -v if v else None
        return v

    def iaid(self, cx, n):
        """IAID symbol-ID decoding (T.88 A.3): n bits, context set of 2 << n bytes."""
        prev = 1
        for _ in range(n):
            prev = prev << 1 | self.decode(cx, prev)
        return prev - (1 << n)
