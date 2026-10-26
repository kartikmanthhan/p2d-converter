"""Several PDFs of the same kind -> one Word template (docxtpl / Jinja2) + the values that differ.

Text every PDF shares stays as it is. Where the PDFs differ the template gets a Jinja
placeholder named after its label ("PR No.:" -> ``{{ PR_No }}``). Rows and paragraphs that only
some PDFs have are wrapped in ``{%tr if has_X %}`` / ``{%p if has_X %}`` blocks. Placeholders and
tags are red + bold so they stand out (``mark=None`` keeps the original text style).

    >>> from p2d import Template
    >>> t = Template.from_pdfs(["a.pdf", "b.pdf", "c.pdf"])
    >>> t.fields, t.flags            # placeholder names, has_... flags
    >>> t.contexts["a.pdf"]          # {"PR_No": "10080609", ..., "has_State_Reasons": True}
    >>> t.save("out_dir")            # template.docx, values.csv, contexts.json
    >>> t.render(t.contexts["a.pdf"])   # filled .docx bytes (needs docxtpl)

Building the template is pure standard library; only ``render()`` needs docxtpl
(``pip install p2d-converter[template]``).

How it works: each PDF becomes the document model, flattened into units (top-level paragraphs
and single table rows -- rows, not tables, because page breaks split the same table at different
rows in different PDFs). Units are lined up across the PDFs by their label with difflib; within
each lined-up slot, words common to every PDF stay fixed and the differing middle becomes the
placeholder.

Command line:  python -m p2d.template out_dir a.pdf b.pdf [c.pdf ...]   (or: out_dir folder)
"""
import copy
import csv
import difflib
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Union

from .converter import build_document
from .docx import DocxWriter
from .model import Cell, Document, Para, Run, Table

PdfSource = Union[str, "os.PathLike[str]", bytes]
LABEL = re.compile(r"[^:]{1,60}:(?!\d)")   # "Label:" -- a colon before a digit is a time, not a label


