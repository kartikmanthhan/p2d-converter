"""Tagged PDFs: Table/TR/TH/TD structure elements -> Word tables. Rebuilds column bounds and cell
borders from the drawn rules, and repairs merged cells that Word exported without span info."""
import collections
import re

from ..model import Cell, Para, Table
from .common import _inked, _size
from .roles import INLINE_TAGS


class TablesMixin:
    """TaggedConverter.table() and its helpers."""

    # -- tables
    def table(self, el, page):
        page = self.pg(el, page)
        rows = []   # list of (is_header, [(cell_el, page, colspan, rowspan, header)])

        def collect(node, header_ctx, pg):
            for k in self.kids(node):
                c = self.pdf.resolve(k)
                if not isinstance(c, dict) or "S" not in c:
                    continue
                t = self.role(c)
                cpg = self.pg(c, pg)
                if t == "TR":
                    cells = []
                    for kk in self.kids(c):
                        cell = self.pdf.resolve(kk)
                        if isinstance(cell, dict) and "S" in cell and self.role(cell) in ("TD", "TH"):
                            a = self.attrs(cell)
                            cells.append((cell, self.pg(cell, cpg), int(a.get("ColSpan", 1) or 1),
                                          int(a.get("RowSpan", 1) or 1), self.role(cell) == "TH"))
                    rows.append((header_ctx, cells))
                elif t in ("THead", "TBody", "TFoot"):
                    collect(c, t == "THead", cpg)
                elif t == "Table":
                    collect(c, header_ctx, cpg)
        collect(el, False, page)
        if not rows:
            items = self.content(el, page)
            tmp = []
            self.emit_items(items, tmp, None, "Normal")
            return tmp[0] if tmp else None

        items_rc = [[self.content(x[0], x[1]) for x in cells] for _, cells in rows]
        # header rows Word re-tagged on every page: drop them, tblHeader repeats the first ones
        sig = ["|".join("".join(i.text for i in its if hasattr(i, "text")).strip() for its in row)
               for row in items_rc]
        is_head = lambda row: row[0] or (row[1] and all(c[4] for c in row[1]))
        lead = 0
        while lead < len(rows) and is_head(rows[lead]):
            lead += 1
        head_sigs = {s for s in sig[:lead] if s.strip("|")}
        first_seen = {}
        for r in range(lead):
            first_seen.setdefault(sig[r], r)
        # copies of a header row (Word tags the repeat on every page) collapse to the first one
        keep = [r for r in range(len(rows))
                if (r < lead and first_seen[sig[r]] == r) or (r >= lead and sig[r] not in head_sigs)]
        lead = sum(1 for r in keep if r < lead)
        repeated = len(keep) < len(rows)
        rows = [(True, rows[r][1]) if i < lead and repeated else rows[r] for i, r in enumerate(keep)]
        items_rc = [items_rc[r] for r in keep]
        nrows = len(rows)

        def ink(items):
            xs = [(i.ix0, i.ix1) for i in items if not hasattr(i, "text") or i.text.strip()]
            return (min(x for x, _ in xs), max(x for _, x in xs)) if xs else None

        def place(geo):
            """Occupancy grid honoring RowSpan/ColSpan; geo[r] overrides (col, span) per cell."""
            placed, occupied = [], set()
            for r, (_, cells) in enumerate(rows):
                c = 0
                for j, x in enumerate(cells):
                    cs, rs = x[2], x[3]
                    if r in geo:
                        c, cs = geo[r][j]
                    while (r, c) in occupied:
                        c += 1
                    placed.append([r, c, cs, rs, x[0], x[1], items_rc[r][j]])
                    for dr in range(rs):
                        for dc in range(cs):
                            occupied.add((r + dr, c + dc))
                    c += cs
            return placed, occupied

        placed, occupied = place({})
        ncols = max((c for _, c in occupied), default=0) + 1
        full = {r for r in range(nrows) if all((r, c) in occupied for c in range(ncols))}

        def col_extents(placed, rows_ok):
            x0s, x1s = [None] * ncols, [None] * ncols
            for p in placed:
                e = ink(p[6])
                if e is None or p[0] not in rows_ok:
                    continue
                c0, c1 = p[1], min(p[1] + p[2], ncols) - 1
                x0s[c0] = e[0] if x0s[c0] is None else min(x0s[c0], e[0])
                x1s[c1] = e[1] if x1s[c1] is None else max(x1s[c1], e[1])
            return x0s, x1s

        col_x0, col_x1 = col_extents(placed, full or set(range(nrows)))
        if None in col_x0 or None in col_x1:  # columns no complete row covers: use every row
            ax0, ax1 = col_extents(placed, set(range(nrows)))
            col_x0 = [a if a is not None else b for a, b in zip(col_x0, ax0)]
            col_x1 = [a if a is not None else b for a, b in zip(col_x1, ax1)]
        all_items = [i for p in placed for i in p[6]]
        first_page = next((i.page for i in all_items), page)
        t_top = min((i.top if hasattr(i, "text") else i.y0) for i in all_items if i.page == first_page) \
            if all_items else 0
        bounds = self._table_bounds(first_page, t_top, col_x0, col_x1, ncols, all_items)
        widths = [max(bounds[i + 1] - bounds[i], 8.0) for i in range(ncols)]
        borders = self._has_borders(first_page, bounds, t_top, all_items)

        # Word usually omits /ColSpan and /RowSpan. In an under-filled row, put each
        # cell in the column where its text starts and let it span up to the next cell.
        geo = {}
        for r in range(nrows):
            if r in full:
                continue
            cells = rows[r][1]
            starts, prev = [], 0
            for j in range(len(cells)):
                e = ink(items_rc[r][j])
                st = prev
                if e is not None and j > 0:  # a row's first cell always starts the row
                    st = max([k for k in range(ncols) if bounds[k] <= e[0] + 2] or [0])
                st = max(st, prev)
                starts.append(st)
                prev = st + 1
            if not starts or starts[-1] >= ncols:
                continue
            geo[r] = [(st, (starts[j + 1] if j + 1 < len(starts) else ncols) - st) for j, st in enumerate(starts)]
        if geo:
            placed, occupied = place(geo)
            col_x0, _ = col_extents(placed, set(range(nrows)))

        # Word also files a split row's continuation text under the wrong cell: if a
        # cell's text sits inside another column whose cell is empty, swap contents.
        at_rc = {(p[0], p[1]): p for p in placed}
        for p in placed:
            e = ink(p[6])
            if e is None:
                continue
            mid = (e[0] + e[1]) / 2
            c, cs = p[1], p[2]
            if bounds[c] - 2 <= mid <= bounds[min(c + cs, ncols)] + 2:
                continue
            k = max([j for j in range(ncols) if bounds[j] <= mid] or [0])
            q = at_rc.get((p[0], k))
            if q is not None and ink(q[6]) is None and bounds[k] - 4 <= e[0] and e[1] <= bounds[min(k + q[2], ncols)] + 4:
                p[4:7], q[4:7] = q[4:7], p[4:7]

        # vertical merges: an empty cell under a filled one with no rule drawn between them
        if "insideH" in borders:
            row_top = {}
            for p in placed:
                for i in p[6]:
                    if hasattr(i, "text") and i.text.strip():
                        k = (p[0], i.page)
                        row_top[k] = min(row_top.get(k, 1e9), i.top)
            cover = {}
            for p in placed:
                for dr in range(p[3]):
                    cover[(p[0] + dr, p[1])] = p
            for p in list(placed):
                r, c, cs = p[0], p[1], p[2]
                if r == 0 or ink(p[6]) is not None or p[3] != 1:
                    continue
                q = cover.get((r - 1, c))
                if q is None or q[2] != cs or ink(q[6]) is None:
                    continue
                qt = [i for i in q[6] if hasattr(i, "text") and i.text.strip()]
                pg_ = qt[-1].page
                top = row_top.get((r, pg_))
                if top is None:
                    continue
                bottom = max(i.bottom for i in qt if i.page == pg_)
                mid = (bounds[c] + bounds[min(c + cs, ncols)]) / 2
                ruled = any(ry1 - ry0 <= 2.5 and rx0 <= mid <= rx1 and bottom - 1 <= ry0 <= top + 1
                            for rx0, ry0, rx1, ry1, _, _ in self.pc[pg_].rects)
                if not ruled:
                    q[3] += 1
                    cover[(r, c)] = q
                    placed.remove(p)

        # text running into empty neighbour cells of its row = an unmarked merged cell
        start_at = {(p[0], p[1]): p for p in placed}
        for p in sorted(placed, key=lambda p: (p[0], p[1])):
            e = ink(p[6])
            if e is None or p[3] != 1 or p not in placed:
                continue
            while p[1] + p[2] < ncols and e[1] > bounds[p[1] + p[2]] + 4:
                q = start_at.get((p[0], p[1] + p[2]))
                if q is None or q not in placed or q[3] != 1 or ink(q[6]) is not None:
                    break
                p[2] += q[2]
                placed.remove(q)
            while p[1] > 0 and e[0] < bounds[p[1]] - 4:
                q = next((o for o in placed if o[0] == p[0] and o[1] + o[2] == p[1]), None)
                if q is None or q[3] != 1 or ink(q[6]) is not None:
                    break
                p[1], p[2] = q[1], p[2] + q[2]
                placed.remove(q)
            start_at[(p[0], p[1])] = p

        # cell padding actually used by this table (text inset from the column edge)
        insets = [col_x0[i] - bounds[i] for i in range(ncols) if col_x0[i] is not None]
        pad = min(max(min(insets), 0.0), 5.4) if insets else 5.4
        placed = [p for p in placed if p[0] < nrows and p[1] < ncols]
        for p in placed:  # a span running past the grid would index outside out_rows
            p[2], p[3] = min(p[2], ncols - p[1]), min(p[3], nrows - p[0])
        out_rows = [[None] * ncols for _ in range(nrows)]
        built = {}
        for p in placed:
            r, c, cs, rs, cell_el, cpg, items = p
            frame = (bounds[c] + pad, bounds[min(c + cs, ncols)] - pad)
            blocks = []
            # cells usually wrap P elements; walk them so lists/nested tables survive
            has_struct = any(isinstance(self.pdf.resolve(k), dict) and "S" in self.pdf.resolve(k)
                             and self.role(self.pdf.resolve(k)) not in INLINE_TAGS for k in self.kids(cell_el))
            if has_struct:
                self.list_body(cell_el, blocks, cpg, frame, 0)
            else:
                self.emit_items(items, blocks, frame, "Normal")
            built[id(p)] = blocks

        # Blocks outside their cell's columns were filed under the wrong cell: move them to
        # the cell of the same row that holds them, or (content after the table, filed
        # under its last cell) lift them out of the table.
        fits = lambda b, q: bounds[q[1]] - 10 <= b.x0 and b.x1 <= bounds[min(q[1] + q[2], ncols)] + 10
        for p in placed:
            for b in list(built[id(p)]):
                if not isinstance(b, Para) or b.x0 is None or fits(b, p):
                    continue
                built[id(p)].remove(b)
                home = next((q for q in placed if q[0] == p[0] and q is not p and fits(b, q)), None)
                if home is not None and b.text().strip():
                    new_fl = bounds[home[1]] + pad
                    if b.fl is not None:  # keep absolute positions in the new cell's frame
                        delta = b.fl - new_fl
                        b.left += delta
                        b.tabs = [t + delta for t in b.tabs]
                    b.fl, b.fw = new_fl, bounds[min(home[1] + home[2], ncols)] - pad - new_fl
                    built[id(home)].append(b)
                    built[id(home)].sort(key=lambda x: (x.page0, x.top))
                elif b.text().strip() or b.group or b.float:
                    fl, fr = self.out.frame(b.page0)
                    if b.fl is not None:  # back in the page's text area: re-base the indents
                        b.left += b.fl - fl
                        b.tabs = [t + b.fl - fl for t in b.tabs]
                    b.fl, b.fw = fl, fr - fl
                    self.hoisted.append(b)

        for p in placed:
            r, c, cs, rs, cell_el, cpg, items = p
            blocks = built[id(p)]
            while len(blocks) > 1 and not _inked(blocks[-1]):  # the PDF's spacer lines add row height
                blocks.pop()
            while len(blocks) > 1 and not _inked(blocks[0]):
                blocks.pop(0)
            if len({b.page0 for b in blocks}) == 1:   # in the cell's order down the page (a figure Word
                blocks.sort(key=lambda b: b.top)        # tags after a paragraph may sit inside it)
            prev = None
            for b in blocks:   # keep the PDF's blank space between a cell's paragraphs (more than line spacing)
                if isinstance(b, Para):
                    gap = b.top - prev.bottom if prev is not None and prev.page1 == b.page0 else 0.0
                    b.before = min(gap, 72.0) if gap > 0.5 * _size(b) else 0.0
                    prev = b
            out_rows[r][c] = Cell(blocks, cs, "restart" if rs > 1 else None, rows[r][0])
            out_rows[r][c].shade = self._shade(items, bounds[c], bounds[min(c + cs, ncols)])
            for dr in range(1, rs):
                if r + dr < nrows:
                    out_rows[r + dr][c] = Cell([], cs, "continue")
            for dc in range(1, cs):
                for dr in range(rs):
                    if r + dr < nrows:
                        out_rows[r + dr][c + dc] = "skip"
        # an empty cell has no text to look under: probe its middle, level with its row's text
        row_text = {}
        for p in placed:
            s = next((i for i in p[6] if hasattr(i, "text") and i.text.strip()), None)
            if s is not None and p[3] == 1:
                row_text.setdefault(p[0], s)
        for p in placed:
            cell, s = out_rows[p[0]][p[1]], row_text.get(p[0])
            if isinstance(cell, Cell) and cell.shade is None and s is not None and \
                    not any(hasattr(i, "text") and i.text.strip() for i in p[6]):
                x0, x1 = bounds[p[1]], bounds[min(p[1] + p[2], ncols)]
                cell.shade = self._shade_at(s.page, (x0 + x1) / 2, s.y - s.size * 0.3, x0, x1)
        row_h = self._cell_borders(out_rows, placed, bounds, ncols, nrows)
        self._valign(out_rows, placed)
        final_rows = []
        for row in out_rows:
            cells = []
            for cell in row:
                if cell == "skip":
                    continue
                cells.append(cell if cell is not None else Cell([], 1))
            final_rows.append(cells)
        header_rows = 0
        for hdr, _ in rows:
            if not hdr:
                break
            header_rows += 1
        last_page = max((i.page for i in all_items), default=first_page)
        if header_rows and not (repeated or self._header_repeats(sig[:header_rows], first_page, last_page)):
            header_rows = 0
        t = Table(final_rows, widths, header_rows, max(0.0, bounds[0] - self.out.frame(first_page)[0]), borders)
        t.pad = pad
        t.row_h = row_h or []
        t.page_left = self.out.frame(first_page)[0]
        t.border_color, t.border_w = self._border_style
        first_ink = [i for i in all_items if i.page == first_page and (not hasattr(i, "text") or i.text.strip())]
        t.x0 = min((i.ix0 for i in first_ink), default=bounds[0])
        t.x1 = max((i.ix1 for i in first_ink), default=bounds[-1])
        if all_items:
            t.top = t_top
            last_page = all_items[-1].page
            t.bottom = max((i.bottom if hasattr(i, "text") else i.y1) for i in all_items if i.page == last_page)
            t.page0, t.page1 = first_page, last_page
        return t

    def _table_bounds(self, page, top, col_x0, col_x1, ncols, items):
        # prefer real vertical rules drawn for the table (exact column edges)
        ys = [(i.top if hasattr(i, "text") else i.y0) for i in items if i.page == page]
        ye = [(i.bottom if hasattr(i, "text") else i.y1) for i in items if i.page == page]
        if ys:
            y0, y1 = min(ys), max(ye)
            xs = []
            for rx0, ry0, rx1, ry1, _, filled in self.pc[page].rects:
                if rx1 - rx0 <= 2.5 and ry1 - ry0 > 4 and ry1 > y0 - 4 and ry0 < y1 + 4:
                    xs.append((rx0 + rx1) / 2)
                elif not filled and rx1 - rx0 > 2.5 and ry1 - ry0 > 4 and ry1 > y0 - 4 and ry0 < y1 + 4:
                    xs += [rx0, rx1]   # sides of a stroked box
            xs.sort()
            cl = []
            for x in xs:
                if cl and x - cl[-1][-1] < 3:
                    cl[-1].append(x)
                else:
                    cl.append([x])
            edges = [sum(c) / len(c) for c in cl]
            if len(edges) == ncols + 1:
                return edges
            # extra rules (neighbouring tables, double borders, merged cells): snap each
            # column's left edge to the rule just left of where its text starts; columns
            # with no text of their own take the next rule
            ink = [i for i in items if i.page == page and (not hasattr(i, "text") or i.text.strip())]
            if edges and ink:
                lefts = [e for e in edges if e <= min(i.ix0 for i in ink) + 1]
                rights = [e for e in edges if e >= max(i.ix1 for i in ink) - 1]
                if lefts and rights:
                    b = [lefts[-1]]
                    for i in range(1, ncols):
                        inner = [e for e in edges if b[-1] + 2 < e < rights[0] - 2]
                        cx = col_x0[i]
                        cand = [e for e in inner if e <= cx + 1] if cx is not None else inner[:1]
                        if not cand:
                            break
                        b.append(cand[-1] if cx is not None else cand[0])
                    else:
                        return b + [rights[0]]
        # fall back to content extents (+ Word's default 5.4pt cell padding)
        ink = [i.ix0 for i in items if i.page == page and (not hasattr(i, "text") or i.text.strip())]
        known = [x for x in col_x0 if x is not None]
        left = min(ink + known or [self.out.frame(page)[0] + 5.4]) - 5.4
        b = [left]
        for i in range(1, ncols):
            x = col_x0[i]
            if x is None:
                x = b[-1] + 30 + 5.4
            b.append(max(x - 5.4, b[-1] + 8))
        right = max([x for x in col_x1 if x is not None] + [b[-1] + 30]) + 5.4
        b.append(max(right, b[-1] + 8))
        if ys:  # outer box sides drawn as rules: use them for the table's outer edges
            vx = sorted((rx0 + rx1) / 2 for rx0, ry0, rx1, ry1, _, _ in self.pc[page].rects
                        if rx1 - rx0 <= 2.5 and ry1 - ry0 > 2 and ry1 > y0 - 4 and ry0 < y1 + 4)
            # nearest drawn side at or beyond the text edge (a box is often wider than its text)
            lo = [x for x in vx if x < b[1] - 8 and x <= b[0] + 15]
            hi = [x for x in vx if x > b[-2] + 8 and x >= b[-1] - 15]
            if lo:
                b[0] = max(lo)
            if hi:
                b[-1] = min(hi)
        return b

    def _cell_borders(self, out_rows, placed, bounds, ncols, nrows):
        """Per-cell borders: an edge gets a line only where the PDF draws one along it
        (forms often box a table but leave inner lines out, or rule only some rows)."""
        band = {}   # row -> (page, top, bottom) of its text
        for p in placed:
            txt = [i for i in p[6] if hasattr(i, "text") and i.text.strip()]
            if not txt or p[3] != 1:
                continue
            if p[0] == nrows - 1:   # Word files the text after a table under its last cell: stop at the first wide gap
                txt.sort(key=lambda i: (i.page, i.top))
                for k in range(1, len(txt)):
                    if txt[k].page != txt[k - 1].page or txt[k].top - max(i.bottom for i in txt[:k]) > max(18.0, 1.5 * txt[k].size):
                        txt = txt[:k]
                        break
            pg = min(i.page for i in txt)
            t, b = min(i.top for i in txt if i.page == pg), max(i.bottom for i in txt if i.page == pg)
            o = band.get(p[0])
            band[p[0]] = (pg, t, b) if o is None or (pg, t) < (o[0], o[1]) else (o[0], o[1], max(o[2], b) if o[0] == pg else o[2])
        if not band:
            return None
        rules = {}

        def page_rules(pg):
            if pg not in rules:
                H, V = [], []
                for x0, y0, x1, y1, color, filled in self.pc[pg].rects:
                    w, h = x1 - x0, y1 - y0
                    if h <= 2.5 and w > 2:
                        H.append(((y0 + y1) / 2, x0, x1, color, max(h, 0.25)))
                    elif w <= 2.5 and h > 2:
                        V.append(((x0 + x1) / 2, y0, y1, color, max(w, 0.25)))
                    elif not filled and w > 2.5 and h > 2.5:   # stroked box
                        H += [(y0, x0, x1, color, 0.5), (y1, x0, x1, color, 0.5)]
                        V += [(x0, y0, y1, color, 0.5), (x1, y0, y1, color, 0.5)]
                rules[pg] = (H, V)
            return rules[pg]

        # Word paints each cell's white background as thin strips hugging the black rule between
        # rows: where a dark rule runs along an edge, the white strips beside it are not the border
        dark = lambda color: (color or "000000") != "FFFFFF"

        def hlines(pg, ylo, yhi, x0, x1):   # rules along the cell's width, top to bottom
            f = sorted((y, min(b, x1) - max(a, x0), color, w) for y, a, b, color, w in page_rules(pg)[0]
                       if ylo - 1 <= y <= yhi + 1 and min(b, x1) - max(a, x0) >= 0.6 * (x1 - x0))
            return [r for r in f if dark(r[2]) or not any(dark(o[2]) and abs(o[0] - r[0]) <= 1.5 for o in f)]

        def hline(pg, ylo, yhi, x0, x1):
            best = None
            for y, a, b, color, w in page_rules(pg)[0]:
                if ylo - 1 <= y <= yhi + 1:
                    cover = min(b, x1) - max(a, x0)
                    if cover >= 0.6 * (x1 - x0) and (best is None or (dark(color), cover) > best[0]):
                        best = ((dark(color), cover), color, w)
            return best[1:] if best else None

        def gap(pg, ylo, yhi, x0, x1):
            """(top, bottom) rules of an empty row filling the gap ylo..yhi; one rule -> top only."""
            f = hlines(pg, ylo, yhi, x0, x1)
            if not f:
                return None, None
            return f[0][2:], (f[-1][2:] if f[-1][0] - f[0][0] > 1.5 else None)

        def vline(pg, x, ytop, ybot):
            near = [(a, b, color, w) for vx, a, b, color, w in page_rules(pg)[1] if abs(vx - x) < 3.5]
            cover = sum(max(0.0, min(b, ybot) - max(a, ytop)) for a, b, _, _ in near)
            if near and cover >= 0.5 * max(ybot - ytop, 1):
                _, _, color, w = max(near, key=lambda n: (dark(n[2]), min(n[1], ybot) - max(n[0], ytop)))
                return (color, w)
            return None

        def row_band(r):
            if r in band:
                return band[r]
            above = next((band[k] for k in range(r - 1, -1, -1) if k in band), None)
            below = next((band[k] for k in range(r + 1, nrows) if k in band), None)
            if above and below and above[0] == below[0]:
                return (above[0], above[2] + 1, below[1] - 1)
            return None

        inner, at_break = [], []   # row boundaries inside a page: ruled?; edges drawn at a page break
        for p in placed:
            r, c, cs, rs = p[0], p[1], p[2], p[3]
            first, last = row_band(r), row_band(r + rs - 1)
            cell = out_rows[r][c]
            if not isinstance(cell, Cell) or first is None or last is None:
                continue
            x0, x1 = bounds[c], bounds[min(c + cs, ncols)]
            prev = row_band(r - 1) if r > 0 else None
            nxt = row_band(r + rs) if r + rs < nrows else None
            top_lo = prev[2] if prev and prev[0] == first[0] else first[1] - 25
            # the table's closing line may sit well below its last text (tall empty last row)
            bot_hi = nxt[1] if nxt and nxt[0] == last[0] else last[2] + (60 if r + rs == nrows else 25)
            edges = {
                "top": hline(first[0], top_lo, first[1], x0, x1),
                "bottom": hline(last[0], last[2], bot_hi, x0, x1),
                "left": vline(first[0], x0, first[1], first[2]) if first[0] == last[0] else vline(first[0], x0, first[1], first[2]),
                "right": vline(first[0], x1, first[1], first[2]),
            }
            # an empty row between two rows: its gap holds its top and bottom rules, so the
            # neighbours take the first / last rule of that gap, not whatever sits in a sliver
            if r not in band and rs == 1:
                edges["top"], edges["bottom"] = gap(first[0], first[1], first[2], x0, x1)
            if nxt and nxt[0] == last[0] and r + rs not in band:
                edges["bottom"] = gap(last[0], nxt[1], nxt[2], x0, x1)[0] or edges["bottom"]
            if prev and prev[0] == first[0] and r - 1 not in band:
                g = gap(first[0], prev[1], prev[2], x0, x1)
                edges["top"] = g[1] if g[0] else edges["top"]
            # merged rows: restart cell takes top/sides, the last row's cell takes the bottom
            cell.borders = {k: v for k, v in edges.items() if k != "bottom" or rs == 1}
            for k in range(1, rs):
                cont = out_rows[r + k][c]
                if isinstance(cont, Cell):
                    cont.borders = {"left": edges["left"], "right": edges["right"]}
                    if k == rs - 1:
                        cont.borders["bottom"] = edges["bottom"]
            holder = cell.borders if rs == 1 else (out_rows[r + rs - 1][c].borders
                                                   if isinstance(out_rows[r + rs - 1][c], Cell) else {})
            if nxt and nxt[0] == last[0] and r + rs in band and r in band:
                inner.append(bool(edges["bottom"]))
            elif nxt and nxt[0] != last[0]:
                at_break.append((holder, "bottom"))
            if prev and prev[0] != first[0]:
                at_break.append((cell.borders, "top"))
        # Word closes a table at the foot of each page and reopens it on the next; in a table
        # with no lines between its rows those are page-break artefacts, not borders
        if inner and sum(inner) < 0.5 * len(inner):
            for d, k in at_break:
                d.pop(k, None)
        row_h = self._row_heights(page_rules, band, row_band, bounds, nrows)
        # rows without text take the sides of the cell above; the table's last row also
        # takes over the closing line underneath it
        for r in range(nrows):
            for c, cell in enumerate(out_rows[r]):
                if isinstance(cell, Cell) and cell.borders is None and cell.vmerge != "continue" and r > 0:
                    above = out_rows[r - 1][c]
                    if isinstance(above, Cell) and above.borders is not None:
                        cell.borders = {"left": above.borders.get("left"), "right": above.borders.get("right")}
                        if row_h and row_h[r] and not any(k in band for k in range(r, nrows)):
                            cell.borders["bottom"] = above.borders.get("bottom") or above.borders.get("left")
                        elif r == nrows - 1:
                            if above.borders.get("bottom"):
                                cell.borders["bottom"] = above.borders.pop("bottom")
                            else:
                                ref = row_band(r - 1)
                                if ref:
                                    x0, x1 = bounds[c], bounds[min(c + cell.span, ncols)]
                                    cell.borders["bottom"] = hline(ref[0], ref[2], ref[2] + 60, x0, x1)

        return row_h

    @staticmethod
    def _valign(out_rows, placed):
        """A cell whose text sits in the middle (or at the foot) of a taller row, as a label beside
        a value running over several lines, is aligned that way in Word too."""
        ext = {}
        for p in placed:
            txt = [i for i in p[6] if hasattr(i, "text") and i.text.strip()]
            if txt and p[3] == 1 and len({i.page for i in txt}) == 1:
                ext[id(p)] = (min(i.top for i in txt), max(i.bottom for i in txt))
        rows = {}
        for p in placed:
            if id(p) in ext:
                t, b = ext[id(p)]
                rt, rb = rows.get(p[0], (t, b))
                rows[p[0]] = (min(rt, t), max(rb, b))
        for p in placed:
            cell = out_rows[p[0]][p[1]]
            if id(p) not in ext or not isinstance(cell, Cell):
                continue
            (t, b), (rt, rb) = ext[id(p)], rows[p[0]]
            if b - t < 0.7 * (rb - rt) and t - rt > 4:
                if abs((t + b) / 2 - (rt + rb) / 2) < 3:
                    cell.valign = "center"
                elif rb - b < 3:
                    cell.valign = "bottom"

    @staticmethod
    def _row_heights(page_rules, band, row_band, bounds, nrows):
        """Each row's height as drawn: from the rule above its text to the rule below it (the
        PDF's cell padding), for rows with both rules on one page; else 0 (Word sizes the row)."""
        x0, x1 = bounds[0], bounds[-1]

        def rule_ys(pg, ylo, yhi):   # dark rules across part of the table between ylo and yhi
            return sorted(y for y, a, b, color, w in page_rules(pg)[0] if ylo - 1 <= y <= yhi + 1
                          and min(b, x1) - max(a, x0) >= 20 and (color or "000000") != "FFFFFF")
        heights = []
        for r in range(nrows):
            cur, prev, nxt = row_band(r), row_band(r - 1) if r else None, row_band(r + 1) if r + 1 < nrows else None
            h = 0.0
            last_text = max((k for k in band if k < r), default=None)
            if cur is None and last_text is not None and not any(k in band for k in range(r, nrows)):
                pg, end = band[last_text][0], band[last_text][2]
                ys = sorted({round(y, 1) for y in rule_ys(pg, end, end + 50 * (r - last_text))})
                j = r - last_text - 1
                h = ys[j + 1] - ys[j] if len(ys) > j + 1 else 0.0
            elif cur is not None:
                pg = cur[0]
                if r not in band:   # an empty row: the first and last rule of its gap
                    ys = rule_ys(pg, cur[1], cur[2])
                    h = ys[-1] - ys[0] if len(ys) > 1 else 0.0
                elif nxt is None or nxt[0] == pg:   # last on its page: it may go on on the next one
                    above = rule_ys(pg, prev[2] if prev and prev[0] == pg else cur[1] - 25, cur[1])
                    below = rule_ys(pg, cur[2], nxt[1] if nxt and nxt[0] == pg else cur[2] + 25)
                    if above and below:
                        h = below[0] - above[-1]
                    elif nxt is not None and r + 1 in band:   # no lines between the rows: their pitch
                        h = nxt[1] - cur[1]
            heights.append(round(h, 1) if h > 4 else 0.0)
        return heights if any(heights) else None

    def _header_repeats(self, head_sigs, first_page, last_page):
        """Did the source repeat the header rows on the table's continuation page?
        (Word draws repeated header rows as untagged artifacts.)"""
        if last_page <= first_page:
            return False
        norm = lambda t: re.sub(r"\s+", "", t)
        art = norm("".join(s.text for s in self.pc[first_page + 1].spans if s.art is not None))
        want = norm("".join(head_sigs).replace("|", ""))
        return bool(want) and want in art

    def _shade(self, items, x0, x1):
        """Fill colour of the painted rectangle behind a cell's first text, if any."""
        s = next((i for i in items if hasattr(i, "text") and i.text.strip()), None)
        if s is None:
            return None
        return self._shade_at(s.page, s.x0 + 0.5, s.y - s.size * 0.3, x0, x1)

    def _shade_at(self, page, px, py, x0, x1):
        """Fill colour of the smallest painted rectangle (not white) under point px, py."""
        best = None
        for rx0, ry0, rx1, ry1, color, filled in self.pc[page].rects:
            if not filled or not color or color == "FFFFFF" or rx1 - rx0 < 4 or ry1 - ry0 < 4:
                continue
            if rx0 <= px <= rx1 and ry0 <= py <= ry1 and rx1 - rx0 <= (x1 - x0) * 3 + 10:
                area = (rx1 - rx0) * (ry1 - ry0)
                if best is None or area < best[0]:
                    best = (area, color)
        return best[1] if best else None

    def _has_borders(self, page, bounds, top, items):
        """Which table edges are actually ruled: subset of top/bottom/left/right/insideH/insideV."""
        on_page = [i for i in items if i.page == page]
        if not on_page:
            return set()
        y1 = max((i.bottom if hasattr(i, "text") else i.y1) for i in on_page)
        x0, x1 = bounds[0], bounds[-1]
        tw = x1 - x0
        sides = set()
        style = collections.Counter()
        for rx0, ry0, rx1, ry1, color, _ in self.pc[page].rects:
            w, h = rx1 - rx0, ry1 - ry0
            if w <= 2.5 and h > 4 and ry1 > top - 4 and ry0 < y1 + 4:      # vertical rule
                style[(color or "000000", round(max(w, 0.25) * 4) / 4)] += 1
                x = (rx0 + rx1) / 2
                if abs(x - x0) < 4:
                    sides.add("left")
                elif abs(x - x1) < 4:
                    sides.add("right")
                elif x0 < x < x1 and any(abs(x - bx) < 4 for bx in bounds[1:-1]):
                    sides.add("insideV")
            elif h <= 2.5 and w > 4 and rx0 < x1 - 2 and rx1 > x0 + 2 and w > min(tw, 40) * 0.3:  # horizontal
                style[(color or "000000", round(max(h, 0.25) * 4) / 4)] += 1
                y = (ry0 + ry1) / 2
                if top - 8 <= y <= top + 2:
                    sides.add("top")
                elif y1 - 2 <= y <= y1 + 10:
                    sides.add("bottom")
                elif top < y < y1:
                    sides.add("insideH")
        if "insideH" in sides and sides & {"left", "right"}:
            sides |= {"top", "bottom"}   # boxed grid; the closing rule may sit on a later page
        self._border_style = style.most_common(1)[0][0] if style else ("000000", 0.5)
        return sides


