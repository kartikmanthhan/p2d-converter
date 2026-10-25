"""Tagged PDFs: Table/TR/TH/TD structure elements -> Word tables. Rebuilds column bounds and cell
borders from the drawn rules, and repairs merged cells that Word exported without span info."""
import collections
import re

from ..model import Cell, Para, Table
from .common import _inked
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
            for b in blocks:
                if isinstance(b, Para):
                    b.before = 0.0
            out_rows[r][c] = Cell(blocks, cs, "restart" if rs > 1 else None, rows[r][0])
            out_rows[r][c].shade = self._shade(items, bounds[c], bounds[min(c + cs, ncols)])
            for dr in range(1, rs):
                if r + dr < nrows:
                    out_rows[r + dr][c] = Cell([], cs, "continue")
            for dc in range(1, cs):
                for dr in range(rs):
                    if r + dr < nrows:
                        out_rows[r + dr][c + dc] = "skip"
        self._cell_borders(out_rows, placed, bounds, ncols, nrows)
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
            pg = min(i.page for i in txt)
            t, b = min(i.top for i in txt if i.page == pg), max(i.bottom for i in txt if i.page == pg)
            o = band.get(p[0])
            band[p[0]] = (pg, t, b) if o is None or (pg, t) < (o[0], o[1]) else (o[0], o[1], max(o[2], b) if o[0] == pg else o[2])
        if not band:
            return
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

        def hline(pg, ylo, yhi, x0, x1):
            best = None
            for y, a, b, color, w in page_rules(pg)[0]:
                if ylo - 1 <= y <= yhi + 1:
                    cover = min(b, x1) - max(a, x0)
                    if cover >= 0.6 * (x1 - x0) and (best is None or cover > best[0]):
                        best = (cover, color, w)
            return best[1:] if best else None

        def vline(pg, x, ytop, ybot):
            near = [(a, b, color, w) for vx, a, b, color, w in page_rules(pg)[1] if abs(vx - x) < 3.5]
            cover = sum(max(0.0, min(b, ybot) - max(a, ytop)) for a, b, _, _ in near)
            if near and cover >= 0.5 * max(ybot - ytop, 1):
                _, _, color, w = max(near, key=lambda n: min(n[1], ybot) - max(n[0], ytop))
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
            # merged rows: restart cell takes top/sides, the last row's cell takes the bottom
            cell.borders = {k: v for k, v in edges.items() if k != "bottom" or rs == 1}
            for k in range(1, rs):
                cont = out_rows[r + k][c]
                if isinstance(cont, Cell):
                    cont.borders = {"left": edges["left"], "right": edges["right"]}
                    if k == rs - 1:
                        cont.borders["bottom"] = edges["bottom"]
        # rows without text take the sides of the cell above; the table's last row also
        # takes over the closing line underneath it
        for r in range(nrows):
            for c, cell in enumerate(out_rows[r]):
                if isinstance(cell, Cell) and cell.borders is None and cell.vmerge != "continue" and r > 0:
                    above = out_rows[r - 1][c]
                    if isinstance(above, Cell) and above.borders is not None:
                        cell.borders = {"left": above.borders.get("left"), "right": above.borders.get("right")}
                        if r == nrows - 1:
                            if above.borders.get("bottom"):
                                cell.borders["bottom"] = above.borders.pop("bottom")
                            else:
                                ref = row_band(r - 1)
                                if ref:
                                    x0, x1 = bounds[c], bounds[min(c + cell.span, ncols)]
                                    cell.borders["bottom"] = hline(ref[0], ref[2], ref[2] + 60, x0, x1)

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
        best = None
        px, py = s.x0 + 0.5, s.y - s.size * 0.3
        for rx0, ry0, rx1, ry1, color, filled in self.pc[s.page].rects:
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
