"""PDF object layer: lexer and stream filters."""
import zlib

from p2d.pdf import Lexer, Ref, decode_filters
from p2d.pdf.filters import _ascii85, _runlength


def test_lexer_objects():
    o = Lexer(b"<< /A 1 0 R /B [1 2.5 (x\\)y) <414>] /C#20D true >>").obj()
    assert o["A"] == Ref(1) and o["B"] == [1, 2.5, b"x)y", b"A@"] and o["C D"] is True, o


def test_filters():
    assert _ascii85(b"87cURD]i,\"Ebo7~>") == b"Hello World"
    assert _runlength(b"\x02abc\xfdz\x80") == b"abczzzz"
    assert decode_filters(zlib.compress(b"hi"), "FlateDecode", None)[0] == b"hi"
