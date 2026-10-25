"""Font names, glyph names and CMaps -> Unicode."""
from p2d.page.fonts import clean_family, parse_cmap, tex_font, truetype_names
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


def test_metric_twins_map_to_core_fonts():
    assert clean_family("ABCDEF+LiberationSerif-Bold") == "Times New Roman"
    assert clean_family("LiberationSans-Italic") == "Arial"
    assert clean_family("Arimo-Regular") == "Arial"


def test_truetype_names_from_name_table():
    import struct
    def rec(pid, nid, text):
        return pid, nid, text.encode("utf-16-be") if pid == 3 else text.encode("latin-1")
    recs = [rec(1, 1, "Mac Name"), rec(3, 1, "Aptos Narrow"), rec(3, 2, "Bold")]
    strings, entries = b"", b""
    for pid, nid, raw in recs:
        entries += struct.pack(">HHHHHH", pid, 0, 0, nid, len(raw), len(strings))
        strings += raw
    name = struct.pack(">HHH", 0, len(recs), 6 + len(entries)) + entries + strings
    font = struct.pack(">IHHHH", 0x10000, 1, 0, 0, 0) + b"name" + struct.pack(">III", 0, 28, len(name)) + name
    assert truetype_names(font) == ("Aptos Narrow", "Bold")
    assert truetype_names(b"not a font") is None
