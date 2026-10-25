"""Glyph names and single-byte encodings -> Unicode (PDF32000-2008 §9.6.6, Annex D)."""
import re

# Adobe Glyph List subset -- the names that actually show up in /Differences
# arrays of Latin documents. uniXXXX / uXXXX[XX] / single-letter names handled in code.
AGL = {
    "space": " ", "exclam": "!", "quotedbl": '"', "numbersign": "#", "dollar": "$", "percent": "%",
    "ampersand": "&", "quotesingle": "'", "parenleft": "(", "parenright": ")", "asterisk": "*",
    "plus": "+", "comma": ",", "hyphen": "-", "period": ".", "slash": "/", "zero": "0", "one": "1",
    "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
    "nine": "9", "colon": ":", "semicolon": ";", "less": "<", "equal": "=", "greater": ">",
    "question": "?", "at": "@", "bracketleft": "[", "backslash": "\\", "bracketright": "]",
    "asciicircum": "^", "underscore": "_", "grave": "`", "braceleft": "{", "bar": "|",
    "braceright": "}", "asciitilde": "~", "bullet": "•", "endash": "–", "emdash": "—",
    "quoteleft": "‘", "quoteright": "’", "quotedblleft": "“", "quotedblright": "”",
    "quotesinglbase": "‚", "quotedblbase": "„", "ellipsis": "…", "dagger": "†",
    "daggerdbl": "‡", "trademark": "™", "copyright": "©", "registered": "®",
    "degree": "°", "section": "§", "paragraph": "¶", "periodcentered": "·",
    "minus": "−", "multiply": "×", "divide": "÷", "plusminus": "±",
    "fi": "fi", "fl": "fl", "ff": "ff", "ffi": "ffi", "ffl": "ffl", "Euro": "€",
    "sterling": "£", "yen": "¥", "cent": "¢", "nbspace": " ",
    "nonbreakingspace": " ", "rupee": "₹", "middot": "·", "onehalf": "½",
    "onequarter": "¼", "threequarters": "¾", "mu": "µ", "germandbls": "ß",
    "dotlessi": "ı", "circumflex": "ˆ", "tilde": "˜", "perthousand": "‰",
    "guilsinglleft": "‹", "guilsinglright": "›", "guillemotleft": "«",
    "guillemotright": "»", "exclamdown": "¡", "questiondown": "¿",
    "arrowright": "→", "arrowleft": "←", "checkmark": "✓", "square": "■",
    "H22073": "□", "H18543": "▪", "H18551": "▫", "circle": "○",
}


# accented Latin-1 letters: Aacute, eacute, ... -> derive from unicodedata names
_ACCENTS = {"acute": "ACUTE", "grave": "GRAVE", "circumflex": "CIRCUMFLEX", "dieresis": "DIAERESIS",
            "tilde": "TILDE", "ring": "RING ABOVE", "cedilla": "CEDILLA", "caron": "CARON"}


def glyph_to_unicode(name):
    if name in AGL:
        return AGL[name]
    base = name.split(".")[0].split("_")[0]
    if base in AGL:
        return AGL[base]
    if len(base) == 1:
        return base
    m = re.fullmatch(r"uni([0-9A-Fa-f]{4})+", base)
    if m:
        h = base[3:]
        return "".join(chr(int(h[i:i + 4], 16)) for i in range(0, len(h), 4))
    m = re.fullmatch(r"u([0-9A-Fa-f]{4,6})", base)
    if m:
        return chr(int(m.group(1), 16))
    for suf, uname in _ACCENTS.items():
        if base.endswith(suf) and len(base) == len(suf) + 1:
            import unicodedata
            letter = base[0]
            case = "CAPITAL" if letter.isupper() else "SMALL"
            try:
                return unicodedata.lookup(f"LATIN {case} LETTER {letter.upper()} WITH {uname}")
            except KeyError:
                return letter
    if base in ("AE", "ae", "OE", "oe"):
        return {"AE": "Æ", "ae": "æ", "OE": "Œ", "oe": "œ"}[base]
    return ""


def _base_table(name):
    codec = {"WinAnsiEncoding": "cp1252", "MacRomanEncoding": "mac_roman",
             "PDFDocEncoding": "latin-1"}.get(name, "latin-1")
    t = {}
    for i in range(256):
        try:
            t[i] = bytes([i]).decode(codec)
        except UnicodeDecodeError:
            t[i] = ""
    if name == "StandardEncoding" or name is None:
        # StandardEncoding differs from latin-1 mainly in quotes (§D.2)
        t[0x27], t[0x60] = "’", "‘"
    return t


# Word & friends emit Symbol/Wingdings bullets as Private-Use codepoints
_PUA_FIX = {"": "•", "": "▪", "": "❖", "": "➢",
            "": "✓", "": "■", "": "□", "": "□",
            "": "→", "": "•", "": "-"}