class Template:
    """A docxtpl template built from several PDFs, plus each PDF's values."""

    def __init__(self, document: Document, fields: List[str], flags: List[str], contexts: Dict[str, dict]):
        self.document = document   # the template as a document model
        self.fields = fields       # placeholder names, in document order
        self.flags = flags         # has_... names guarding the optional parts
        self.contexts = contexts   # PDF name -> render context (every field and flag defined)

    @classmethod
    def from_pdfs(cls, pdfs: Iterable[PdfSource], mark: Optional[str] = "C00000") -> "Template":
        """Build from at least 2 PDFs (paths or bytes). `mark`: colour of placeholders/tags, or None."""
        named = []
        for i, p in enumerate(pdfs):
            if isinstance(p, (bytes, bytearray)):
                named.append(("pdf%d" % (i + 1), bytes(p)))
            else:
                named.append((Path(p).name, Path(p).read_bytes()))
        if len(named) < 2:
            raise ValueError("need at least 2 PDFs to tell fixed text from variable text")
        docs = [build_document(data) for _, data in named]
        return _Builder(docs, [n for n, _ in named], mark).build()

    def docx_bytes(self) -> bytes:
        buf = io.BytesIO()
        DocxWriter(self.document).save(buf)
        return buf.getvalue()

    def save(self, out_dir) -> Path:
        """Write template.docx, values.csv (one row per PDF) and contexts.json into `out_dir`."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "template.docx").write_bytes(self.docx_bytes())
        names = self.fields + self.flags
        with open(out / "values.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, ["pdf"] + names)
            w.writeheader()
            w.writerows({"pdf": pdf, **ctx} for pdf, ctx in self.contexts.items())
        (out / "contexts.json").write_text(json.dumps(self.contexts, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    def render(self, context: dict, autoescape: bool = True) -> bytes:
        """Fill the template with `context` through docxtpl and return the .docx bytes."""
        try:
            from docxtpl import DocxTemplate
        except ImportError as e:   # optional: building templates needs nothing beyond the stdlib
            raise ImportError("Template.render needs docxtpl: pip install p2d-converter[template]") from e
        doc = DocxTemplate(io.BytesIO(self.docx_bytes()))
        doc.render(context, autoescape=autoescape)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()


class _Builder:
    """Lines the PDFs up and writes the template blocks (one use per build)."""

    def __init__(self, docs: List[Document], names: List[str], mark: Optional[str]):
        self.docs, self.names, self.mark = docs, names, mark
        self.base, self.slots = _align([_units(d) for d in docs])
        self.out = docs[self.base]                 # its sections/styles carry the template
        self.fields, self.flags = [], []
        self.values = [dict() for _ in docs]
        self.flag_of = {}                          # set of PDFs having a part -> its flag
        self.blocks, self.group, self.gtable = [], [], None
        self.prev_label = ""                       # a fixed "Label:" just before names the next placeholder

    # -- naming
    def _unique(self, name):
        base, k = name, 2
        while name in self.fields or name in self.flags:
            name, k = "%s_%d" % (base, k), k + 1
        return name

    def _style(self, fmt):
        return fmt._replace(color=self.mark, bold=True) if self.mark else fmt

    # -- template pieces
    def _placeholder(self, texts, present, label, blocks):
        """Differing text -> one paragraph: fixed prefix, {{ name }}, fixed suffix.
        ponytail: one placeholder per cell; two separate changes in one sentence merge into one."""
        pre, mids, suf = _split(texts)
        name = self._unique(_jinja_name(label) or _jinja_name(pre) or _jinja_name(self.prev_label)
                            or "Field_%d" % (len(self.fields) + 1))
        self.fields.append(name)
        for i, m in zip(present, mids):
            self.values[i][name] = m
        fmt = _fmt_of(blocks, self.out)
        src = next((b for b in blocks if isinstance(b, Para)), None)
        p = copy.copy(src) if src else Para([])
        p.runs = ([Run(pre + " ", fmt)] if pre else []) + [Run("{{ %s }}" % name, self._style(fmt))]
        if suf:
            p.runs.append(Run(" " + suf, fmt))
        return [p]

    def _flag(self, present, label):
        key = frozenset(present)
        if key not in self.flag_of:
            stem = _jinja_name(label)
            stem = stem[2:] if stem.startswith("f_") else stem
            name = self._unique("has_" + (stem or "part_%d" % (len(self.flags) + 1)))
            self.flag_of[key] = name
            self.flags.append(name)
            for i in range(len(self.docs)):
                self.values[i][name] = i in key
        return self.flag_of[key]

    def _control(self, tag):
        """A paragraph holding only a docxtpl tag; docxtpl replaces its whole row/paragraph."""
        return Para([Run(tag, self._style(self.out.normal))])

    def _varies(self, texts):
        """Differs between PDFs, or (with 3+ PDFs) only one PDF has it and it is more than a label."""
        return len(set(texts)) > 1 or (len(texts) == 1 and len(self.docs) > 2 and bool(_split(texts)[1][0]))

    def _flush(self):
        """Consecutive rows from the same source table -> one table."""
        if self.group:
            src = self.gtable
            t = copy.copy(src)
            t.rows = [r for _, r in self.group]
            t.row_h = [src.row_h[ri] if ri is not None and ri < len(src.row_h) else 0 for ri, _ in self.group]
            t.header_rows = src.header_rows if self.group[0][0] == 0 else 0
            for k, (ri, row) in enumerate(self.group):
                if k == 0 or self.group[k - 1][0] is None:   # its "restart" row may not have come along
                    for c in row:
                        if c.vmerge == "continue":
                            c.vmerge = None
            self.blocks.append(t)
        self.group, self.gtable = [], None

    # -- the walk
    def build(self) -> Template:
        for s in self.slots:
            present = [i for i, u in enumerate(s) if u]
            label_here = ""
            optional = len(present) < len(s)
            if optional and not any(any(s[i]["cells"]) for i in present):
                continue   # empty spacer that only some PDFs have
            # the PDF with the most cells carries the row, so no PDF's cells are dropped
            rep = s[max(present, key=lambda i: len(s[i]["cells"]))]
            if "para" in rep:
                texts = [s[i]["cells"][0] for i in present]
                if self._varies(texts):
                    bl = self._placeholder(texts, present, "", [rep["para"]])
                else:
                    bl = [rep["para"]]
                    label_here = texts[0] if texts[0].endswith(":") else ""
                self._flush()
                if optional:   # ponytail: one if/endif per optional part, even when neighbours share the flag
                    f = self._flag(present, _lead(texts[0]))
                    bl = [self._control("{%%p if %s %%}" % f)] + bl + [self._control("{%p endif %}")]
                self.blocks += bl
            else:
                cells = []
                for ci, cell in enumerate(rep["row"]):
                    texts = [s[i]["cells"][ci] if ci < len(s[i]["cells"]) else "" for i in present]
                    c = copy.copy(cell)
                    if self._varies(texts):
                        label = _lead(rep["cells"][0]) if ci > 0 and rep["cells"][0] else ""
                        c.blocks = self._placeholder(texts, present, label, cell.blocks)
                    elif texts[0].endswith(":"):
                        label_here = texts[0]
                    cells.append(c)
                if rep["table"] is not self.gtable:
                    self._flush()
                    self.gtable = rep["table"]
                if optional:
                    f = self._flag(present, _lead(rep["cells"][0] or " ".join(rep["cells"])))
                    span = len(self.gtable.widths)
                    self.group.append((None, [Cell([self._control("{%%tr if %s %%}" % f)], span=span)]))
                    self.group.append((rep["ri"], cells))
                    self.group.append((None, [Cell([self._control("{%tr endif %}")], span=span)]))
                else:
                    self.group.append((rep["ri"], cells))
            self.prev_label = label_here
        self._flush()

        for b in self.blocks:   # one flowing section: the parts come from different PDFs and pages
            b.page0 = b.page1 = 0
            b.page_break = False
        out = self.out
        out.blocks = self.blocks
        out.sections, out.page_section = out.sections[:1], [0]
        names = self.fields + self.flags
        contexts = {pdf: {n: v.get(n, "") for n in names} for pdf, v in zip(self.names, self.values)}
        return Template(out, self.fields, self.flags, contexts)


# -- lining the PDFs up

def _text(blocks):
    out = []
    for b in blocks:
        if isinstance(b, Para):
            out.append(b.text())
        elif isinstance(b, Table):
            out += [_text(c.blocks) for r in b.rows for c in r]
    return " ".join(out)


def _norm(s):
    return " ".join(s.split())


def _key(s):
    return re.sub(r"\d+", "#", _norm(s).lower())


def _lead(s):
    """Alignment text for a row or paragraph: its "Label:", else its first 2 words."""
    m = LABEL.match(s)
    return m.group() if m else " ".join(s.split()[:2])


def _units(doc):
    """Top-level paragraphs and individual table rows, in reading order."""
    units = []
    for b in doc.blocks:
        if isinstance(b, Table):
            for ri, row in enumerate(b.rows):
                cells = [_norm(_text(c.blocks)) for c in row]
                prev = units[-1] if units else None
                # unlabelled row = more of the previous row's value (wrapped, or pushed onto the next page)
                if (ri == 0 or len(cells) == 2) and len(cells) > 1 and not cells[0] and prev \
                        and "row" in prev and len(prev["cells"]) == len(cells):
                    prev["cells"] = [_norm(a + " " + c) for a, c in zip(prev["cells"], cells)]
                    continue
                units.append(dict(table=b, ri=ri, row=row, cells=cells, key=_key(_lead(cells[0] or " ".join(cells)))))
        elif isinstance(b, Para):
            t = _norm(b.text())
            units.append(dict(para=b, cells=[t], key=_key(_lead(t))))
    return units


def _align(unit_lists):
    """-> (index of the base PDF, slots): one list per position, holding each PDF's unit there or None."""
    n = len(unit_lists)
    base = max(range(n), key=lambda i: len(unit_lists[i]))
    slots = [[None] * n for _ in unit_lists[base]]
    for s, u in zip(slots, unit_lists[base]):
        s[base] = u
    for j, units in enumerate(unit_lists):
        if j == base:
            continue
        keys = [next(u for u in s if u)["key"] for s in slots]
        sm = difflib.SequenceMatcher(None, keys, [u["key"] for u in units], autojunk=False)
        new = []
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                for s, u in zip(slots[i1:i2], units[j1:j2]):
                    s[j] = u
            new += slots[i1:i2]
            if op in ("insert", "replace"):
                for u in units[j1:j2]:
                    s = [None] * n
                    s[j] = u
                    new.append(s)
        slots = new
    # same label, different order in different PDFs: fold slots no PDF has in common
    # ponytail: O(slots^2), fine for forms of a few hundred rows
    keys = [next(u for u in s if u)["key"] for s in slots]
    for a in range(len(slots)):
        for b in range(a + 1, len(slots)):
            if slots[a] and slots[b] and keys[a] == keys[b] and not any(x and y for x, y in zip(slots[a], slots[b])):
                slots[a] = [x or y for x, y in zip(slots[a], slots[b])]
                slots[b] = None
    return base, [s for s in slots if s]


