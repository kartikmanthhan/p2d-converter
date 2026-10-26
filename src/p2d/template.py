"""Several PDFs of the same kind -> one Word template (docxtpl / Jinja2) + the values that differ.

Text every PDF shares stays as it is. Where the PDFs differ the template gets a Jinja
placeholder named after its label ("PR No.:" -> ``{{ PR_No }}``); a sentence that changes in
several places gets one placeholder per change, named after the words before it
(``Signed By {{ Approved_By_Signed_By }}``). A label that repeats (one column per approver) is
a list: ``{{ Approved_By[1].Signed_By }}``. Rows and paragraphs that only some PDFs have are
wrapped in ``{%tr if has_X %}`` / ``{%p if has_X %}`` blocks. Headers and footers are compared
too. In template.docx placeholders and tags are red + bold so they stand out (``mark=None``
keeps the original text style); render() always fills values in the original style.

    >>> from p2d import Template
    >>> t = Template.from_pdfs(["a.pdf", "b.pdf", "c.pdf"])
    >>> t.fields, t.flags            # placeholder names, has_... flags
    >>> t.contexts["a.pdf"]          # {"PR_No": "10080609", "Approved_By": [...], "has_State_Reasons": True}
    >>> t.save("out_dir")            # template.docx, values.csv, contexts.json
    >>> t.render(t.contexts["a.pdf"])   # filled .docx bytes (needs docxtpl)

Building the template is pure standard library; only ``render()`` needs docxtpl
(``pip install p2d-converter[template]``).

How it works: each PDF becomes the document model, flattened into units (top-level paragraphs
and single table rows -- rows, not tables, because page breaks split the same table at different
rows in different PDFs). Units are lined up across the PDFs by their label with difflib; within
each lined-up slot, runs of words common to every PDF stay fixed and each differing stretch
between them becomes a placeholder.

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

    def __init__(self, document: Document, fields: List[str], flags: List[str], contexts: Dict[str, dict],
                 marked=()):
        self.document = document   # the template as a document model
        self.fields = fields       # placeholder names (a list for a repeated label), in document order
        self.flags = flags         # has_... names guarding the optional parts
        self.contexts = contexts   # PDF name -> render context (every field and flag defined)
        self._marked = list(marked)   # (placeholder run, its text's own style) for render()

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

    def docx_bytes(self, marked: bool = True) -> bytes:
        """The template as .docx; marked=False writes the placeholders in their text's own style."""
        marks = [(r, r.fmt) for r, _ in self._marked]
        if not marked:
            for r, own in self._marked:
                r.fmt = own
        try:
            buf = io.BytesIO()
            DocxWriter(self.document).save(buf)
            return buf.getvalue()
        finally:
            for r, fmt in marks:
                r.fmt = fmt

    def save(self, out_dir) -> Path:
        """Write template.docx (to fill: values take the text's style), template_marked.docx (the
        same with placeholders and tags marked, to review), values.csv (one row per PDF) and
        contexts.json into `out_dir`."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "template.docx").write_bytes(self.docx_bytes(marked=False))
        if self._marked or self.flags:
            (out / "template_marked.docx").write_bytes(self.docx_bytes())
        names = self.fields + self.flags
        with open(out / "values.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, ["pdf"] + names)
            w.writeheader()
            w.writerows({"pdf": pdf, **{k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
                                        for k, v in ctx.items()}} for pdf, ctx in self.contexts.items())
        (out / "contexts.json").write_text(json.dumps(self.contexts, ensure_ascii=False, indent=2), encoding="utf-8")
        return out

    def render(self, context: dict, autoescape: bool = True) -> bytes:
        """Fill the template with `context` through docxtpl and return the .docx bytes."""
        try:
            from docxtpl import DocxTemplate
        except ImportError as e:   # optional: building templates needs nothing beyond the stdlib
            raise ImportError("Template.render needs docxtpl: pip install p2d-converter[template]") from e
        doc = DocxTemplate(io.BytesIO(self.docx_bytes(marked=False)))   # values in the text's own style
        doc.render(context, autoescape=autoescape)
        buf = io.BytesIO()
        doc.save(buf)
        return buf.getvalue()


class _Builder:
    """Lines the PDFs up and writes the template blocks (one use per build)."""

    def __init__(self, docs: List[Document], names: List[str], mark: Optional[str]):
        self.docs, self.names, self.mark = docs, names, mark
        self.flags = []
        self.values = [dict() for _ in docs]       # flags only; placeholder values live in self.uses
        self.flag_of = {}                          # set of PDFs having a part -> its flag
        self.uses = []                             # placeholder uses: dict(group, parts=[(sub, run, {pdf: value})])
        self.marked = []                           # (placeholder run, its text's own style)

    def _unique(self, name):
        base, k = name, 2
        while name in self.flags:
            name, k = "%s_%d" % (base, k), k + 1
        return name

    def _style(self, fmt):
        return fmt._replace(color=self.mark, bold=True) if self.mark else fmt

    # -- template pieces
    def _placeholder(self, texts, present, label, blocks):
        """Differing text -> one paragraph: the shared words fixed, one placeholder per stretch
        that differs. Named after `label`, else the fixed words before it (set when finishing)."""
        segs = _segments(texts)
        lead = segs[0][1] if segs[0][0] == "fixed" else ""
        by_lead = not _jinja_name(label) and bool(_jinja_name(lead))   # the group is named by the words it starts with
        group = _jinja_name(label) or _jinja_name(lead) or _jinja_name(self.prev_label)
        fmt = _fmt_of(blocks, self.out)
        src = next((b for b in blocks if isinstance(b, Para)), None)
        p = copy.copy(src) if src else Para([])
        p.runs, parts, before = [], [], ""
        for kind, v in segs:
            if kind == "fixed":
                p.runs.append(Run((" " if p.runs else "") + v + " ", fmt))
                before = v
                continue
            r = Run("", self._style(fmt))
            self.marked.append((r, fmt))
            # the words before name the part, unless they already name the group
            sub = "" if not before or (by_lead and not parts) else _jinja_name(" ".join(before.split()[-3:]))
            parts.append([sub, r, dict(zip(present, v))])
            p.runs.append(r)
            before = ""
        if p.runs and p.runs[-1].text.endswith(" "):
            p.runs[-1].text = p.runs[-1].text.rstrip()
        self.uses.append(dict(group=group, parts=parts))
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
    def _walk(self, unit_lists, out):
        """Units of each PDF -> template blocks (the lined-up parts, placeholders and if-blocks)."""
        base, slots = _align(unit_lists)
        self.out = out or self.docs[base]
        self.blocks, self.group, self.gtable = [], [], None
        self.prev_label = ""                       # a fixed "Label:" just before names the next placeholder
        for s in slots:
            present = [i for i, u in enumerate(s) if u]
            label_here = ""
            optional = len(present) < len(s)
            if optional and not any(any(s[i]["cells"]) for i in present):
                continue   # empty spacer that only some PDFs have
            # the PDF with the most cells carries the row, so no PDF's cells are dropped
            rep = s[max(present, key=lambda i: len(s[i]["cells"]))]
            if "para" in rep:
                texts = [s[i]["cells"][0] for i in present]
                if self._varies(texts) and not rep.get("live"):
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
                    if self._varies(texts) and not rep.get("live"):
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
        return base, self.blocks

    def _names(self):
        """Name the placeholders: a group used once is {{ Group }} / {{ Group_Sub }}; a group used
        several times (a label repeated per column or row) is a list, {{ Group[i] }} /
        {{ Group[i].Sub }}. Returns (field names, per-PDF values)."""
        n = 0
        for u in self.uses:   # unnamed: number them in document order
            if not u["group"]:
                n += 1
                u["group"] = "Field_%d" % n
        count = {}
        for u in self.uses:
            count[u["group"]] = count.get(u["group"], 0) + 1
        fields, values, seen = [], [dict() for _ in self.docs], {}
        for u in self.uses:
            g, parts = u["group"], u["parts"]
            subs = [sub or ("text" if count[g] > 1 else "") for sub, _, _ in parts]
            for k in range(len(subs)):   # two stretches after the same words: number the later ones
                if subs[k] in subs[:k]:
                    subs[k] = "%s_%d" % (subs[k] or "part", subs[:k].count(subs[k]) + 1)
            if count[g] == 1:
                for (sub, r, vals), sb in zip(parts, subs):
                    name = self._unique_field(g + ("_" + sb if sb else ""), fields)
                    fields.append(name)
                    r.text = "{{ %s }}" % name
                    for i in range(len(self.docs)):
                        values[i][name] = vals.get(i, "")
                continue
            k = seen.setdefault(g, [0])
            if k[0] == 0:
                fields.append(g)
                for i in range(len(self.docs)):
                    values[i][g] = []
            plain = all(not sub for uu in self.uses if uu["group"] == g for sub, _, _ in uu["parts"]) \
                and all(len(uu["parts"]) == 1 for uu in self.uses if uu["group"] == g)
            for (sub, r, vals), sb in zip(parts, subs):
                r.text = "{{ %s[%d]%s }}" % (g, k[0], "" if plain else "." + sb)
            for i in range(len(self.docs)):
                item = parts[0][2].get(i, "") if plain else {sb: vals.get(i, "") for (_, _, vals), sb in zip(parts, subs)}
                values[i][g].append(item)
            k[0] += 1
        for g in seen:   # every item of a list has every key, so no PDF hits an undefined one
            keys = []
            for i in range(len(self.docs)):
                for item in values[i][g]:
                    keys += [x for x in (item if isinstance(item, dict) else ()) if x not in keys]
            for i in range(len(self.docs)):
                values[i][g] = [{x: it.get(x, "") for x in keys} if isinstance(it, dict) else it for it in values[i][g]]
        return fields, values

    def _unique_field(self, name, fields):
        base, k = name, 2
        while name in fields or name in self.flags:
            name, k = "%s_%d" % (base, k), k + 1
        return name

    def build(self) -> Template:
        base, blocks = self._walk([_units(d.blocks) for d in self.docs], None)
        out = self.docs[base]                      # its sections/styles carry the template
        for b in blocks:   # one flowing section: the parts come from different PDFs and pages
            b.page0 = b.page1 = 0
            b.page_break = False
        out.blocks = blocks
        out.sections, out.page_section = out.sections[:1], [0]
        sec = out.sections[0]
        # headers and footers: compared across the PDFs like the body (page numbers stay live)
        for part in ("header", "footer", "first_header", "first_footer"):
            lists = [_units(getattr(d.sections[0], part) or [], hf=True) for d in self.docs]
            if any(lists) and getattr(sec, part) is not None:
                hb, hblocks = self._walk(lists, out)
                setattr(sec, part, hblocks)
        fields, values = self._names()
        names = fields + self.flags
        contexts = {pdf: {n: {**v, **f}.get(n, "") for n in names}
                    for pdf, v, f in zip(self.names, values, self.values)}
        return Template(out, fields, self.flags, contexts, self.marked)


def _segments(texts):
    """Texts of one slot -> [("fixed", words) | ("var", [each text's words there])]: runs of words
    every text shares, in order, stay fixed; each stretch between them varies. A shared run in the
    middle must be two words or more (or a "Label:"), so a stray "of" or "the" does not split a
    value. A text seen in only one PDF keeps only its "Label:" fixed."""
    if len(texts) == 1:
        pre, mids, suf = _split(texts)
        return ([("fixed", pre)] if pre else []) + [("var", mids)]
    words = [t.split() for t in texts]
    maps = []
    common = set(range(len(words[0])))
    for w in words[1:]:
        m = {}
        for a, b, size in difflib.SequenceMatcher(None, words[0], w, autojunk=False).get_matching_blocks():
            for k in range(size):
                m[a + k] = b + k
        maps.append(m)
        common &= set(m)
    runs = []   # runs of shared words, consecutive in every text
    for a in sorted(common):
        if runs and a == runs[-1][-1] + 1 and all(m[a] == m[runs[-1][-1]] + 1 for m in maps):
            runs[-1].append(a)
        else:
            runs.append([a])
    n0 = len(words[0])
    runs = [r for r in runs if r[0] == 0 or r[-1] == n0 - 1 or len(r) >= 2 or words[0][r[-1]].endswith(":")]
    segs, at = [], [0] * len(words)   # where each text's next unconsumed word is
    for r in runs:
        starts = [r[0]] + [m[r[0]] for m in maps]
        mids = [" ".join(w[a:b]) for w, a, b in zip(words, at, starts)]
        if any(mids):
            segs.append(("var", mids))
        segs.append(("fixed", " ".join(words[0][r[0]:r[-1] + 1])))
        at = [r[-1] + 1] + [m[r[-1]] + 1 for m in maps]
    mids = [" ".join(w[a:]) for w, a in zip(words, at)]
    if any(mids):
        segs.append(("var", mids))
    if not any(k == "var" for k, _ in segs):   # same words, only spacing differs
        segs.append(("var", [""] * len(texts)))
    return segs


# -- lining the PDFs up

def _text(blocks, hf=False):
    out = []
    for b in blocks:
        if isinstance(b, Para):
            out.append("".join("#" if r.kind == "field" else r.text for r in b.runs) if hf else b.text())
        elif isinstance(b, Table):
            out += [_text(c.blocks, hf) for r in b.rows for c in r]
    return " ".join(out)


def _live(blocks):
    """Holds a field (a page number) that a placeholder would turn into fixed text."""
    return any(r.kind == "field" for b in blocks if isinstance(b, Para) for r in b.runs) or \
        any(_live(c.blocks) for b in blocks if isinstance(b, Table) for r in b.rows for c in r)


def _norm(s):
    return " ".join(s.split())


def _key(s):
    return re.sub(r"\d+", "#", _norm(s).lower())


def _lead(s):
    """Alignment text for a row or paragraph: its "Label:", else its first 2 words."""
    m = LABEL.match(s)
    return m.group() if m else " ".join(s.split()[:2])


def _units(blocks, hf=False):
    """Top-level paragraphs and individual table rows, in reading order. hf: a header/footer,
    where page-number fields count as the same text in every PDF."""
    units = []
    for b in blocks:
        if isinstance(b, Table):
            for ri, row in enumerate(b.rows):
                cells = [_norm(_text(c.blocks, hf)) for c in row]
                prev = units[-1] if units else None
                # unlabelled row = more of the previous row's value (wrapped, or pushed onto the next page)
                if (ri == 0 or len(cells) == 2) and len(cells) > 1 and not cells[0] and prev \
                        and "row" in prev and len(prev["cells"]) == len(cells):
                    prev["cells"] = [_norm(a + " " + c) for a, c in zip(prev["cells"], cells)]
                    continue
                units.append(dict(table=b, ri=ri, row=row, cells=cells, key=_key(_lead(cells[0] or " ".join(cells))),
                                  live=hf and any(_live(c.blocks) for c in row)))
        elif isinstance(b, Para):
            t = _norm("".join("#" if hf and r.kind == "field" else r.text for r in b.runs) if hf else b.text())
            units.append(dict(para=b, cells=[t], key=_key(_lead(t)), live=hf and _live([b])))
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
