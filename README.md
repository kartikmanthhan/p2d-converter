# p2d-converter

Convert PDF files into editable Word documents (`.docx`) that keep the original structure:
headings, paragraphs, lists, tables, images, headers, footers and links.

The converter is written in pure Python using only the standard library. It reads the PDF
format directly, following the PDF 1.7 specification (ISO 32000-1), and writes the Word file
itself, so no other packages or external programs are needed.

## Installation

Requires Python 3.9 or newer, on Windows, macOS or Linux.

```bash
pip install p2d-converter
```

To install from a copy of the source code instead:

```bash
cd p2d-converter
pip install .
```

### Running it

From the command line:

```bash
p2d input.pdf                # writes input.docx next to the PDF
p2d input.pdf output.docx    # chooses the output file
python -m p2d input.pdf      # the same, without the p2d command on the PATH
```

`p2d --help` lists the options. The exit code is `0` on success, `1` when the PDF cannot be
read and `2` for wrong arguments or a missing file.

From Python:

```python
import p2d

p2d.convert("input.pdf")                   # returns the path of the .docx it wrote
p2d.convert("input.pdf", "output.docx")
docx_bytes = p2d.convert_bytes(pdf_bytes)  # entirely in memory
```

Both functions accept `progress=callback`, called as `callback(done, total)` after each page,
and raise `p2d.PDFError` for files that cannot be converted.

## Features

### Two conversion strategies

- **Tagged PDFs** (the accessible PDFs most word processors export) are converted from their
  logical structure: headings, paragraphs, lists, tables, figures and links are taken as the
  author defined them. Common export problems are corrected along the way, such as list
  items out of order or merged table cells without span information.
- **Untagged PDFs** (most reports, forms and generated documents) are rebuilt from the page
  layout: lines are grouped into paragraphs, headings, bullet lists and numbered lists are
  recognised, tables are reconstructed from their drawn grid lines or, without lines, from
  columns of text that line up, and repeated page content becomes headers and footers.

The right strategy is chosen automatically for every file.

### Text and formatting

- Fonts, sizes, bold, italic, underline, colour, superscript and subscript
- Alignment, indents, line spacing and spacing between paragraphs
- Tab stops for columns of text and right-aligned items, dot leaders in tables of contents
- Bullet and numbered lists with their indents; in untagged PDFs `1.`, `2)`, `(3)`, `a.`, `(b)`,
  `iv.` and `A)` labels become real Word numbering, restarting wherever the PDF's list restarts
- Sideways text: vertical text in a table cell keeps its direction, and a vertical line
  elsewhere (a margin note, a sidebar) becomes a vertical text box at its place
- Embedded and subset fonts identified by their real names, including bold and italic styles
  named in other languages ("Gras", "Fett", "Negrita" …); fonts with metric-compatible
  equivalents are mapped to them so the text keeps its width
- Lines separated by blank lines inside one paragraph (signature blocks, address blocks) stay
  apart, with pictures such as QR codes or signatures kept in their place between them
- Clickable web and e-mail links

### Tables

- Rows, columns and merged cells
- Borders as drawn in the PDF, including their colour and thickness; a line drawn only at a page
  break (where Word closed and reopened the table) is left out
- Row heights as drawn in the PDF, so rows keep their padding; labels centred beside taller
  values stay centred
- Cell shading, including empty cells, and the blank space between paragraphs inside a cell
- Wrapped cell text joined back into paragraphs
- Tables that run over several pages stay one table: a row split by the page break is joined
  again, and header rows repeated on each page become a repeating Word header row
- Row labels ("i.", "ii." …) that the PDF files with the next column's list stay in their own column
- Untagged PDFs: three or more lines of columns that line up become a borderless Word table

### Images and graphics

- JPEG and lossless images, in grey, RGB, CMYK and palette colour
- Transparency (soft masks, stencil masks and colour-key masks)
- Black-and-white fax-compressed scans (CCITT Group 3 and Group 4)
- Layered scans, where text, stamps and signatures sit on separate layers over a background
- Cropping, positioning and mirroring as on the page; rotation at any angle
- Shapes, callouts and text drawn over a picture, kept together with it
- Stand-alone lines and rules, and borders drawn around a whole page

### Pages

- Page size, orientation and margins, with a new section wherever they change
- Pages rotated in the PDF are converted the way they are displayed, and pages printed
  sideways (a landscape form across a portrait page) are turned upright as landscape pages
- Headers and footers, with live page numbers ("Page 3 of 10", "Sheet 3 of 10", "Seite 3 von 10" …)
  and the lines drawn under a letterhead or above a footer
- A page break wherever the PDF starts a new page
- Text placed outside the visible page (left behind by some PDF generators) is left out, unless it
  continues a line that starts on the page

## Templates from several PDFs (docxtpl / Jinja2)

