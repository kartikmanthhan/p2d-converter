#!/usr/bin/env python3
"""PDF -> structured DOCX, pure stdlib (no pypdf / python-docx / pymupdf).

Usage: python convert.py input.pdf [output.docx]

ponytail: layout reconstruction (tables, headers/footers) is heuristic --
good enough for simple grid-aligned documents, not a real layout engine.
See pdf_to_docx/pdf_reader.py and docx_writer.py for the pieces.
"""
import collections
import re
import sys
from pathlib import Path

from pdf_reader import PDFDocument, parse_content_stream, extract_image, jpeg_size
from docx_writer import DocxWriter

Y_EPS = 3.0  # points -- text within this vertical gap is the same line
GLUE_GAP = 3.8  # points -- gap this small is just inter-glyph kerning, not a space
CELL_GAP = 50.0  # points -- horizontal gap this large starts a new table cell
# ponytail: a single flat threshold can't cleanly separate "real column
# break" from "wide tab-like gap after a list number/letter-spaced title" --
# values in the ~18-25pt range catch real 2-column layouts but also explode
# every "7.0  <text>" numbered paragraph into a fake 2-cell table, which is
# far more visually damaging across a whole document than the rarer case of
# a 2-column letterhead collapsing into one spaced-out line of text. This
# favors NOT shredding paragraphs into fake tables.
# Upgrade: detect columns from repeated x-alignment across multiple lines,
# or from actual ruling lines drawn in the content stream, instead of a
# per-line gap threshold.
_MULTI_SPACE = re.compile(" {2,}")
# a line starting like "7.0", "(iii)", "a)", "2.1" reads as a new list/clause
# item, so it should never be silently folded into the previous paragraph.
_LIST_START = re.compile(r"^(\(?[a-zA-Z0-9]{1,4}[.)]|\d{1,3}\.\d{1,3})\s")


def _group_lines(text_items):
    """Cluster text items into visual lines (same y), left-to-right within a line."""
    text_items = sorted(text_items, key=lambda it: -it["y"])
    lines = []
    for it in text_items:
        if lines and abs(lines[-1][0]["y"] - it["y"]) <= Y_EPS:
            lines[-1].append(it)
        else:
            lines.append([it])
    for line in lines:
        line.sort(key=lambda it: it["x"])
    return lines


def _line_to_cells(line):
    # ponytail: no real font-width table, so a flat 0.5em/char estimate is used to
    # tell "still inside this glyph run" from "an actual gap" -- good enough to
    # separate words/columns, not exact enough for precise spacing everywhere.
    cells, cur = [], [line[0]["text"]]
    for prev, it in zip(line, line[1:]):
        gap = it["x"] - prev["x"] - prev["size"] * 0.5 * max(len(prev["text"]), 1)
        if gap > CELL_GAP:
            cells.append(_MULTI_SPACE.sub(" ", "".join(cur)).strip())
            cur = [it["text"]]
        elif gap > GLUE_GAP:
            cur.append(" ")
            cur.append(it["text"])
        else:
            cur.append(it["text"])
    cells.append(_MULTI_SPACE.sub(" ", "".join(cur)).strip())
    return [c for c in cells if c]


def _page_height(page):
    box = page.get("MediaBox", [0, 0, 612, 792])
    try:
        return float(box[3]) - float(box[1])
    except (TypeError, IndexError):
        return 792.0


