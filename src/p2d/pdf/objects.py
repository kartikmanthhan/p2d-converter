"""PDF object types (PDF32000-2008 §7.3) and the parser's error type."""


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
    __slots__ = ("dict", "raw", "_decoded", "_image")

    def __init__(self, d, raw):
        self.dict, self.raw, self._decoded, self._image = d, raw, None, None

    def get(self, k, default=None):
        return self.dict.get(k, default)

    def __repr__(self):
        return f"Stream({self.dict!r}, {len(self.raw)} bytes)"


class PDFError(Exception):
    pass