Give it a few PDFs of the same kind (forms, approval notes, letters generated from one layout)
and it builds one Word template for [docxtpl](https://docxtpl.readthedocs.io/), the Jinja2
templating library for Word files:

- text that every PDF shares stays as it is;
- each place where the PDFs differ becomes a placeholder named after its label:
  `PR No.: 10080609` becomes `PR No.: {{ PR_No }}`;
- rows and paragraphs that only some PDFs have are wrapped in a condition, so they appear only
  when that part applies:

  ```
  {%tr if has_State_Reasons %}          <- a table row of its own, removed when rendering
  State Reasons:   {{ State_Reasons }}
  {%tr endif %}
  ```

  (`{%p if … %}` / `{%p endif %}` do the same for paragraphs outside tables).

Placeholders and tags are red and bold, so they are easy to spot when you look the template over;
the filled-in values take that style too. `mark=None` keeps the original text style instead.

### Install

```bash
pip install p2d-converter              # building templates: standard library only
pip install "p2d-converter[template]"  # adds docxtpl (and Jinja2) for filling them in
```

### Build a template

```python
from p2d import Template

t = Template.from_pdfs(["file1.pdf", "file2.pdf", "file3.pdf"])   # paths or PDF bytes, at least 2
t.fields             # ["File_No", "PR_No", "Value_Rs", ...]   the placeholders
t.flags              # ["has_State_Reasons", "has_For_SUPPLY", ...]   the optional parts
t.contexts["file1.pdf"]   # {"File_No": "PUR-MECHMNT-1007381", ..., "has_State_Reasons": True}
t.save("out_dir")    # out_dir/template.docx, values.csv (one row per PDF), contexts.json
```

or from the command line: `p2d-template out_dir file1.pdf file2.pdf file3.pdf` (a folder of
PDFs works too).

### Fill it in

With the built-in helper (it uses docxtpl underneath):

```python
docx_bytes = t.render({"File_No": "PUR-2025-001", "PR_No": "10090001", "has_State_Reasons": False})
open("filled.docx", "wb").write(docx_bytes)
```

Or with your own docxtpl / Jinja2 code, from the saved files -- `contexts.json` has one ready
context per sample PDF, and shows which keys a context needs:

```python
import io, json
import jinja2
from docxtpl import DocxTemplate

context = json.load(open("out_dir/contexts.json"))["file1.pdf"]
context["PR_No"] = "10090001"                 # change any value
doc = DocxTemplate("out_dir/template.docx")   # or DocxTemplate(io.BytesIO(template_bytes))
doc.render(context, jinja_env=jinja2.Environment(autoescape=True))  # or: doc.render(context, autoescape=True)
doc.save("filled.docx")
```

Every key must be present: a missing placeholder renders as empty text, and a missing `has_…`
flag counts as false (the optional part is left out).

### Tips

- **The more samples, the better.** A value that happens to be the same in every sample is taken
  for fixed text; 5 or more PDFs that differ in their values give a clean template.
- **Use samples of one layout.** PDFs from different forms have little text in common, so most
  of the template would become placeholders.
- **The template is an ordinary Word file.** Rename a placeholder, turn fixed text into a new
  `{{ placeholder }}`, or delete a condition in Word; keep each `{{ … }}` tag in one style so Word
  does not split it, and update your contexts to match.

## Limitations

- **Encrypted PDFs** cannot be converted; the converter stops with an error message.
- **Scanned documents** are converted as pictures. There is no text recognition (OCR), so the
  text in a scan is not editable.
- **JPEG 2000 and JBIG2 images** are left out. JPEG images keep no transparency.
- **Rotated content:** text at an angle other than a quarter turn stays horizontal, and a
  picture tilted at such an angle is shown whole (its crop is not applied).
- **Tables without drawn lines** (untagged PDFs) need three or more lines of columns in a row;
  each text line becomes one row, so a cell whose text wraps onto a second line adds a row.
- **Numbered lists** (untagged PDFs) are recognised one level deep; outline numbers such as
  `1.1` or `2.3.4` keep their numbers as text.
- **Hyphenation:** a word split by a hyphen at the end of a line keeps its hyphen once the lines
  are joined, because it cannot be told apart from a real hyphenated word.
- **Fonts:** fonts that are missing on the computer opening the document are replaced by Word,
  which can move line and page breaks. TeX documents use Latin Modern, which falls back to
  Times New Roman, Arial or Courier New when it is not installed.
- **Page flow:** each PDF page normally starts a new page in Word. After a page filled to its
  bottom edge the text flows on instead, so that a line Word needs extra room for is not left
  alone on a page.
- **Viewing in Word:** if pages appear without gaps and headers or footers seem to be missing,
  Word's "hide white space" view is on. Double-click the line between two pages to turn it off.

## License

MIT. See [LICENSE](LICENSE).
