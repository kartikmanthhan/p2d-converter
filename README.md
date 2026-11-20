# p2d-converter

Convert PDF files into editable Word documents (`.docx`) that keep the original structure:
headings, paragraphs, lists, tables, images, headers, footers and links.

The converter needs nothing but Python and its standard library. It reads the PDF format
directly, following the PDF 1.7 specification (ISO 32000-1), decodes the images itself and writes
the Word file itself, so no other packages or external programs are needed.

## Installation

Requires Python 3.12 or newer, on Windows, macOS or Linux.

```bash
pip install p2d-converter
```

To install from a copy of the source code instead:

```bash
cd p2d-converter
pip install .
```

The image decoders (JPEG 2000, JBIG2 and JPEG) have an optional compiled part that makes them
many times faster. The packages on PyPI include it ready-built for Windows, macOS and Linux;
installing from source builds it when a C compiler is available. Without it, everything still
works in pure Python, only documents with many JPEG 2000 or JBIG2 images convert more slowly.
`p2d --version` shows which one is in use.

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

The right strategy is chosen automatically for every file. A tagged PDF with untagged parts
(scanned pages or other documents merged into it) gets both: its tagged pages are converted
from their structure, the rest from their layout, and pictures outside the structure are kept.
A structure tree that only marks whole pages as pictures (as PDFs re-saved on macOS often have)
says nothing about paragraphs or tables, so such files are read from the page layout.

### Text and formatting

- Fonts, sizes, bold, italic, underline, colour, superscript and subscript; a table border just
  under a line of text is not taken for its underline
- Alignment, indents, line spacing and spacing between paragraphs
- Tab stops for columns of text and right-aligned items, dot leaders in tables of contents; the
  stretched spaces of justified lines stay spaces, and a gap printed as a row of separate spaces
  (Microsoft Print to PDF) becomes a tab, so flush-right text stays flush right
- Footnotes tagged inside their reference mark become their own paragraph, so the sentence around
  the mark stays whole
- Bullet and numbered lists with their indents; in untagged PDFs `1.`, `2)`, `(3)`, `a.`, `(b)`,
  `iv.` and `A)` labels become real Word numbering, restarting wherever the PDF's list restarts,
  and outline numbers (`5.1`, `2.3.4`) become multi-level Word numbering showing the same numbers;
  items whose text hangs under their label (`a)`, `ii)`) stay apart even when they end in a comma,
  and glossary entries ("FAS   Free Alongside Ship") are one paragraph each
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
- Highlights and underlines added to the PDF (annotations, e.g. from Preview or Acrobat) shade or
  underline the words they cover, in their colour

### Tables

- Rows, columns and merged cells
- Borders as drawn in the PDF, including their colour and thickness; a line drawn only at a page
  break (where Word closed and reopened the table) is left out
- Row heights as drawn in the PDF, so rows keep their padding; labels centred beside taller
  values stay centred
- Cell shading, including empty cells, and the blank space between paragraphs inside a cell
- Wrapped cell text joined back into paragraphs
- Tables that run over several pages stay one table: a row split by the page break is joined
  again, and header rows repeated on each page become a repeating Word header row. In untagged
  PDFs, where each page draws its own piece of the table, the pieces are joined the same way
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

- JPEG, JPEG 2000 and lossless images, in grey, RGB, CMYK and palette colour
- Transparency (soft masks, stencil masks and colour-key masks), also on JPEG pictures
- Black-and-white scans compressed as fax (CCITT Group 3 and Group 4) or JBIG2
- Layered scans, where text, stamps and signatures sit on separate layers over a background, and
  scans stored as a stack of strips, kept together as one picture; pictures printed one pixel row
  at a time (Microsoft Print to PDF) are joined back into one picture
- Cropping, positioning and mirroring as on the page; rotation at any angle, with a picture cut
  to its clip even where the clip runs across a turned picture diagonally
- Shapes, callouts and text drawn over a picture, kept together with it (and not repeated as
  boxes or rules in the text below it)
