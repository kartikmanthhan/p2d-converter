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
  layout: lines are grouped into paragraphs, headings and bullet lists are recognised,
  tables are reconstructed from their drawn grid lines, and repeated page content becomes
  headers and footers.

The right strategy is chosen automatically for every file.

### Text and formatting

- Fonts, sizes, bold, italic, underline, colour, superscript and subscript
- Alignment, indents, line spacing and spacing between paragraphs
- Tab stops for columns of text and right-aligned items, dot leaders in tables of contents
- Bullet and numbered lists with their indents
- Embedded and subset fonts identified by their real names; fonts with metric-compatible
  equivalents are mapped to them so the text keeps its width
- Clickable web and e-mail links

### Tables

- Rows, columns and merged cells
- Borders as drawn in the PDF, including their colour and thickness
- Cell shading and vertical alignment
- Wrapped cell text joined back into paragraphs

### Images and graphics

- JPEG and lossless images, in grey, RGB, CMYK and palette colour
- Transparency (soft masks, stencil masks and colour-key masks)
- Black-and-white fax-compressed scans (CCITT Group 3 and Group 4)
- Layered scans, where text, stamps and signatures sit on separate layers over a background
- Cropping, positioning, rotation and mirroring as on the page
- Shapes, callouts and text drawn over a picture, kept together with it
- Stand-alone lines and rules, and borders drawn around a whole page

### Pages

- Page size, orientation and margins, with a new section wherever they change
- Pages rotated in the PDF are converted the way they are displayed
- Headers and footers, with live page numbers
- A page break wherever the PDF starts a new page

## Limitations

- **Encrypted PDFs** cannot be converted; the converter stops with an error message.
- **Scanned documents** are converted as pictures. There is no text recognition (OCR), so the
  text in a scan is not editable.
- **JPEG 2000 and JBIG2 images** are left out. JPEG images keep no transparency.
- **Rotated content:** pictures drawn at an angle other than a quarter turn are placed upright,
  and text printed sideways on a page that is not itself rotated is not turned back.
- **Tables without drawn lines** in untagged PDFs become text aligned with tab stops rather
  than Word tables. Numbered lists in untagged PDFs keep their numbers as text.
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
## License

MIT. See [LICENSE](LICENSE).