def _cell_text(c):
    return "".join(b.text() for b in c.blocks if isinstance(b, Para)).strip() if isinstance(c, Cell) else ""


def _join_split_tables(blocks):
    """Word tags a table that runs over a page break as two tables, one per page, closing the
    first at the page foot and splitting the row that straddles the break. Join them back."""
    out = []
    for b in blocks:
        a = out[-1] if out else None
        if not (isinstance(a, Table) and isinstance(b, Table) and not a.float and not b.float
                and b.page0 == a.page1 + 1 and a.rows and b.rows and len(a.widths) == len(b.widths)
                and all(abs(x - y) < 2 for x, y in zip(a.widths, b.widths)) and abs(a.indent - b.indent) < 2):
            out.append(b)
            continue
        # header rows Word repeated on the new page (tagged as header or not): drop them and
        # let Word repeat them instead
        k = 0
        while k < min(3, len(b.rows) - 1, len(a.rows) - 1) and any(map(_cell_text, b.rows[k])) and \
                list(map(_cell_text, b.rows[k])) == list(map(_cell_text, a.rows[k])):
            k += 1
        rows = b.rows[k:]
        a.header_rows = max(a.header_rows, k)
        last, nxt = a.rows[-1], rows[0] if rows else None
        lined = sum(bool((c.borders or {}).get("bottom")) for r in a.rows[:-1] for c in r) >= \
            0.5 * sum(len(r) for r in a.rows[:-1]) if len(a.rows) > 1 else True
        if nxt is not None and not lined:   # no lines between rows: the break's lines are not borders
            for c in last:
                (c.borders or {}).pop("bottom", None)
            for c in nxt:
                (c.borders or {}).pop("top", None)
        if nxt is not None and _continues(last, nxt):   # second half of the row the break split
            _merge_row(last, nxt)
            rows = rows[1:]
        n = len(a.rows)
        a.rows = a.rows + rows
        if a.row_h or b.row_h:
            a.row_h = (a.row_h + [0] * n)[:n] + b.row_h[len(b.rows) - len(rows):]
        a.page1, a.bottom = b.page1, b.bottom
    for t in out:   # a table tagged as one: the row split by a page break is two rows of it
        if isinstance(t, Table) and t.page1 > t.page0:
            _join_split_rows(t)
    return out