- Stand-alone lines and rules, and borders drawn around a whole page
- Engineering drawings (P&IDs, single-line diagrams, layouts and GA drawings: hundreds of symbols
  and slanted lines with scattered labels) are kept as one picture per sheet, exactly as drawn: an
  SVG, so it stays sharp at any zoom. Sheets larger than Word allows (A1, A0) are scaled down to
  Word's largest page (22 in) with the drawing filling it. Pages whose text is drawn as outlined
  letter shapes, which have no real text to rebuild, are kept the same way
  - Line styles as CAD tools write them: dashed hidden and centre lines (SolidWorks, Inventor,
    Creo, MicroStation), AutoCAD lineweights with round caps and joins, screened (transparent)
    lines, and symbols with holes (even-odd fills)
  - AutoCAD paper-space viewports keep their clip, so model space does not spill past the frame
  - Reviewer markups (revision boxes, clouds, ink, highlighter, stamps from Acrobat, Bluebeam or
    Preview) are drawn on the sheet; highlighter strokes sit under the linework as in the PDF
  - Pattern-filled hatches are left out rather than painted as solid black
  - The sheets display in Word for Mac as well as Word for Windows and LibreOffice

### Pages

- Page size, orientation and margins, with a new section wherever they change
- Pages set in two columns (rule books, glossaries) become two-column Word sections: the text
  flows down the left column and on into the right one, with titles and footnotes across the page
  kept full width; side labels ("Rule 3", "(iv)") keep their hanging indents inside each column, and
  a page that switches between one and two columns starts a new page. In untagged PDFs each
  column ends where the PDF's does (a column break)
- Pages rotated in the PDF are converted the way they are displayed, and pages printed
  sideways (a landscape form across a portrait page) are turned upright as landscape pages
- Headers and footers, with live page numbers ("Page 3 of 10", "Sheet 3 of 10", "Seite 3 von 10" …,
  and roman numerals in front matter) and the lines drawn under a letterhead or above a footer;
  books with the title on odd pages and the chapter on even ones get Word's odd and even page
  headers, with a new section per chapter; a logo repeated beside a title that changes from part to
  part ("INVITATION FOR BID", "SPECIAL CONDITIONS") makes a header per part; in a PDF merged from
  several documents, a header or footer repeated at the page edge on three pages in a row is
  recognised even though each document repeats its own only on its own pages; landscape pages
  get their headers and footers the same way as portrait ones, and pages appended without any
  (photos, datasheets) don't take on the previous part's header
- A page drawn without any text (a cover whose title and emblem are shapes) becomes one figure
- Blank pages (the back of a title page, a chapter ending on an odd page) stay blank pages
- Watermarks (the same picture behind the text on every page) stay behind the text, in their place
- Text flows on from one PDF page to the next, so no page is left half empty when Word fills
  pages differently; a new page starts only where the PDF starts a part on a fresh page: the page
  before ends with a quarter or more of it blank, or the page opens with a title ("ANNEXURE-III",
  "List of Abbreviations") though more would have fitted on the page before
- Text placed outside the visible page (left behind by some PDF generators) is left out, unless it
  continues a line that starts on the page
- Text a tagged PDF draws but leaves out of its tag tree (broken tags, e.g. in documents
  assembled from several files) is kept and placed where it stands on the page; whole pages no
  tag points to are read from their layout, so their ruled tables, headers and footers come out
  as on an untagged page
- A frame drawn around a page footer (a title block with "Document No." and the page number)
  goes into the footer with its text, not into the body as an empty table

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
- **Images:** a few rare image encodings are left out: JBIG2 with Huffman coding or halftone
  regions, arithmetic-coded or 12-bit JPEG, and JPEG 2000 with progression order changes. Colour
  profiles are not applied: CMYK pictures are converted to RGB with a simple formula, so strong
  reds and blues can look a little different, and spot colours (Separation, DeviceN) and Lab
  colours are approximated. Photos that have to be decoded (CMYK JPEGs, lossy JPEG 2000) are
  stored again as RGB JPEGs at quality 90; lossless JPEG 2000 images are kept exact, as PNG.
- **Engineering drawings** come out as pictures (SVG), so their labels cannot be edited in Word.
  Word 2016 or later (and LibreOffice) shows them; older Word versions show an empty page instead.
- **Footnotes** stay ordinary paragraphs where the PDF prints them (a page or column foot), so in
  Word, which fills pages differently, they can end up in the middle of the text.
- **Hyphenation:** a word split by a hyphen at the end of a line keeps its hyphen once the lines
  are joined, because it cannot be told apart from a real hyphenated word.
- **Fonts:** fonts that are missing on the computer opening the document are replaced by Word,
  which can move line and page breaks. TeX documents use Latin Modern, which falls back to
  Times New Roman, Arial or Courier New when it is not installed.
- **Page count:** text flows on from page to page, so the Word document can have a few more or
  fewer pages than the PDF.

## License

MIT. See [LICENSE](LICENSE).