def convert(pdf_path: Path, docx_path: Path):
    data = pdf_path.read_bytes()
    doc = PDFDocument(data)
    pages = doc.get_pages()
    if not pages:
        raise ValueError("No pages found -- unsupported/malformed PDF structure")

    page_lines = []  # per page: list of (is_header_zone, is_footer_zone, cells, raw_text)
    page_images = []
    for page in pages:
        height = _page_height(page)
        content = doc.get_content_bytes(page)
        items = parse_content_stream(doc, page, content)
        text_items = [it for it in items if it["type"] == "text"]
        images = [it for it in items if it["type"] == "image"]
        lines = _group_lines(text_items)
        records = []
        for line in lines:
            y = line[0]["y"]
            sizes = [it["size"] for it in line]
            records.append({
                "y": y,
                "left_x": line[0]["x"],
                "top": y > height * 0.9,
                "bottom": y < height * 0.1,
                "cells": _line_to_cells(line),
                "size": max(sizes) if sizes else 11.0,
                # majority vote, since a line is emitted as a single run
                "bold": sum(it["bold"] for it in line) * 2 > len(line),
                "italic": sum(it["italic"] for it in line) * 2 > len(line),
            })
        page_lines.append(records)
        page_images.append(images)

    # header/footer heuristic: text that repeats verbatim in the top/bottom
    # zone across more than half the pages.
    top_counts = collections.Counter()
    bottom_counts = collections.Counter()
    for records in page_lines:
        for r in records:
            text = " ".join(r["cells"])
            if r["top"] and text:
                top_counts[text] += 1
            if r["bottom"] and text:
                bottom_counts[text] += 1
    npages = max(len(pages), 1)
    header_text = next((t for t, c in top_counts.items() if c >= max(2, npages // 2 + 1)), None)
    footer_text = next((t for t, c in bottom_counts.items() if c >= max(2, npages // 2 + 1)), None)

    all_sizes = sorted(r["size"] for records in page_lines for r in records)
    body_size = all_sizes[len(all_sizes) // 2] if all_sizes else 11.0

    out = DocxWriter()
    if header_text:
        out.set_header(header_text)
    if footer_text:
        out.set_footer(footer_text)

    for page_idx, records in enumerate(page_lines):
        body_records = [r for r in records if " ".join(r["cells"]) not in (header_text, footer_text)]
        for r in body_records:
            r["kind"] = "line"
        image_records = [{"kind": "image", "y": img["y"] + img["h"], "img": img} for img in page_images[page_idx]]

        # merge by vertical position so images stay where they appeared on the
        # page instead of all being dumped after the text (which made them
        # look like they'd sunk "behind"/after everything on the page).
        body_records = sorted(body_records + image_records, key=lambda r: -r["y"])

        pbuf, pbuf_meta, prev_line, pbuf_is_list_start = [], None, None, False

        def flush():
            nonlocal pbuf, pbuf_meta, prev_line, pbuf_is_list_start
            if pbuf:
                text = _MULTI_SPACE.sub(" ", " ".join(pbuf)).strip()
                if text:
                    out.add_paragraph(text, bold=pbuf_meta["bold"], italic=pbuf_meta["italic"], size=pbuf_meta["size"])
            pbuf, pbuf_meta, prev_line, pbuf_is_list_start = [], None, None, False

        i = 0
        while i < len(body_records):
            r = body_records[i]
            if r["kind"] == "image":
                flush()
                result = extract_image(doc, r["img"]["xobj"])
                if result:
                    ext, img_bytes = result
                    w_pt, h_pt = r["img"]["w"], r["img"]["h"]
                    if ext == "jpg":
                        dims = jpeg_size(img_bytes)
                        if dims and (not w_pt or not h_pt):
                            w_pt, h_pt = dims
                    out.add_image(img_bytes, ext, width_pt=w_pt or 200.0, height_pt=h_pt or 200.0)
                i += 1
                continue

            ncells = len(r["cells"])
            if ncells >= 2:
                run = [r]
                j = i + 1
                while (
                    j < len(body_records)
                    and body_records[j]["kind"] == "line"
                    and len(body_records[j]["cells"]) == ncells
                ):
                    run.append(body_records[j])
                    j += 1
                if len(run) >= 2:
                    flush()
                    out.add_table([row["cells"] for row in run])
                    i = j
                    continue
            text = " ".join(r["cells"])
            if not text:
                i += 1
                continue

            is_big = r["size"] >= body_size * 1.15
            short_and_bare = len(text) < 70 and not text.endswith((".", ",", ";"))
            # bold alone isn't enough -- numbered body paragraphs ("7.0 Conditional
            # bids...") are often bold-prefixed too; require it to also read like a
            # title (all-caps) before promoting a merely-bold line to a heading.
            looks_heading = (is_big or (r["bold"] and text.isupper() and short_and_bare)) and len(text.split()) <= 12
            if looks_heading:
                flush()
                level = 1 if (text.isupper() or r["size"] >= body_size * 1.4) else 2
                out.add_heading(text, level=level)
                i += 1
                continue

            # flowing body text: a PDF "line" is just where the page wrapped --
            # fold it into the paragraph being built unless something marks a
            # real paragraph break (big vertical jump, indent change, or this
            # line starting a new numbered/lettered item).
            if pbuf and prev_line is not None:
                gap = prev_line["y"] - r["y"]
                # a numbered/lettered line's own marker ("1.0", "(viii)") sits left of
                # where its wrapped continuation lines indent to (hanging indent), so
                # tolerate a wider indent jump right after such a line.
                indent_tolerance = 45 if pbuf_is_list_start else 20
                same_flow = (
                    gap <= max(prev_line["size"], r["size"]) * 1.6
                    and abs(r["left_x"] - prev_line["left_x"]) <= indent_tolerance
                    and not _LIST_START.match(text)
                )
                if same_flow:
                    pbuf.append(text)
                    prev_line = r
                    i += 1
                    continue

            flush()
            pbuf = [text]
            pbuf_meta = {"bold": r["bold"], "italic": r["italic"], "size": r["size"]}
            prev_line = r
            pbuf_is_list_start = bool(_LIST_START.match(text))
            i += 1

        flush()
        if page_idx < len(page_lines) - 1:
            out.add_page_break()

    out.save(str(docx_path))


def main(argv):
    if not argv:
        print("Usage: python convert.py input.pdf [output.docx]", file=sys.stderr)
        return 2
    pdf_path = Path(argv[0])
    if pdf_path.suffix.lower() != ".pdf" or not pdf_path.is_file():
        print(f"Not a PDF file: {pdf_path}", file=sys.stderr)
        return 2
    docx_path = Path(argv[1]) if len(argv) > 1 else pdf_path.with_suffix(".docx")
    try:
        convert(pdf_path, docx_path)
    except Exception as exc:
        print(f"Conversion failed: {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {docx_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