def _continues(last, nxt):
    """nxt is the rest of row `last`: the same cells, an empty first cell under a filled one, and
    not a bold heading row under plain text (a heading starts the next group of rows)."""
    def bold(c):
        runs = [r for b in c.blocks if isinstance(b, Para) for r in b.runs if r.kind == "t" and r.text.strip()]
        return bool(runs) and all(r.fmt and r.fmt.bold for r in runs)
    def short_title(c):   # "EFFICIENCY", "General Requirements"; not "devices listed on the ..."
        t = _cell_text(c)
        return len(t.split()) <= 6 and not t[:1].islower()
    heading = all(bold(cb) and not bold(ca) and short_title(cb) for ca, cb in zip(last, nxt) if _cell_text(cb))
    return [c.span for c in last] == [c.span for c in nxt] and not any(c.vmerge for c in last + nxt) \
        and bool(_cell_text(last[0])) and not _cell_text(nxt[0]) and any(map(_cell_text, nxt)) and not heading


def _merge_row(last, nxt):
    for ca, cb in zip(last, nxt):
        ca.blocks = [x for x in ca.blocks if _inked(x)] + [x for x in cb.blocks if _inked(x)] or ca.blocks[:1]
        if ca.borders is not None and cb.borders is not None:
            ca.borders["bottom"] = cb.borders.get("bottom")


