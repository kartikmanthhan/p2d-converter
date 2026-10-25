"""Font names, glyph names and CMaps -> Unicode."""
from p2d.page.fonts import clean_family, parse_cmap, tex_font
from p2d.page.glyphs import glyph_to_unicode


def test_clean_family():
    assert clean_family("ABCDEF+TimesNewRomanPS-BoldMT") == "Times New Roman"
    assert clean_family("ArialMT") == "Arial"
    assert clean_family("Calibri,Bold") == "Calibri"


def test_glyph_names():
    assert glyph_to_unicode("eacute") == "é" and glyph_to_unicode("uni20AC") == "€"


def test_parse_cmap():
    cm, lens = parse_cmap(b"1 begincodespacerange <0000> <FFFF> endcodespacerange "
                          b"2 beginbfchar <0003> <0020> <0011> <F0B7> endbfchar "
                          b"1 beginbfrange <0024> <0026> <0041> endbfrange "
                          b"1 beginbfrange <0030> <0031> [<0078> <00660069>] endbfrange")
    assert lens == [2] and cm[(2, 3)] == " " and cm[(2, 0x11)] == "•"
    assert cm[(2, 0x26)] == "C" and cm[(2, 0x31)] == "fi"


def test_tex_fonts():
    assert tex_font("NGXXFJ+CMR10") == ("Latin Modern Roman", False)
    assert tex_font("KPSTBT+CMBX10") == ("Latin Modern Roman", True)
    assert tex_font("SFBX1200") == ("Latin Modern Roman", True)
    assert tex_font("CMTT10") == ("Latin Modern Mono", False)
    assert tex_font("LMSans10-Regular") == ("Latin Modern Sans", False)
    assert tex_font("ArialMT") is None and tex_font("SFProText-Regular") is None
    assert clean_family("NGXXFJ+CMBX10") == "Latin Modern Roman"