def _jinja_name(s):
    """Label -> Jinja variable name: "PR No.:" -> PR_No (no spaces or punctuation allowed)."""
    s = re.sub(r"\W+", "_", " ".join(s.split()[:6])).strip("_")
    return "f_" + s if s[:1].isdigit() else s


def _split(texts):
    """Common leading words, per-PDF middles, common trailing words. A text seen in only one
    PDF is not shared: only its "Label:" stays fixed."""
    if len(texts) == 1:
        m = LABEL.match(texts[0])
        pre = m.group() if m else ""
        return pre.strip(), [texts[0][len(pre):].strip()], ""
    words = [t.split() for t in texts]
    p = 0
    while all(len(w) > p for w in words) and len({w[p] for w in words}) == 1:
        p += 1
    q = 0
    while all(len(w) > p + q for w in words) and len({w[-1 - q] for w in words}) == 1:
        q += 1
    return (" ".join(words[0][:p]), [" ".join(w[p:len(w) - q]) for w in words],
            " ".join(words[0][len(words[0]) - q:]))


def _fmt_of(blocks, doc):
    for b in blocks:
        if isinstance(b, Para):
            for r in b.runs:
                if r.kind == "t" and r.fmt:
                    return r.fmt
    return doc.normal


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or argv[0] in ("-h", "--help"):
        print(__doc__.split("Command line:")[1].strip(), file=sys.stderr)
        return 2
    paths = []
    for a in argv[1:]:
        a = Path(a).expanduser()
        paths += sorted(a.glob("*.pdf")) if a.is_dir() else [a]
    try:
        t = Template.from_pdfs(paths)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    out = t.save(Path(argv[0]).expanduser())
    print("Wrote %s/template.docx (%d placeholders, %d optional-part flags), values.csv and contexts.json (%d PDFs)"
          % (out, len(t.fields), len(t.flags), len(t.contexts)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