def _join_split_rows(t):
    """Rows of one table on either side of a page break, where the second starts on a later page
    than the first ends and continues it (empty first cell): one row again. The page change keeps
    sub-rows with an empty first cell ("Make", "Model" under an item) apart."""
    def pages(row):
        ps = [(b.page0, b.page1) for c in row for b in c.blocks if isinstance(b, Para) and _inked(b)]
        return (min(p[0] for p in ps), max(p[1] for p in ps)) if ps else None
    r = 0
    while r + 1 < len(t.rows):
        a, b = pages(t.rows[r]), pages(t.rows[r + 1])
        if a and b and b[0] > a[1] and _continues(t.rows[r], t.rows[r + 1]):
            _merge_row(t.rows[r], t.rows[r + 1])
            del t.rows[r + 1]
            if r + 1 < len(t.row_h):
                del t.row_h[r + 1]
            continue
        r += 1


def _drop_inner_blanks(blocks):
    """Empty paragraphs lying inside a table's area on the page (blank lines Word tags beside the
    rows of a table that runs over a page break) would push the text after the table down."""
    out, t = [], None   # t: the last table, while only empty paragraphs have followed it
    for b in blocks:
        if isinstance(b, Table):
            t = b
        elif t is not None and isinstance(b, Para) and not _inked(b):
            if b.page0 == t.page1 and b.bottom <= t.bottom + 6 and (t.page0 < b.page0 or b.top >= t.top - 2):
                continue
        else:
            t = None
        out.append(b)
    return out
