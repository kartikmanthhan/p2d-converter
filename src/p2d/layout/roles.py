"""Standard structure types (PDF32000-2008 §14.8.4) and how the tagged converter groups them."""

STANDARD = {
    "Document", "Part", "Art", "Sect", "Div", "BlockQuote", "Caption", "TOC", "TOCI", "Index",
    "NonStruct", "Private", "P", "H", "H1", "H2", "H3", "H4", "H5", "H6", "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD", "THead", "TBody", "TFoot", "Span", "Quote", "Note", "Reference",
    "BibEntry", "Code", "Link", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
    "Figure", "Formula", "Form", "Title", "Aside", "FENote", "Sub", "Em", "Strong",
}


PARA_TAGS = {"P", "H", "H1", "H2", "H3", "H4", "H5", "H6", "Caption", "TOCI", "Note", "BibEntry",
             "Formula", "Form", "Title", "FENote", "Code", "Quote"}


INLINE_TAGS = {"Span", "Link", "Reference", "Annot", "Ruby", "RB", "RT", "RP", "Warichu", "WT", "WP",
               "Sub", "Em", "Strong", "Lbl", "LBody"}
