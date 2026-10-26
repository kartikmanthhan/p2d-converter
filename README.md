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
  `iv.` and `A)` labels become real Word numbering, restarting wherever the PDF's list restarts,
  and outline numbers (`5.1`, `2.3.4`) become multi-level Word numbering showing the same numbers
- Sideways text: vertical text in a table cell keeps its direction, and a vertical line
  elsewhere (a margin note, a sidebar) becomes a vertical text box at its place; text turned to
  any other angle (a stamp, an upside-down label) becomes a text box turned the same way, also
  inside a table cell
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
- Forms drawn with vertical lines only, whose rows are tagged as plain paragraphs, become tables
  with those lines as cell sides (sideways headings merged down the rows they cover)
- Scans with a text layer (OCR) whose table lines came out as letters ("I", "|") get their lines back
- Untagged PDFs: lines of columns that line up become a borderless Word table (three or more
  lines, or two with three or more short columns, such as a header and a row of values), with a
  cell's wrapped text kept in its row; two lines of two columns (label and value) stay tab-aligned
  text, which looks the same
- Borders appear only where the PDF draws them: ruled tables keep their grid, boxed tables
  their box, tables without lines stay borderless

### Images and graphics

- JPEG and lossless images, in grey, RGB, CMYK and palette colour
- Transparency (soft masks, stencil masks and colour-key masks)
- Black-and-white fax-compressed scans (CCITT Group 3 and Group 4)
- Layered scans, where text, stamps and signatures sit on separate layers over a background
- Cropping, positioning and mirroring as on the page; rotation at any angle, with a picture cut
  to its clip even where the clip runs across a turned picture diagonally
- Shapes, callouts and text drawn over a picture, kept together with it
- Stand-alone lines and rules, and borders drawn around a whole page

### Pages

- Page size, orientation and margins, with a new section wherever they change
- Pages rotated in the PDF are converted the way they are displayed, and pages printed
  sideways (a landscape form across a portrait page) are turned upright as landscape pages
- Headers and footers, with live page numbers ("Page 3 of 10", "Sheet 3 of 10", "Seite 3 von 10" …)
  and the lines drawn under a letterhead or above a footer
- Watermarks (the same picture behind the text on every page) stay behind the text, in their place
- Text flows on from one PDF page to the next, so no page is left half empty when Word fills
  pages differently; a new page starts only where the PDF starts a part on a fresh page: the page
  before ends with a quarter or more of it blank, or the page opens with a title ("ANNEXURE-III",
  "List of Abbreviations") though more would have fitted on the page before
- Text placed outside the visible page (left behind by some PDF generators) is left out, unless it
  continues a line that starts on the page
- Text a tagged PDF draws but leaves out of its tag tree (broken tags, e.g. in documents
  assembled from several files) is kept and placed where it stands on the page

## Templates from several PDFs (docxtpl / Jinja2)

Give it a few PDFs of the same form and it builds one Word template for
[docxtpl](https://docxtpl.readthedocs.io/): text all PDFs share stays as it is, values that differ
become placeholders named after their label (`PR No.: {{ PR_No }}`), and parts only some PDFs
have are wrapped in `{%tr if has_State_Reasons %}` … `{%tr endif %}` (`{%p … %}` outside tables).
A sentence that changes in several places gets one placeholder per change, named after the words
before it (`Order {{ Order }} was placed by {{ Order_was_placed_by }}`); a label that repeats,
such as one column per approver, becomes a list (`{{ Approved_By[0] }}`, `{{ Approved_By[1] }}`).
Headers and footers are compared too, with page numbers kept live.

```python
from p2d import Template

t = Template.from_pdfs(["a.pdf", "b.pdf", "c.pdf"])   # paths or bytes; mark=None: no red/bold
t.fields, t.flags, t.contexts["a.pdf"]               # placeholder names, has_… flags, values
t.save("out_dir")                                    # template.docx, values.csv, contexts.json
```

`template.docx` is the template to fill: filled-in values take the style of the text around
them. `template_marked.docx` is the same with placeholders and tags in red bold, to review them.
`values.csv` has one row per sample PDF and `contexts.json` one ready render context per sample PDF.
Use 3–5 or more samples of one layout with different values: a value that is the same in every
sample is taken for fixed text. The template is a normal Word file, so placeholders can be renamed
or added in Word.

Fill it in with docxtpl as usual:

```python
import json
from docxtpl import DocxTemplate

context = json.load(open("out_dir/contexts.json"))["a.pdf"]   # or your own dict
context["PR_No"] = "10090001"
doc = DocxTemplate("out_dir/template.docx")
doc.render(context, autoescape=True)
doc.save("filled.docx")
```

or with `t.render(context)`, which returns the filled `.docx` as bytes.

A placeholder missing from the context renders empty; a missing `has_…` flag leaves its part out.

## Viewing in Word

Documents open in Print Layout with the space between pages shown. If pages ever appear without
gaps and headers or footers seem missing, Word's "hide white space" view was switched on in Word:
double-click the line between two pages to turn it off.

## Limitations

- **Encrypted PDFs** cannot be converted; the converter stops with an error message.
- **Scanned documents** are converted as pictures. There is no text recognition (OCR), so the
  text in a scan is not editable.
- **JPEG 2000 and JBIG2 images** are left out. JPEG images keep no transparency.
- **Hyphenation:** a word split by a hyphen at the end of a line keeps its hyphen once the lines
  are joined, because it cannot be told apart from a real hyphenated word.
- **Fonts:** fonts that are missing on the computer opening the document are replaced by Word,
  which can move line and page breaks. TeX documents use Latin Modern, which falls back to
  Times New Roman, Arial or Courier New when it is not installed.

## License

MIT. See [LICENSE](LICENSE).
