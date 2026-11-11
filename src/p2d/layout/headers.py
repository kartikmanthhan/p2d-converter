"""Header/footer helpers shared by both converters: page-number detection and filling
the section header/footer parts."""
import re

from ..model import Run

# "Page 3 of 10", "Sheet 3 of 10", "Pg. 3", "Seite 3 von 10", "Página 3 de 10", or a bare "3"
_PAGE_WORD = r"(?:page|sheet|pg\.?|seite|p[aá]gina)"
_PAGE_NO = re.compile(r"(?i)" + _PAGE_WORD + r"\s*(\d+)\s*(?:of|/|von|de|di)\s*(\d+)|" + _PAGE_WORD
                      + r"\s*(\d+)|^\W*(\d+)\W*$")


def fill_headers(conv, out, hf, npages, hf_blocks):
    info = out.hf_info
    for sec, (dflt, first, *even) in zip(out.sections, hf):
        sec_len = sec.end - sec.start + 1
        sec.header = hf_blocks(conv, info[dflt], "h", dflt, npages, sec_len)
        sec.footer = hf_blocks(conv, info[dflt], "f", dflt, npages, sec_len)
        if first is not None:
            sec.first_header = hf_blocks(conv, info[first], "h", first, npages, sec_len)
            sec.first_footer = hf_blocks(conv, info[first], "f", first, npages, sec_len)
        if even and even[0] is not None:   # Word's even-page header (Document.even_odd)
            sec.even_header = hf_blocks(conv, info[even[0]], "h", even[0], npages, sec_len)
            sec.even_footer = hf_blocks(conv, info[even[0]], "f", even[0], npages, sec_len)
    del out.hf_info


def _split_numbers(p, shown, total, total_kind):
    """'Page 3 of 40' -> text + PAGE / SECTIONPAGES|NUMPAGES field runs.
    A total that matches neither the document nor the section stays literal text."""
    new = []
    nums = {str(shown)} | ({str(total)} if total is not None and total_kind else set())
    pat = re.compile(r"(?<![\d.])(\d+)(?![\d.])")
    seen_page = False
    for r in p.runs:
        if r.kind != "t":
            new.append(r)
            continue
        pos = 0
        for m in pat.finditer(r.text):
            v = m.group()
            if v not in nums:
                continue
            if not seen_page and v == str(shown):
                kind = "PAGE"
                seen_page = True
            elif seen_page and total is not None and v == str(total) and total_kind:
                kind = total_kind
            else:
                continue
            if m.start() > pos:
                new.append(Run(r.text[pos:m.start()], r.fmt))
            new.append(Run(v, r.fmt, "field", kind))
            pos = m.end()
        if pos < len(r.text):
            new.append(Run(r.text[pos:], r.fmt))
    p.runs = new
