"""The spreadsheet grid: a custom-painted view over a Document that can hold billions of rows.

Only the visible rows are fetched (Document.get_block). Selection is kept in absolute view positions, so it
survives scrolling. Excel behaviour: active cell + range, fill handle (drag or double-click), in-cell editor,
point mode (click cells while typing a formula to insert references), coloured reference highlights,
Ctrl+Enter, copy marquee, column resize/auto-fit, zoom, frozen headers.
"""
from __future__ import annotations

import bisect
import re
from decimal import ROUND_HALF_UP, Context, Decimal

import polars as pl
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QPainter, QPen, QPolygon
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QLineEdit

from cellrefs import shift_formula
from engine import edit_text, is_numeric
from formula import BRACKET, col_letter, column_ref, letters_to_index
from formula_ui import FormulaAssist, can_insert_reference, formula_start
from i18n import tr
from ui_kit import THEME

ROW_H, HDR_H, DEF_W = 22, 40, 100
_REF = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)(?::\$?([A-Z]{1,3})\$?(\d+))?|(?<![A-Z\[])\$?([A-Z]{1,3}):\$?([A-Z]{1,3})(?![\w(])")
_NUM = re.compile(r"^-?[\d,]*\.?\d+(e[+-]?\d+)?$", re.I)
_ROUND = Context(prec=400, rounding=ROUND_HALF_UP)


# ------------------------------------------------------------------ number formats (display only)
def format_number(text: str, fmt: dict | None) -> str:
    if not fmt or fmt.get("kind", "general") == "general" or not text or not _NUM.match(text):
        return text
    try:
        v = Decimal(text.replace(",", ""))              # (exact: long numbers keep their digits, 2.5 becomes 3)
        k, dec = fmt.get("kind"), int(fmt.get("dec", 2))
        if k == "scientific":
            return f"{float(v):.{dec}E}"
        v = _ROUND.quantize(v * 100 if k == "percent" else v, Decimal(1).scaleb(-dec))
    except ArithmeticError:
        return text
    s = f"{v:,.{dec}f}" if k == "percent" or fmt.get("sep", True) else f"{v:.{dec}f}"
    if k == "percent":
        return s + "%"
    if k == "currency":
        sym = fmt.get("sym", "€")
        return f"{s} {sym}" if sym == "€" else f"{sym}{s}" if not s.startswith("-") else f"-{sym}{s[1:]}"
    return s


def _type_tag(dtype) -> str:
    s = str(dtype)
    if s.startswith(("Int", "UInt")):
        return "123"
    if s.startswith(("Float", "Decimal")):
        return "1.2"
    if s.startswith("Date") and "time" not in s.lower():
        return "date"
    if s.startswith("Datetime"):
        return "time"
    if s.startswith("Bool"):
        return "T/F"
    return "abc"


def toggle_absolute(edit):
    """F4 cycles the reference at the cursor: A1 → $A$1 → A$1 → $A1 → A1."""
    t, pos = edit.text(), edit.cursorPosition()
    for m in re.finditer(r"\$?[A-Za-z]{1,3}\$?\d+", t):
        if m.start() <= pos <= m.end():
            a, letters, b, num = re.match(r"(\$?)([A-Za-z]+)(\$?)(\d+)", m.group(0)).groups()
            nxt = {("", ""): ("$", "$"), ("$", "$"): ("", "$"), ("", "$"): ("$", ""), ("$", ""): ("", "")}[(a, b)]
            new = f"{nxt[0]}{letters}{nxt[1]}{num}"
            edit.setText(t[:m.start()] + new + t[m.end():])
            edit.setCursorPosition(m.start() + len(new))
            return True
    return False


# ------------------------------------------------------------------ in-cell editor
class CellEditor(QLineEdit):
    finished = Signal(str, str)      # text, how: down / up / right / left / stay / block
    cancelled = Signal()

    def __init__(self, grid):
        super().__init__(grid.viewport())
        self.grid = grid
        self.setObjectName("CellEditor")
        self.setFrame(False)
        self.hide()
        self.enter_mode = True          # started by typing: arrow keys finish the entry
        self.assist = FormulaAssist(self)
        self.textChanged.connect(self._grow)
        self.textEdited.connect(lambda *_: setattr(grid, "point_span", None))
        self.textChanged.connect(lambda *_: grid.viewport().update())

    def begin(self, rect: QRect, text: str, enter_mode: bool):
        self.enter_mode = enter_mode
        self._base = QRect(rect)
        self.setGeometry(rect.adjusted(2, 2, -1, -1))
        self.setText(text)
        self.setCursorPosition(len(text))
        self.show()
        self.setFocus()
        self._grow()
        self.textEdited.emit(text) if enter_mode and formula_start(text) else None

    def _grow(self):
        if not self.isVisible():
            return
        fm = self.fontMetrics()
        need = fm.horizontalAdvance(self.text() + "WW")
        maxw = self.grid.viewport().width() - self._base.x() - 4
        w = max(self._base.width() - 3, min(need, maxw))
        self.resize(w, self._base.height() - 3)

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers()
        if self.grid.editor_parked() and k not in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
            self.grid.ensure_visible(*self.grid.active)      # typing into a cell scrolled out of view
            self.grid._move_editor()
        if self.assist.comp.popup().isVisible() and k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Up,
                                                          Qt.Key_Down, Qt.Key_Escape):
            e.ignore()
            return
        if k in (Qt.Key_Return, Qt.Key_Enter):
            if mods & Qt.ControlModifier:
                self.finished.emit(self.text(), "block")
            elif mods & Qt.AltModifier:
                return
            else:
                self.finished.emit(self.text(), "up" if mods & Qt.ShiftModifier else "down")
            return
        if k == Qt.Key_Tab:
            self.finished.emit(self.text(), "right")
            return
        if k == Qt.Key_Backtab:
            self.finished.emit(self.text(), "left")
            return
        if k == Qt.Key_Escape:
            self.cancelled.emit()
            return
        if k == Qt.Key_F2:
            self.enter_mode = not self.enter_mode
            self.grid.main.update_mode()
            return
        if k == Qt.Key_F4:
            self._toggle_abs()
            return
        if self.enter_mode and k in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and not mods:
            if formula_start(self.text()) and can_insert_reference(self.text(), self.cursorPosition()) \
                    or self.grid.point_span:
                self.grid.point_key(k)
                return
            self.finished.emit(self.text(), {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left",
                                             Qt.Key_Right: "right"}[k])
            return
        super().keyPressEvent(e)

    def _toggle_abs(self):
        toggle_absolute(self)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if e.reason() in (Qt.PopupFocusReason, Qt.ActiveWindowFocusReason):
            return
        QTimer.singleShot(0, self._maybe_commit)

    def _maybe_commit(self):
        fw = QApplication.focusWidget()
        if not self.isVisible() or fw is self or fw is self.grid or fw is self.grid.viewport():
            return
        if fw is not None and fw is getattr(self.grid.main, "formula_bar", None):
            return
        if self.assist.comp.popup().isVisible():
            return
        self.finished.emit(self.text(), "stay")


# ------------------------------------------------------------------ the grid
class GridView(QAbstractScrollArea):
    selection_changed = Signal()
    current_changed = Signal()

    def __init__(self, sheet):
        super().__init__()
        self.sheet = sheet
        self.main = sheet.main
        self.setFocusPolicy(Qt.StrongFocus)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.zoom = 1.0
        self.colw: dict[str, int] = {}
        self.formats: dict[str, dict] = {}
        self.top = 0
        self.hx = 0
        self.frozen_cols = 0             # first columns that do not scroll (View ▸ Freeze)
        self.frozen_rows = 0             # first rows that do not scroll (Freeze Panes)
        self.extra = []                  # more selected blocks from Ctrl+click: [((r0, c0, r1, c1), mode)]
        self.summary_on = False          # the summary row under the headers (View ▸ Summary row)
        self.summary: dict[str, str] = {}   # column name -> function key (sum, avg, …)
        self._sum_vals: dict[str, object] = {}
        self._sum_sig = None
        self._sum_gen = 0
        self._sum_worker = None
        self._cf = None
        self._styles = None
        self.hidden: set[str] = set()    # hidden column names
        self.active = (0, 0)
        self.ext = (0, 0)
        self.mode = "cells"              # cells / cols / rows / all
        self.copy_block = None
        self.fill_to = None
        self.drag = None
        self.drag_start = None
        self.resize_col = None
        self.point_span = None           # (start, end) of the reference inserted by point mode
        self.point_cell = None
        self.hover_handle = False
        self._page = None
        self._exact = (None, -1, [])     # the selected row with all digits (see entry_text)
        self._sized = False
        self.editor = CellEditor(self)
        self.editor.finished.connect(self._editor_finished)
        self.editor.cancelled.connect(self.cancel_edit)
        self.autoscroll = QTimer(self)
        self.autoscroll.setInterval(40)
        self.autoscroll.timeout.connect(self._autoscroll_tick)
        self.verticalScrollBar().valueChanged.connect(self._vscrolled)
        self.horizontalScrollBar().valueChanged.connect(self._hscrolled)
        self.cum = [0]
        self._metrics()

    # ================================================================ geometry
    @property
    def doc(self):
        return self.sheet.doc

    def _metrics(self):
        z = self.zoom
        base = QApplication.font()
        self.f_cell = QFont(base)
        self.f_cell.setPointSizeF(max(5.0, (base.pointSizeF() if base.pointSizeF() > 0 else 9) * z * 1.05))
        self.f_hdr = QFont(self.f_cell)
        self.f_hdr.setBold(True)
        self.f_small = QFont(self.f_cell)
        self.f_small.setPointSizeF(max(4.0, self.f_cell.pointSizeF() * 0.82))
        self.fm = QFontMetrics(self.f_cell)
        self.rh = max(12, round(ROW_H * z))
        self.hh0 = max(26, round(HDR_H * z))
        self.sbh = max(18, self.rh) if getattr(self, "summary_on", False) else 0
        self.hh = self.hh0 + self.sbh
        digits = len(f"{max(1, self.doc.n_rows):,}") if self.doc else 4
        self.rhw = max(46, QFontMetrics(self.f_small).horizontalAdvance("9" * digits + ",") + 18)
        self.editor.setFont(self.f_cell)

    def col_width(self, c):
        name = self.doc.columns[c]
        if name in self.hidden:
            return 0
        return max(8, round(self.colw.get(name, DEF_W) * self.zoom))

    # ---- vertical geometry with frozen rows: screen slot i shows row i (i < F) or row stop + i - F
    def nfrows(self):
        if not self.frozen_rows:
            return 0
        return max(0, min(self.frozen_rows, self.doc.n_rows - 1, self.full_visible_rows() - 2))

    @property
    def stop(self):
        """First scrolled row shown below the frozen rows (the same as top when nothing is frozen)."""
        return self.top + self.nfrows()

    def slot_of(self, pos):
        F = self.nfrows()
        if pos < F:
            return pos
        st = self.top + F
        return F + pos - st if pos >= st else None

    def pos_of_slot(self, i):
        F = self.nfrows()
        return i if i < F else self.top + F + (i - F)

    def _slot_top(self, r):
        F = self.nfrows()
        return r if r < F else F + max(r, self.top + F) - (self.top + F)

    def _slot_bottom(self, r):
        F = self.nfrows()
        return r + 1 if r < F else F + max(r + 1, self.top + F) - (self.top + F)

    # ---- horizontal geometry with frozen columns
    def nfrozen(self):
        return max(0, min(self.frozen_cols, len(self.cum) - 1))

    def frozen_edge(self):
        return self.rhw + self.cum[self.nfrozen()]

    def xpos(self, i):
        """Screen x of the left edge of column i (i == n_cols: right edge of the last one)."""
        i = max(0, min(i, len(self.cum) - 1))
        k = self.nfrozen()
        return self.rhw + self.cum[i] - (0 if i < k else self.hx)

    def content_x(self, x):
        k = self.nfrozen()
        if x < self.rhw + self.cum[k]:
            return x - self.rhw
        return x - self.rhw + self.hx

    def _cum(self):
        cum = [0]
        for c in range(self.doc.n_cols):
            cum.append(cum[-1] + self.col_width(c))
        return cum

    def full_visible_rows(self):
        return max(1, (self.viewport().height() - self.hh) // self.rh)

    def visible_rows(self):
        return self.full_visible_rows()

    def _update_scrollbars(self):
        vb = self.verticalScrollBar()
        vis = self.full_visible_rows()
        vb.blockSignals(True)
        vb.setRange(0, max(0, self.doc.n_rows - vis))
        vb.setPageStep(vis)
        vb.setSingleStep(1)
        self.top = min(self.top, vb.maximum())
        vb.setValue(self.top)
        vb.blockSignals(False)
        hb = self.horizontalScrollBar()
        self.cum = self._cum()
        k = max(0, min(self.frozen_cols, len(self.cum) - 1))
        avail = max(1, self.viewport().width() - self.rhw - self.cum[k])
        hb.blockSignals(True)
        hb.setRange(0, max(0, self.cum[-1] - self.cum[k] - avail + 40))
        hb.setPageStep(avail)
        hb.setSingleStep(max(20, round(40 * self.zoom)))
        self.hx = min(self.hx, hb.maximum())
        hb.setValue(self.hx)
        hb.blockSignals(False)

    def _vscrolled(self, v):
        self.top = v
        self._page = None
        self.viewport().update()
        self._move_editor()

    def _hscrolled(self, v):
        self.hx = v
        self.viewport().update()
        self._move_editor()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._page = None
        self._update_scrollbars()

    def cell_rect(self, pos, c) -> QRect:
        self._sync_cols()
        c = max(0, min(c, len(self.cum) - 2))
        x = self.xpos(c)
        sl = self.slot_of(pos)
        y = self.hh + (sl if sl is not None else -100000) * self.rh
        return QRect(x, y, self.cum[c + 1] - self.cum[c], self.rh)

    def col_at(self, x):
        self._sync_cols()
        if x < self.rhw:
            return -1
        cx = self.content_x(x)
        i = bisect.bisect_right(self.cum, cx) - 1
        return min(i, self.doc.n_cols - 1) if i < self.doc.n_cols else self.doc.n_cols - 1

    def row_at(self, y):
        if y < self.hh:
            return self.stop - 1
        return self.pos_of_slot((y - self.hh) // self.rh)

    def hit(self, p: QPoint):
        x, y = p.x(), p.y()
        if x < self.rhw and y < self.hh:
            return "corner", -1, -1
        if self.sbh and self.hh0 <= y < self.hh:
            return "summary", -1, self.col_at(x)
        if y < self.hh:
            return "colhdr", -1, self.col_at(x)
        if x < self.rhw:
            return "rowhdr", self.clamp_row(self.row_at(y)), -1
        return "cell", self.clamp_row(self.row_at(y)), max(0, self.col_at(x))

    def clamp_row(self, r):
        return max(0, min(r, self.doc.n_rows - 1))

    def clamp_col(self, c):
        return max(0, min(c, self.doc.n_cols - 1))

    # ================================================================ data
    def _sync_cols(self):
        """The column list can change under us (a background task added/removed columns, a refresh swapped the
        document): keep the column positions in step before using them."""
        if len(self.cum) != self.doc.n_cols + 1:
            self._update_scrollbars()

    def page(self):
        n = self.full_visible_rows() + 2
        ncols = self.doc.n_cols
        busy = getattr(self.main, "_busy", False) and getattr(self.main, "_busy_doc", None) in (None, self.doc)
        if busy and self._page is not None:
            return self._page            # the document is being changed in the background: show the last page
        F = self.nfrows()
        key = (self.top, F)
        if self._page is None or self._page[0] != key or self._page[1] < n or \
                (self._page[2] and len(self._page[2][0]) != ncols):
            if not self.doc.n_rows:
                rows, rids, edited = [], [], set()
            elif F:
                rows, rids, edited = self.doc.get_block(0, F)
                r2, i2, e2 = self.doc.get_block(self.top + F, max(1, n - F))
                rows, rids = rows + r2, rids + i2
                edited = set(edited) | {(r + F, c) for r, c in e2}
            else:
                rows, rids, edited = self.doc.get_block(self.top, n)
            self._page = (key, n, rows, rids, edited, self._formula_cells(rids))
        return self._page

    def _formula_cells(self, rids):
        out = set()
        regions = getattr(self.doc, "regions", None)
        if not regions or not rids:
            return out
        cols = self.doc.columns
        s = pl.Series(rids, dtype=pl.UInt32)
        for r in regions:
            if r["col"] not in cols:
                continue
            ci = cols.index(r["col"])
            mask = s.is_in(r["rids"].implode()).to_list()
            out.update((i, ci) for i, m in enumerate(mask) if m)
        return out

    # ---- conditional formatting (evaluated in the background, looked up per visible row)
    def _cf_start(self):
        from autofilter import _Run
        rules = [dict(r) for r in (getattr(self.doc, "cond_formats", None) or [])]
        if not rules:
            self._cf, self._styles = None, None
            return
        if getattr(self.main, "_busy", False):
            QTimer.singleShot(400, self._cf_start)
            return
        token = object()
        self._cf_token = token
        doc = self.doc
        job = _Run(lambda: __import__("condfmt").evaluate(doc, rules))
        self._cf_job = job

        def done(res):
            if getattr(self, "_cf_token", None) is token:
                self._cf, self._styles = (rules, res), None
                self.viewport().update()
        job.sig.done.connect(done)
        job.sig.fail.connect(lambda m: None)
        from PySide6.QtCore import QThreadPool
        QThreadPool.globalInstance().start(job)

    # ---- column quality bars (valid / empty / error), like Power Query's
    def _quality(self):
        """{column: (valid, empty, error) shares} for the bars under the headers, computed in the background."""
        if not getattr(self.main, "quality_on", False):
            return None
        key = (getattr(self.doc, "data_stamp", None), id(self.doc), self.doc.filter_text,
               tuple(map(tuple, self.doc.sort_spec or [])), self.doc.n_cols)
        q = getattr(self, "_q", None)
        if q is not None and q[0] == key:
            return q[1]
        if getattr(self, "_q_key", None) != key and not (getattr(self.main, "_busy", False)
                                                         and getattr(self.main, "_busy_doc", None) in (None, self.doc)):
            self._q_key = key
            from autofilter import _Run
            from PySide6.QtCore import QThreadPool
            doc = self.doc
            job = _Run(lambda: __import__("analysis").column_quality(doc))
            self._q_job = job

            def done(res, key=key):
                if getattr(self, "_q_key", None) == key:
                    self._q = (key, res)
                    self.viewport().update()
            job.sig.done.connect(done)
            job.sig.fail.connect(lambda m: None)
            QThreadPool.globalInstance().start(job)
        return q[1] if q is not None else None

    def _page_styles(self, pg):
        """Styles of the cells on the page: manual formatting first, conditional-format rules on top."""
        import cellstyle
        cfst = self._cf_page_styles(pg)
        doc = self.doc
        if not cellstyle.has_styles(doc):
            return cfst
        key = (pg[0], len(pg[3]), getattr(doc, "style_ver", 0), id(cfst))
        cache = getattr(self, "_mstyles", None)
        if cache is not None and cache[0] == key:
            return cache[1]
        merged = cellstyle.page_styles(doc, pg[3])
        for k, v in cfst.items():
            merged[k] = {**merged.get(k, {}), **v}
        self._mstyles = (key, merged)
        return merged

    def _font_for(self, st):
        if not st or not (st.get("bold") or st.get("italic") or st.get("underline")):
            return self.f_cell
        key = (bool(st.get("bold")), bool(st.get("italic")), bool(st.get("underline")), self.f_cell.pointSizeF())
        cache = self.__dict__.setdefault("_font_cache", {})
        f = cache.get(key)
        if f is None:
            f = QFont(self.f_cell)
            f.setBold(key[0])
            f.setItalic(key[1])
            f.setUnderline(key[2])
            cache[key] = f
        return f

    def _fitted(self, txt, width, font, number):
        """What of a text fits into a cell: numbers are never cut (that would be another number) but shown as ###."""
        if "\n" in txt or "\r" in txt:
            txt = " ".join(txt.splitlines())
        fm = self.fm if font is self.f_cell else QFontMetrics(font)
        if fm.horizontalAdvance(txt) <= width:
            return txt
        return "#" * max(1, width // max(1, fm.horizontalAdvance("#"))) if number else \
            fm.elidedText(txt, Qt.ElideRight, width)

    def _cf_page_styles(self, pg):
        cf = getattr(self, "_cf", None)
        if not cf:
            return {}
        cache = getattr(self, "_styles", None)
        if cache is not None and cache[0] == (pg[0], len(pg[3])) and cache[1] is cf:
            return cache[2]
        import condfmt
        rules, res = cf
        cols = self.doc.columns
        rids = pg[3]
        st = {}
        for i in reversed(range(len(rules))):          # the first rule wins, like Excel
            r = rules[i]
            if i not in res or r["col"] not in cols:
                continue
            ci = cols.index(r["col"])
            vals = condfmt.lookup(res[i], rids)
            kind = condfmt.TYPES.get(r["type"], ("", 0, 0, "bool"))[3]
            for j, v in enumerate(vals):
                if v is None or v is False:
                    continue
                cur = st.setdefault((j, ci), {})
                if kind == "bool":
                    cur.update(r.get("style") or {})
                elif kind == "scale":
                    cur["bg"] = condfmt.scale_color(r.get("colors") or condfmt.SCALES[0][1], float(v))
                else:
                    cur["bar"] = (float(v), (r.get("colors") or ["#638ec6"])[0])
        self._styles = ((pg[0], len(rids)), cf, st)
        return st

    def invalidate(self, relayout=True):
        self._page = None
        self._cf_start()
        if relayout:
            self._metrics()
            self._update_scrollbars()
        self.active = (self.clamp_row(self.active[0]), self.clamp_col(self.active[1]))
        self.ext = (self.clamp_row(self.ext[0]), self.clamp_col(self.ext[1]))
        self.viewport().update()

    def cell_text(self, pos, c):
        pg = self.page()
        local = self.slot_of(pos)
        if local is not None and 0 <= local < len(pg[2]):
            return pg[2][local][c]
        rows, _, _ = self.doc.get_block(pos, 1)
        return rows[0][c] if rows else ""

    def entry_text(self, pos, c):
        """What the user edits: the cell's formula, or its value."""
        if not (0 <= pos < self.doc.n_rows and 0 <= c < self.doc.n_cols):
            return ""
        f = self.doc.formula_at(self.doc.rid_at(pos), self.doc.columns[c])
        if f:
            return f
        busy = getattr(self.main, "_busy", False) and getattr(self.main, "_busy_doc", None) in (None, self.doc)
        if busy or not self.doc.schema[self.doc.columns[c]].is_float():
            return self.cell_text(pos, c)
        pg = self.page()                           # the grid rounds long decimals; here all digits, like Excel
        if self._exact[0] is not pg or self._exact[1] != pos:
            self._exact = (pg, pos, self.doc.get_block(pos, 1, edit_text)[0])
        rows = self._exact[2]
        return rows[0][c] if rows else ""

    def auto_size(self, cols=None, force=False):
        pg = self.page()
        fmh = QFontMetrics(self.f_hdr)
        for c in (cols if cols is not None else range(min(self.doc.n_cols, 400))):
            name = self.doc.columns[c]
            if name in self.colw and not force:
                continue
            w = fmh.horizontalAdvance(("ƒ " if name in self.doc.formulas else "") + name) + (66 if getattr(self.sheet, "autofilter", False) else 44)
            for row in pg[2][:200]:
                w = max(w, self.fm.horizontalAdvance(format_number(row[c], self.formats.get(name))) + 14)
            self.colw[name] = int(max(56, min(w / self.zoom, 360)))
        self._update_scrollbars()

    # ================================================================ selection API (positions are view rows)
    def block(self):
        r0, r1 = sorted((self.active[0], self.ext[0]))
        c0, c1 = sorted((self.active[1], self.ext[1]))
        if self.mode in ("cols", "all"):
            r0, r1 = 0, max(0, self.doc.n_rows - 1)
        if self.mode in ("rows", "all"):
            c0, c1 = 0, max(0, self.doc.n_cols - 1)
        return r0, c0, r1, c1

    def block_size(self):
        r0, c0, r1, c1 = self.block()
        return r1 - r0 + 1, c1 - c0 + 1

    def set_selection(self, active, ext=None, mode="cells", ensure=True, keep_extra=False):
        if not self.doc.n_cols:
            return
        if not keep_extra:
            self.extra = []
        self.active = (self.clamp_row(active[0]), self.clamp_col(active[1]))
        self.ext = (self.clamp_row(ext[0]), self.clamp_col(ext[1])) if ext else self.active
        self.mode = mode
        if ensure:
            self.ensure_visible(*(self.ext if mode == "cells" else self.active))
        self.viewport().update()
        self.selection_changed.emit()
        self.current_changed.emit()

    def select_block(self, blk):
        r0, c0, r1, c1 = blk
        self.set_selection((r0, c0), (r1, c1), ensure=False)
        self.ensure_visible(r0, c0)

    def ensure_visible(self, pos, c):
        d = self.doc
        if getattr(d, "growable", False) and pos >= d.n_rows - 3 and d.grow():     # new sheets never run out of rows
            self._page = None
            self._update_scrollbars()
            self.viewport().update()
        if getattr(d, "growable", False) and c >= d.n_cols - 3 and d.grow_cols():     # ... and never out of columns
            self.invalidate()
        vis = self.full_visible_rows()
        vb = self.verticalScrollBar()
        F = self.nfrows()
        if pos < F:
            pass
        elif pos < self.top + F:
            vb.setValue(pos - F)
        elif pos >= self.top + vis:
            vb.setValue(pos - vis + 1)
        k = self.nfrozen()
        if k <= c < self.doc.n_cols:
            x0, x1 = self.cum[c] - self.cum[k], self.cum[c + 1] - self.cum[k]
            avail = self.viewport().width() - self.rhw - self.cum[k]
            hb = self.horizontalScrollBar()
            if x0 < self.hx:
                hb.setValue(x0)
            elif x1 > self.hx + avail:
                hb.setValue(min(x0, x1 - avail + 2))

    # ================================================================ painting
    def paintEvent(self, ev):
        p = QPainter(self.viewport())
        try:
            self._paint(p)
        except Exception:  # noqa: BLE001 - never let a drawing problem become a crash dialog
            import logging
            logging.getLogger("Gigarow").exception("paint")
            p.fillRect(self.viewport().rect(), QColor(THEME["empty_area"]))
            if not getattr(self, "_repaint_pending", False):
                self._repaint_pending = True

                def again():
                    self._repaint_pending = False
                    self._page = None
                    self._update_scrollbars()
                    self.viewport().update()
                QTimer.singleShot(150, again)
        finally:
            if p.isActive():
                p.end()

    def _paint(self, p):
        t = THEME
        W, H = self.viewport().width(), self.viewport().height()
        p.fillRect(0, 0, W, H, QColor(t["empty_area"]))
        doc = self.doc
        if not doc.n_cols:
            p.end()
            return
        top, n, rows, rids, edited, fcells = self.page()
        cols = doc.columns
        fcols = set(doc.formulas)
        sch = doc.schema
        nrows_vis = min(len(rows), self.full_visible_rows() + 1)
        width = min(len(cols), len(self.cum) - 1, len(rows[0]) if rows else len(cols))
        if width <= 0:
            return
        k = min(self.nfrozen(), width)
        edge = self.frozen_edge()
        groups = []                     # (columns, clip x0) – frozen columns, then the scrolled ones
        if k:
            groups.append((range(0, k), self.rhw, edge))
        s_first = max(k, self.col_at(max(edge, self.rhw)))
        s_last = min(self.col_at(W - 1), width - 1)
        if s_first <= s_last and edge < W:
            groups.append((range(s_first, s_last + 1), edge, W))
        all_cols = [c for grp in groups for c in grp[0]]
        self._painted_groups = groups
        data_bottom = self.hh + nrows_vis * self.rh
        data_right = min(W, self.xpos(len(self.cum) - 1))
        numeric = {c: is_numeric(sch[cols[c]]) for c in all_cols}
        styles = self._page_styles((top, n, rows, rids, edited, fcells))
        f_bold = QFont(self.f_cell)
        f_bold.setBold(True)
        tbl = getattr(doc, "table", None)
        band = hdr_col = None
        reg = None
        if tbl:
            import xltables
            hdr_col = QColor(xltables.colors(tbl.get("style"))[0])
            if tbl.get("banded", True):
                band = QColor(xltables.colors(tbl.get("style"))[1])
            reg = tbl.get("range")
            if reg:
                reg_cols = {cols.index(n) for n in reg["cols"] if n in cols}
                reg_rids = None
                if reg.get("rids") is not None:
                    cache = getattr(self, "_reg_cache", None)
                    if cache is None or cache[0] is not reg:
                        cache = self._reg_cache = (reg, frozenset(reg["rids"]))
                    reg_rids = cache[1]

        # --- cells
        p.save()
        p.fillRect(QRect(self.rhw, self.hh, data_right - self.rhw, data_bottom - self.hh), QColor(t["surface"]))
        tc, err = QColor(t["text"]), QColor(t["error_text"])
        fbg, ebg = QColor(t["formula_cell"]), QColor(t["edited_cell"])
        for cols_range, cx0, cx1 in groups:
            p.setClipRect(cx0, self.hh, cx1 - cx0, H - self.hh)
            for i in range(nrows_vis):
                y = self.hh + i * self.rh
                row = rows[i]
                for c in cols_range:
                    w = self.cum[c + 1] - self.cum[c]
                    if w <= 0:
                        continue
                    x = self.xpos(c)
                    st = styles.get((i, c))
                    in_hdr = False
                    if tbl and (reg is None or c in reg_cols):
                        rid_i = rids[i] if i < len(rids) else -1
                        if reg is None:
                            in_tbl, odd = True, self.pos_of_slot(i) % 2 == 1
                        else:
                            in_tbl = (rid_i in reg_rids) if reg_rids is not None else (reg["rid0"] <= rid_i <= reg["rid1"])
                            in_hdr = in_tbl and rid_i == reg["hdr"]
                            odd = (self.pos_of_slot(i) - 0) % 2 == 1
                        if in_hdr:
                            p.fillRect(x, y, w, self.rh, hdr_col)
                        elif in_tbl and band is not None and odd:
                            p.fillRect(x, y, w, self.rh, band)
                    if (i, c) in edited:
                        p.fillRect(x, y, w, self.rh, ebg)
                    elif cols[c] in fcols or (i, c) in fcells:
                        p.fillRect(x, y, w, self.rh, fbg)
                    if in_hdr:
                        st = dict(st or {}, fg="#ffffff", bold=True)
                    if st:
                        if st.get("bg"):
                            p.fillRect(x, y, w, self.rh, QColor(st["bg"]))
                        if st.get("bar") is not None:
                            bt, bc = st["bar"]
                            col = QColor(bc)
                            col.setAlpha(150)
                            p.fillRect(x + 2, y + 3, max(0, int((w - 4) * bt)), self.rh - 6, col)
                    txt = row[c]
                    if not txt:
                        continue
                    fmt = self.formats.get(cols[c])
                    if fmt:
                        txt = format_number(txt, fmt)
                    is_err = txt.startswith("#") and txt.endswith(("!", "?", "A")) and len(txt) < 9
                    right = numeric[c] or (fmt is not None and _NUM.match(row[c] or "") is not None)
                    al = st.get("align") if st else None
                    p.setPen(err if is_err else (QColor(st["fg"]) if st and st.get("fg") else tc))
                    font = self._font_for(st)
                    p.setFont(font)
                    rect = QRect(x + 4, y, w - 8, self.rh)
                    txt = self._fitted(txt, w - 8, font, right and not is_err)
                    horiz = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight}.get(al) \
                        or (Qt.AlignRight if right else Qt.AlignLeft)
                    p.drawText(rect, horiz | Qt.AlignVCenter, txt)
            # grid lines
            p.setPen(QPen(QColor(t["grid"]), 1))
            for i in range(nrows_vis + 1):
                y = self.hh + i * self.rh - 1
                p.drawLine(max(cx0, self.rhw), y, min(cx1, data_right) - 1, y)
            for c in cols_range:
                if self.cum[c + 1] > self.cum[c]:
                    x = self.xpos(c + 1) - 1
                    p.drawLine(x, self.hh, x, data_bottom - 1)
                elif c + 1 < len(self.cum) - 1:          # hidden column marker
                    x = self.xpos(c + 1)
                    p.fillRect(x - 1, self.hh, 3, data_bottom - self.hh, QColor(t["border"]))
        b_c0 = self.block()[1]
        p.setClipRect(edge if b_c0 >= k else self.rhw, self.hh, W, H - self.hh)
        self._paint_selection(p, top, nrows_vis)
        if k:
            p.setClipRect(self.rhw, self.hh, W - self.rhw, H - self.hh)
            p.setPen(QPen(QColor(t["text_muted"]), 2))
            p.drawLine(edge, self.hh, edge, H)
        if self.nfrows():
            p.setClipRect(0, self.hh, W, H - self.hh)
            p.setPen(QPen(QColor(t["text_muted"]), 2))
            yy = self.hh + self.nfrows() * self.rh - 1
            p.drawLine(0, yy, data_right, yy)
        p.restore()

        # --- headers
        for cols_range, cx0, cx1 in groups:
            self._paint_col_headers(p, cols_range, cx0, cx1)
        if self.drag == "movecol" and getattr(self, "move_gap", None) is not None:
            _, b0, _, b1 = self.block()
            shade = QColor(t["accent"])
            shade.setAlpha(40)
            x0 = self.xpos(b0)
            x1 = self.xpos(b1 + 1)
            p.fillRect(QRect(max(self.rhw, x0), 0, x1 - max(self.rhw, x0), H), shade)
            gx = self.xpos(self.move_gap)
            if gx >= self.rhw - 2:
                p.fillRect(QRect(gx - 2, 0, 4, H), QColor(t["accent"]))
        self._paint_row_headers(p, top, nrows_vis, H)
        p.fillRect(0, 0, self.rhw, self.hh, QColor(t["header"]))
        p.setPen(QColor(t["border"]))
        p.drawLine(self.rhw - 1, 0, self.rhw - 1, self.hh - 1)
        p.drawLine(0, self.hh - 1, self.rhw - 1, self.hh - 1)
        tri = QPolygon([QPoint(self.rhw - 6, self.hh - 14), QPoint(self.rhw - 6, self.hh - 6),
                        QPoint(self.rhw - 14, self.hh - 6)])
        p.setBrush(QColor(t["accent"] if self.mode == "all" else t["border"]))
        p.setPen(Qt.NoPen)
        p.drawPolygon(tri)
        if self.sbh:
            p.setPen(QColor(t["text_muted"]))
            p.setFont(self.f_hdr)
            p.fillRect(0, self.hh0, self.rhw - 1, self.sbh - 1, QColor(t["surface"]))
            p.drawText(QRect(0, self.hh0, self.rhw - 6, self.sbh), Qt.AlignVCenter | Qt.AlignRight, "Σ")
        p.end()

    def _rect_of_block(self, blk):
        r0, c0, r1, c1 = blk
        x0 = self.xpos(c0)
        x1 = self.xpos(c1 + 1)
        y0 = self.hh + self._slot_top(r0) * self.rh
        y1 = self.hh + self._slot_bottom(r1) * self.rh
        H = self.viewport().height()
        y0, y1 = max(y0, self.hh - 4), min(y1, H + 4)
        return QRect(x0, y0, x1 - x0, y1 - y0) if y1 > y0 else None

    def _paint_selection(self, p, top, nvis):
        t = THEME
        acc = QColor(t["accent"])
        for blk, _m in self.extra:
            er = self._rect_of_block(blk)
            if er is not None:
                ef = QColor(t["sel_fill"])
                ef.setAlpha(t["sel_alpha"])
                p.fillRect(er, ef)
                p.setPen(QPen(acc, 1))
                p.setBrush(Qt.NoBrush)
                p.drawRect(er.adjusted(0, 0, -1, -1))
        r0, c0, r1, c1 = self.block()
        rect = self._rect_of_block((r0, c0, r1, c1))
        if rect is not None and (r0, c0) != (r1, c1):
            fill = QColor(t["sel_fill"])
            fill.setAlpha(t["sel_alpha"])
            p.fillRect(rect, fill)
            ar = self.cell_rect(*self.active)
            p.fillRect(ar.adjusted(0, 0, -1, -1), QColor(t["surface"]))
            self._repaint_cell_text(p, *self.active)
        if rect is not None:
            p.setPen(QPen(acc, 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(rect.adjusted(0, 0, -1, -1))
            vr = self.validation_rect()
            if vr is not None:
                p.fillRect(vr, QColor(t["header"]))
                p.setPen(QPen(QColor(t["border"]), 1))
                p.drawRect(vr.adjusted(0, 0, -1, -1))
                p.setPen(QColor(t["text"]))
                p.drawText(vr, Qt.AlignCenter, "▾")
            if self.mode == "cells" and not self.editor.isVisible():
                hr = self.handle_rect()
                if hr is not None:
                    p.fillRect(hr.adjusted(-1, -1, 1, 1), QColor(t["surface"]))
                    p.fillRect(hr, acc)
        # editing a formula: coloured references + point target
        if self.editor.isVisible() or self.main.formula_bar_editing():
            text = self.editor.text() if self.editor.isVisible() else self.main.formula_bar.text()
            for k, blk in enumerate(self.refs_in(text)):
                rr = self._rect_of_block(blk)
                if rr is None:
                    continue
                col = QColor(t["ref_colors"][k % len(t["ref_colors"])])
                f2 = QColor(col)
                f2.setAlpha(28)
                p.fillRect(rr, f2)
                p.setPen(QPen(col, 2 if blk == self.point_cell else 1.5, Qt.DashLine if blk == self.point_cell else Qt.SolidLine))
                p.drawRect(rr.adjusted(0, 0, -1, -1))
        if self.copy_block is not None:
            rr = self._rect_of_block(self.copy_block)
            if rr is not None:
                pen = QPen(acc, 2, Qt.DashLine)
                pen.setDashPattern([3, 3])
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRect(rr.adjusted(1, 1, -2, -2))
        if self.fill_to is not None:
            rr = self._rect_of_block(self.fill_to)
            if rr is not None:
                pen = QPen(QColor(t["text_muted"]), 1, Qt.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawRect(rr.adjusted(0, 0, -1, -1))

    def _repaint_cell_text(self, p, pos, c):
        pg = self.page()
        local = self.slot_of(pos)
        if local is None or not (0 <= local < len(pg[2])):
            return
        raw, fmt = pg[2][local][c], self.formats.get(self.doc.columns[c])
        txt = format_number(raw, fmt)
        if not txt:
            return
        r = self.cell_rect(pos, c)
        right = is_numeric(self.doc.schema[self.doc.columns[c]]) or (fmt is not None and _NUM.match(raw) is not None)
        st = self._page_styles(pg).get((local, c))
        if st and st.get("bg"):
            p.fillRect(r.adjusted(0, 0, -1, -1), QColor(st["bg"]))
        p.setPen(QColor(st["fg"]) if st and st.get("fg") else QColor(THEME["text"]))
        font = self._font_for(st)
        p.setFont(font)
        txt = self._fitted(txt, r.width() - 8, font, right and not txt.startswith("#"))
        horiz = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight}.get(st.get("align") if st else None) \
            or (Qt.AlignRight if right else Qt.AlignLeft)
        p.drawText(r.adjusted(4, 0, -4, 0), horiz | Qt.AlignVCenter, txt)

    def validation_rect(self):
        """The little ▾ button on the active cell when its column has a drop-down list (Data validation)."""
        if self.mode != "cells" or self.editor.isVisible() or not self.doc.n_rows:
            return None
        import validation
        rule = validation.rule_for(self.doc, self.doc.columns[self.active[1]])
        if not rule or rule["type"] != "list":
            return None
        r = self.cell_rect(*self.active)
        if r.bottom() < self.hh or r.top() > self.viewport().height():
            return None
        return QRect(r.right() - 17, r.top() + 1, 16, r.height() - 3)

    def open_validation_list(self):
        import validation
        rule = validation.rule_for(self.doc, self.doc.columns[self.active[1]])
        if not rule or rule["type"] != "list":
            return
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        cur = self.cell_text(*self.active)
        for item in rule["items"][:400]:
            a = m.addAction(item)
            a.setCheckable(True)
            a.setChecked(item == cur)
            a.triggered.connect(lambda _=False, it=item: self.main.commit_entry(it, block=False))
        r = self.cell_rect(*self.active)
        m.exec(self.viewport().mapToGlobal(QPoint(r.left(), r.bottom())))

    def handle_rect(self):
        r0, c0, r1, c1 = self.block()
        F = self.nfrows()
        if not (r1 < F or self.top + F <= r1 < self.top + self.full_visible_rows() + 1):
            return None
        x = self.xpos(c1 + 1)
        y = self.hh + self._slot_bottom(r1) * self.rh
        s = max(5, round(6 * self.zoom))
        return QRect(x - s // 2 - 1, y - s // 2 - 1, s, s)

    def filter_button_rect(self, c):
        """The ▾ AutoFilter button at the right of a column header (None when filters are off)."""
        if not getattr(self.sheet, "autofilter", False):
            return None
        x = self.xpos(c + 1)
        s = max(14, round(17 * self.zoom))
        hh = self.hh0
        top_h = round(hh * 0.42)
        y = top_h + (hh - top_h - s) // 2 - 1
        return QRect(x - s - 4, y, s, s)

    def _paint_col_headers(self, p, cols_range, cx0, cx1):
        t = THEME
        doc = self.doc
        cols = doc.columns
        hh = self.hh0
        p.save()
        p.setClipRect(cx0, 0, cx1 - cx0, self.hh)
        p.fillRect(cx0, 0, cx1 - cx0, self.hh, QColor(t["header"]))
        tbl = getattr(doc, "table", None)
        tcol = None
        if tbl and not tbl.get("range"):
            import xltables
            tcol = QColor(xltables.colors(tbl.get("style"))[0])
        r0, c0, r1, c1 = self.block()
        whole = self.mode in ("cols", "all")
        sort = {c: d for c, d in (doc.sort_spec or [])}
        filt = doc.filter_text or ""
        filtered = set((getattr(doc, "col_filters", None) or {}).keys()) if filt else set()
        quality = self._quality()
        top_h = round(hh * 0.42)
        fm_small = QFontMetrics(self.f_small)
        fm_hdr = QFontMetrics(self.f_hdr)
        for c in cols_range:
            if self.cum[c + 1] <= self.cum[c]:
                continue
            x = self.xpos(c)
            w = self.cum[c + 1] - self.cum[c]
            name = cols[c]
            sel = c0 <= c <= c1
            if tcol is not None:
                p.fillRect(x, top_h, w, hh - top_h, tcol)
            if sel:
                p.fillRect(x, 0, w, hh, QColor(t["accent_soft"] if not whole else t["header_sel"]))
                p.fillRect(x, hh - 2, w, 2, QColor(t["accent"]))
            p.setPen(QColor(t["header_sel_text"] if sel else t["header_text"]))
            p.setFont(self.f_small)
            p.drawText(QRect(x, 1, w, top_h), Qt.AlignCenter, col_letter(c))
            # bottom line: [ƒ] name ............ tag ▲ [▾]
            right = x + w - 6
            fb = self.filter_button_rect(c)
            if fb is not None:
                on = name in filtered
                p.setPen(QPen(QColor(t["accent"] if on else t["border"]), 1))
                p.setBrush(QColor(t["accent_soft"] if on else t["surface"]))
                p.drawRoundedRect(fb, 3, 3)
                if on:
                    from ui_kit import icon
                    icon("funnel", 16, t["accent"]).paint(p, fb.adjusted(2, 2, -2, -2))
                else:
                    p.setPen(QColor(t["text_muted"]))
                    p.drawText(fb, Qt.AlignCenter, "▾")
                p.setBrush(Qt.NoBrush)
                right = fb.left() - 4
            tag = _type_tag(doc.schema[name])
            if name in sort:
                p.setPen(QColor(t["accent"]))
                p.drawText(QRect(right - 10, top_h, 10, hh - top_h - 2), Qt.AlignCenter,
                           "▼" if sort[name] else "▲")
                right -= 12
            if fb is None and (column_ref(name) in filt or (filt and re.search(rf"\b{re.escape(col_letter(c))}\b", filt))):
                p.setPen(QColor(t["accent"]))
                p.drawText(QRect(right - 10, top_h, 10, hh - top_h - 2), Qt.AlignCenter, "⏷")
                right -= 12
            tw = fm_small.horizontalAdvance(tag)
            if w > 70:
                p.setPen(QColor(t["text_muted"]))
                p.drawText(QRect(right - tw, top_h, tw, hh - top_h - 2), Qt.AlignVCenter | Qt.AlignRight, tag)
                right -= tw + 6
            p.setFont(self.f_hdr)
            left = x + 6
            if name in doc.formulas:
                p.setPen(QColor(t["accent"]))
                p.drawText(QRect(left, top_h, 14, hh - top_h - 2), Qt.AlignVCenter | Qt.AlignLeft, "ƒ")
                left += fm_hdr.horizontalAdvance("ƒ ")
            p.setPen(QColor("#ffffff") if (tcol is not None and not sel) else QColor(t["header_sel_text"] if sel else t["text"]))
            label = fm_hdr.elidedText(" ".join(name.splitlines()), Qt.ElideRight, max(8, right - left))
            p.drawText(QRect(left, top_h, right - left, hh - top_h - 2), Qt.AlignVCenter | Qt.AlignLeft, label)
            p.setPen(QColor(t["grid"]))
            p.drawLine(x + w - 1, 4, x + w - 1, hh - 4)
            if quality and name in quality:          # valid (green) · empty (grey) · error (red)
                ok, empty, bad = quality[name]
                bx, bw, by = x + 3, max(1, w - 7), hh - 5
                p.fillRect(bx, by, bw, 3, QColor(t["grid"]))
                g = round(bw * ok)
                r_ = round(bw * bad)
                if g:
                    p.fillRect(bx, by, g, 3, QColor("#2e9e5b"))
                if r_:
                    p.fillRect(bx + bw - r_, by, r_, 3, QColor("#d1342f"))
        p.setPen(QColor(t["border"]))
        p.drawLine(cx0, hh - 1, cx1, hh - 1)
        if self.sbh:
            self._paint_summary(p, cols_range, cx0, cx1)
        p.restore()

    def _paint_summary(self, p, cols_range, cx0, cx1):
        """The summary row: one small cell per column, showing the chosen function and its value."""
        t = THEME
        y0, h = self.hh0, self.sbh
        vals = self._summary_values()
        fm = QFontMetrics(self.f_small)
        p.fillRect(cx0, y0, cx1 - cx0, h, QColor(t["surface"]))
        for c in cols_range:
            if self.cum[c + 1] <= self.cum[c]:
                continue
            x = self.xpos(c)
            w = self.cum[c + 1] - self.cum[c]
            name = self.doc.columns[c]
            fn = self.summary.get(name)
            p.setPen(QColor(t["grid"]))
            p.drawLine(x + w - 1, y0, x + w - 1, y0 + h)
            if not fn:
                p.setPen(QColor(t["text_muted"]))
                p.setFont(self.f_small)
                if w > 40:
                    p.drawText(QRect(x + 6, y0, w - 12, h), Qt.AlignVCenter | Qt.AlignLeft, "Σ ▾")
                continue
            import summary_row as SR
            raw = vals.get(name, "…")
            txt = raw if raw == "…" else SR.show(raw, fn, lambda s_, n=name: format_number(s_, self.formats.get(n)))
            lab = tr(SR.SHORT[fn])
            p.setFont(self.f_small)
            p.setPen(QColor(t["text_muted"]))
            lw = fm.horizontalAdvance(lab + " ")
            if w > lw + 40:
                p.drawText(QRect(x + 6, y0, lw, h), Qt.AlignVCenter | Qt.AlignLeft, lab)
            else:
                lw = 0
            p.setFont(self.f_hdr)
            p.setPen(QColor(t["text"]))
            fh = QFontMetrics(self.f_hdr)
            p.drawText(QRect(x + 6 + lw, y0, w - 12 - lw, h), Qt.AlignVCenter | Qt.AlignRight,
                       fh.elidedText(str(txt), Qt.ElideLeft, max(8, w - 12 - lw)))
        p.setPen(QColor(t["border"]))
        p.drawLine(cx0, y0, cx1, y0)
        p.drawLine(cx0, self.hh - 1, cx1, self.hh - 1)

    def _summary_sig(self):
        d = self.doc
        return (getattr(d, "version", 0), d.filter_text or "", d.n_rows, len(getattr(d, "undo_stack", [])),
                len(d.overlay), id(getattr(d, "base", None)), tuple(sorted(self.summary.items())),
                tuple(d.columns))

    def _summary_values(self):
        """Cached values; a background pass fills them in when the data, the filter or the functions change."""
        if not self.summary:
            return {}
        sig = self._summary_sig()
        if sig != self._sum_sig:
            self._sum_sig = sig
            self._sum_vals = {}
            self._start_summary()
        return self._sum_vals

    def _start_summary(self):
        import summary_row as SR
        doc = self.doc
        funcs = {c: f for c, f in self.summary.items() if c in doc.columns}
        if not funcs:
            return
        try:
            doc._prepare_read()
            lf = doc._filtered_lazy()
            schema = dict(doc.schema)
        except Exception:  # noqa: BLE001
            return
        self._sum_gen += 1
        gen = self._sum_gen
        if self._sum_worker is None:
            self._sum_worker = SR.Worker(self)
            self._sum_worker.done.connect(self._summary_done)
        self._sum_worker.run(gen, doc, lf, funcs, schema)

    def _summary_done(self, gen, res):
        if gen != self._sum_gen or res is None:
            return
        self._sum_vals = dict(res)
        self.viewport().update()

    def set_summary_row(self, on: bool):
        self.summary_on = bool(on)
        self._sum_sig = None
        self._metrics()
        self._page = None
        self._update_scrollbars()
        self._move_editor()
        self.viewport().update()

    def set_summary_fn(self, col: str, fn: str | None):
        if fn:
            self.summary[col] = fn
        else:
            self.summary.pop(col, None)
        self._sum_sig = None
        self.viewport().update()

    def summary_menu(self, gpos, c):
        from PySide6.QtGui import QAction
        from PySide6.QtWidgets import QMenu
        import summary_row as SR
        name = self.doc.columns[c]
        m = QMenu(self)
        cur = self.summary.get(name)
        for k, lab in SR.available(self.doc.schema[name]):
            a = QAction(tr(lab), m)
            a.setCheckable(True)
            a.setChecked(k == cur)
            a.triggered.connect(lambda _=False, k=k: self.set_summary_fn(name, k))
            m.addAction(a)
        m.addSeparator()
        none = QAction(tr("None"), m)
        none.triggered.connect(lambda: self.set_summary_fn(name, None))
        m.addAction(none)
        m.exec(gpos)

    def _paint_row_headers(self, p, top, nvis, H):
        t = THEME
        p.save()
        p.setClipRect(0, self.hh, self.rhw, H - self.hh)
        p.fillRect(0, self.hh, self.rhw, H - self.hh, QColor(t["header"]))
        r0, c0, r1, c1 = self.block()
        whole = self.mode in ("rows", "all")
        p.setFont(self.f_small)
        for i in range(nvis):
            pos = self.pos_of_slot(i)
            y = self.hh + i * self.rh
            sel = r0 <= pos <= r1
            if sel:
                p.fillRect(0, y, self.rhw, self.rh, QColor(t["header_sel"] if whole else t["accent_soft"]))
                p.fillRect(self.rhw - 2, y, 2, self.rh, QColor(t["accent"]))
            p.setPen(QColor(t["header_sel_text"] if sel else t["header_text"]))
            p.drawText(QRect(0, y, self.rhw - 8, self.rh), Qt.AlignVCenter | Qt.AlignRight, f"{pos + 1:,}")
            p.setPen(QColor(t["grid"]))
            p.drawLine(4, y + self.rh - 1, self.rhw - 1, y + self.rh - 1)
        p.setPen(QColor(t["border"]))
        p.drawLine(self.rhw - 1, self.hh, self.rhw - 1, H)
        p.restore()

    # ================================================================ references while editing
    def refs_in(self, text):
        """Cell blocks referred to by a formula, in view positions (only when the view is not re-ordered)."""
        if not text or not formula_start(text):
            return []
        doc = self.doc
        same_order = getattr(doc, "view_idx", None) is None and not doc.sort_spec and not doc.filter_text
        out = []
        body = re.sub(r'"[^"]*"', lambda m: " " * len(m.group(0)), text)
        body = re.sub(BRACKET, lambda m: " " * len(m.group(0)), body)
        for m in _REF.finditer(body.upper()):
            if m.group(5):
                c0, c1 = letters_to_index(m.group(5)), letters_to_index(m.group(6))
                if c0 < doc.n_cols:
                    out.append((0, c0, max(0, doc.n_rows - 1), min(c1, doc.n_cols - 1)))
                continue
            if not same_order:
                continue
            c0 = letters_to_index(m.group(1))
            r0 = int(m.group(2)) - 1
            c1 = letters_to_index(m.group(3)) if m.group(3) else c0
            r1 = int(m.group(4)) - 1 if m.group(4) else r0
            if c0 < doc.n_cols and r0 < doc.n_rows:
                out.append((min(r0, r1), min(c0, c1), max(r0, r1), min(max(c0, c1), doc.n_cols - 1)))
        return out

    def _ref_text(self, blk):
        r0, c0, r1, c1 = blk
        doc = self.doc
        prefix = self.main.sheet_ref_prefix(self.sheet) if self._foreign_edit() else ""
        if self.mode_point_cols:
            a, b = col_letter(c0), col_letter(c1)
            return f"{prefix}{a}:{b}"
        a = f"{col_letter(c0)}{doc.rid_at(r0) + 1}"
        if (r0, c0) == (r1, c1):
            return prefix + a
        return f"{prefix}{a}:{col_letter(c1)}{doc.rid_at(r1) + 1}"

    def _foreign_edit(self):
        """A formula is being typed on ANOTHER sheet: clicks and keys here insert Sheet!A1 references into it."""
        src = self.main.edit_sheet
        return src is not None and src is not self.sheet

    mode_point_cols = False

    def _point_target(self):
        if self._foreign_edit():
            return self.main.edit_target()
        if self.editor.isVisible():
            return self.editor
        if self.main.formula_bar_editing():
            return self.main.formula_bar
        return None

    def can_point(self):
        ed = self._point_target()
        if ed is None:
            return False
        if self.point_span and self.point_span[1] == ed.cursorPosition():
            return True
        return can_insert_reference(ed.text(), ed.cursorPosition())

    def insert_ref(self, blk, cols=False):
        ed = self._point_target()
        if ed is None:
            return
        self.mode_point_cols = cols
        ref = self._ref_text(blk)
        t = ed.text()
        if self.point_span and self.point_span[1] == ed.cursorPosition():
            s, e = self.point_span
        else:
            s = e = ed.cursorPosition()
        ed.setText(t[:s] + ref + t[e:])
        ed.setCursorPosition(s + len(ref))
        self.point_span = (s, s + len(ref))
        self.point_cell = blk
        if not self._foreign_edit():
            ed.setFocus()
        self.viewport().update()
        self.main.update_mode()

    def point_key(self, k):
        """Arrow keys in Enter mode of a formula move a reference, like Excel's point mode."""
        base = self.point_cell[:2] if self.point_cell else self.active
        r, c = base
        dr, dc = {Qt.Key_Up: (-1, 0), Qt.Key_Down: (1, 0), Qt.Key_Left: (0, -1), Qt.Key_Right: (0, 1)}[k]
        r, c = self.clamp_row(r + dr), self.clamp_col(c + dc)
        self.ensure_visible(r, c)
        self.insert_ref((r, c, r, c))

    # ================================================================ editing
    def start_edit(self, text=None, enter_mode=True):
        if not self.doc.n_rows or not self.doc.n_cols:
            return
        if self.main.read_only_blocked():
            return
        pos, c = self.active
        self.ensure_visible(pos, c)
        initial = self.entry_text(pos, c) if text is None else text
        self.point_span = self.point_cell = None
        r = self.cell_rect(pos, c)
        self.editor.begin(r, initial, enter_mode)
        self.main.editor_started(self.editor)
        self.viewport().update()

    PARKED = -20000

    def _move_editor(self):
        """Keep the editor on its cell while scrolling. When the cell scrolls out of view the editor is parked
        outside the window but stays open with the keyboard, like Excel: typing scrolls back to the cell."""
        if self.editor.isVisible():
            r = self.cell_rect(*self.active)
            self.editor._base = r
            vp = self.viewport()
            if r.bottom() > self.hh and r.right() > self.rhw and r.top() < vp.height() and r.left() < vp.width():
                self.editor.move(r.x() + 2, r.y() + 2)
            else:
                self.editor.move(self.PARKED, self.PARKED)

    def editor_parked(self) -> bool:
        return self.editor.isVisible() and self.editor.x() <= self.PARKED

    def cancel_edit(self):
        self.editor.hide()
        self.editor.assist.hide_tip()
        self.point_span = self.point_cell = None
        self.setFocus()
        self.viewport().update()
        self.main.editor_finished()

    def _editor_finished(self, text, how):
        old = self.entry_text(*self.active)
        self.editor.hide()
        self.editor.assist.hide_tip()
        self.point_span = self.point_cell = None
        self.setFocus()
        if how == "block":
            self.main.commit_entry(text, block=True)
        elif text != old:
            self.main.commit_entry(text, block=False)
        self.main.editor_finished()
        if how in ("down", "up", "right", "left"):
            self.move_in_selection(how)
        self.viewport().update()

    def move_in_selection(self, how):
        """Enter/Tab after an entry: move inside a multi-cell selection, otherwise just move."""
        r0, c0, r1, c1 = self.block()
        r, c = self.active
        if self.mode == "cells" and (r0, c0) != (r1, c1):
            if how == "down":
                r, c = (r + 1, c) if r < r1 else (r0, c + 1 if c < c1 else c0)
            elif how == "up":
                r, c = (r - 1, c) if r > r0 else (r1, c - 1 if c > c0 else c1)
            elif how == "right":
                r, c = (r, c + 1) if c < c1 else (r + 1 if r < r1 else r0, c0)
            else:
                r, c = (r, c - 1) if c > c0 else (r - 1 if r > r0 else r1, c1)
            self.active = (r, c)
            self.ensure_visible(r, c)
            self.viewport().update()
            self.current_changed.emit()
            return
        d = {"down": (1, 0), "up": (-1, 0), "right": (0, 1), "left": (0, -1)}[how]
        self.set_selection((r + d[0], c + d[1]))

    # ================================================================ keyboard
    def keyPressEvent(self, e):
        if self._foreign_edit() and self._point_target() is not None:
            self._foreign_key(e)
            return
        self._key_press(e)

    def _foreign_key(self, e):
        """Keys on a sheet while a formula is open on another sheet (Excel's cross-sheet point mode)."""
        k, mods = e.key(), e.modifiers()
        main = self.main
        if k in (Qt.Key_Return, Qt.Key_Enter):
            main.xedit_finish("block" if mods & Qt.ControlModifier else "up" if mods & Qt.ShiftModifier else "down")
        elif k == Qt.Key_Tab:
            main.xedit_finish("right")
        elif k == Qt.Key_Backtab:
            main.xedit_finish("left")
        elif k == Qt.Key_Escape:
            main.xedit_cancel()
        elif k in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right) and not (mods & (Qt.ControlModifier | Qt.ShiftModifier)):
            self.point_key(k)
            if self.point_cell:                      # the highlighted cell follows the reference, like Excel
                span = self.point_span
                self.set_selection(self.point_cell[:2])
                self.point_span = span
        elif k in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta):
            return
        elif (e.text() and e.text() >= " " and not (mods & (Qt.ControlModifier | Qt.AltModifier))) or k in (
                Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Home, Qt.Key_End, Qt.Key_F4):
            ed = main.edit_target()                 # typing goes on in the formula, like Excel: you stay on this sheet
            if ed is not None:
                QApplication.sendEvent(ed, e)
                self.viewport().update()
                main.update_mode()
        else:
            before = (self.block(), self.mode)
            self._key_press(e)                       # Ctrl+Space (column), Shift+arrows (range), Ctrl+arrows ...
            space = k == Qt.Key_Space and bool(mods & (Qt.ControlModifier | Qt.ShiftModifier))
            if ((self.block(), self.mode) != before or space) and self._point_target() is not None:
                self.insert_ref(self.block(), cols=self.mode == "cols")

    def _key_press(self, e):
        k, mods = e.key(), e.modifiers()
        ctrl, shift = bool(mods & Qt.ControlModifier), bool(mods & Qt.ShiftModifier)
        doc = self.doc
        if not doc.n_cols:
            return super().keyPressEvent(e)
        if self.editor.isVisible():
            if getattr(self, "_forwarding", False):
                e.ignore()                        # a key the editor did not use (e.g. Ctrl+Z with nothing to undo)
                return
            self._forwarding = True               # keys typed faster than the focus change
            try:
                self.editor.setFocus()
                QApplication.sendEvent(self.editor, e)
            finally:
                self._forwarding = False
            return
        nav = {Qt.Key_Up: (-1, 0), Qt.Key_Down: (1, 0), Qt.Key_Left: (0, -1), Qt.Key_Right: (0, 1)}
        if k in nav:
            dr, dc = nav[k]
            r, c = self.ext if shift else self.active
            if ctrl:
                r, c = self.edge_jump(r, c, dr, dc)
            else:
                r, c = r + dr, c + dc
            if dc and self.hidden:                 # step over hidden columns
                step = 1 if dc > 0 else -1
                while 0 <= c < doc.n_cols and doc.columns[c] in self.hidden:
                    c += step
                if not 0 <= c < doc.n_cols:
                    c = (self.ext if shift else self.active)[1]
            if shift:
                self.ext = (self.clamp_row(r), self.clamp_col(c))
                if self.mode != "cells":
                    self.mode = "cells" if self.mode == "all" else self.mode
                self.ensure_visible(*self.ext)
                self.viewport().update()
                self.selection_changed.emit()
            else:
                self.set_selection((r, c))
            return
        vis = self.full_visible_rows()
        if k in (Qt.Key_PageDown, Qt.Key_PageUp):
            step = vis if k == Qt.Key_PageDown else -vis
            if mods & Qt.AltModifier:
                c = self.clamp_col(self.active[1] + (5 if step > 0 else -5))
                return self.set_selection((self.active[0], c))
            r = (self.ext if shift else self.active)[0] + step
            self.verticalScrollBar().setValue(self.top + step)
            if shift:
                self.ext = (self.clamp_row(r), self.ext[1])
                self.viewport().update()
                self.selection_changed.emit()
            else:
                self.set_selection((r, self.active[1]))
            return
        if k == Qt.Key_Home:
            target = (0, 0) if ctrl else (self.active[0], 0)
            return self.set_selection(self.active if shift else target, target if shift else None)
        if k == Qt.Key_End and ctrl:
            target = (doc.n_rows - 1, doc.n_cols - 1)
            return self.set_selection(self.active if shift else target, target if shift else None)
        if k in (Qt.Key_Return, Qt.Key_Enter):
            return self.move_in_selection("up" if shift else "down")
        if k == Qt.Key_Tab:
            return self.move_in_selection("right")
        if k == Qt.Key_Backtab:
            return self.move_in_selection("left")
        if k == Qt.Key_F2:
            return self.start_edit(enter_mode=False)
        if k == Qt.Key_Escape:
            if self.copy_block is not None:
                self.copy_block = None
                self.viewport().update()
            return
        if k == Qt.Key_Delete:
            return self.main.clear_cells()
        if k == Qt.Key_Backspace:
            return self.start_edit("", enter_mode=True)
        if k == Qt.Key_Space and ctrl and not shift:
            self.set_selection((self.active[0], self.active[1]), (self.active[0], self.ext[1]), mode="cols", ensure=False)
            return
        if k == Qt.Key_Space and shift and not ctrl:
            self.set_selection(self.active, (self.ext[0], self.active[1]), mode="rows", ensure=False)
            return
        if k == Qt.Key_A and ctrl:
            self.set_selection(self.active, None, mode="all", ensure=False)
            return
        if k == Qt.Key_Down and (e.modifiers() & Qt.AltModifier) and self.validation_rect() is not None:
            return self.open_validation_list()
        if k == Qt.Key_Space and ctrl and shift:
            self.set_selection(self.active, None, mode="all", ensure=False)
            return
        if k == Qt.Key_Backspace and ctrl:                    # scroll back to the active cell
            self.ensure_visible(*self.active)
            self.viewport().update()
            return
        if ctrl and k == Qt.Key_Semicolon and not shift:      # Ctrl+;  today's date
            import datetime as _d
            return self.main.commit_entry(_d.date.today().isoformat(), block=False)
        if ctrl and shift and k in (Qt.Key_Colon, Qt.Key_Semicolon):   # Ctrl+Shift+:  current time
            import datetime as _d
            return self.main.commit_entry(_d.datetime.now().strftime("%H:%M"), block=False)
        txt = e.text()
        if txt and txt.isprintable() and not ctrl and not (mods & Qt.AltModifier):
            return self.start_edit(txt, enter_mode=True)
        super().keyPressEvent(e)

    def edge_jump(self, r, c, dr, dc):
        """Ctrl+Arrow like Excel: to the end of the block of filled cells, or to the next filled cell, or the sheet edge."""
        doc = self.doc
        try:
            if dr:
                m = doc.nonempty_mask(c)
                i, n = r, m.len()
            else:
                row = doc.get_block(r, 1)[0]
                m = pl.Series([v != "" for v in row[0]], dtype=pl.Boolean) if row else pl.Series([], dtype=pl.Boolean)
                i, n = c, m.len()
        except Exception:
            return ((doc.n_rows - 1 if dr > 0 else 0) if dr else r, (doc.n_cols - 1 if dc > 0 else 0) if dc else c)
        if n == 0:
            return r, c
        step = 1 if (dr + dc) > 0 else -1
        if step < 0:                                   # same logic on the reversed data
            m = m.reverse()
            i = n - 1 - i
        nxt_filled = i + 1 < n and m[i] and m[i + 1]
        if nxt_filled:
            gaps = (~m.slice(i + 1)).arg_true()
            j = i + int(gaps[0]) if len(gaps) else n - 1
        else:
            fills = m.slice(i + 1).arg_true()
            j = i + 1 + int(fills[0]) if len(fills) else n - 1
        j = min(max(j, 0), n - 1)
        if step < 0:
            j = n - 1 - j
        return (j, c) if dr else (r, j)

    def event(self, e):
        # keep Tab inside the grid instead of moving focus to the next widget
        if e.type() == QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.keyPressEvent(e)
            return True
        return super().event(e)

    # ================================================================ mouse
    def _near_col_border(self, x):
        for c in range(max(0, self.col_at(x) - 1), min(self.doc.n_cols, self.col_at(x) + 2)):
            bx = self.xpos(c + 1)
            if abs(x - bx) <= 4:
                return c
        return None

    def viewportEvent(self, e):
        t = e.type()
        if t == QEvent.MouseButtonPress:
            self._press(e)
            return True
        if t == QEvent.MouseMove:
            self._move(e)
            return True
        if t == QEvent.MouseButtonRelease:
            self._release(e)
            return True
        if t == QEvent.MouseButtonDblClick:
            self._dbl(e)
            return True
        if t == QEvent.Wheel:
            self._wheel(e)
            return True
        if t == QEvent.Leave:
            self.viewport().unsetCursor()
        return super().viewportEvent(e)

    def _press(self, e):
        if not self.doc.n_cols:
            return
        pos = e.position().toPoint()
        area, r, c = self.hit(pos)
        if area == "summary":
            if e.button() in (Qt.LeftButton, Qt.RightButton) and c >= 0:
                self.summary_menu(self.viewport().mapToGlobal(pos), c)
            return
        if e.button() == Qt.RightButton:
            if area == "colhdr":
                if not (self.mode in ("cols", "all") and self.block()[1] <= c <= self.block()[3]):
                    self.set_selection((self.stop, c), None, mode="cols", ensure=False)
                self.sheet.header_menu(self.viewport().mapToGlobal(pos), c)
            elif area in ("cell", "rowhdr"):
                r0, c0, r1, c1 = self.block()
                inside = r0 <= r <= r1 and (area == "rowhdr" or c0 <= c <= c1)
                if not inside:
                    if area == "rowhdr":
                        self.set_selection((r, 0), None, mode="rows", ensure=False)
                    else:
                        self.set_selection((r, c), ensure=False)
                self.sheet.cell_menu(self.viewport().mapToGlobal(pos))
            return
        if e.button() != Qt.LeftButton:
            return
        # point mode: clicking while typing a formula inserts references
        if self._foreign_edit() and not (self._point_target() is not None and self.can_point()
                                          and area in ("cell", "colhdr")):
            return                                   # a formula is open on another sheet: only references can be clicked
        if self._point_target() is not None and self.can_point() and area in ("cell", "colhdr"):
            if area == "colhdr":
                self.insert_ref((0, c, max(0, self.doc.n_rows - 1), c), cols=True)
                self.drag = "pointcol"
            else:
                self.insert_ref((r, c, r, c))
                self.drag = "point"
            self.drag_start = (r, c)
            return
        if self.editor.isVisible():
            self._editor_finished(self.editor.text(), "stay")
        elif self.main.formula_bar_editing():
            self.main.formula_bar_enter()
        self.setFocus()
        shift = bool(e.modifiers() & Qt.ShiftModifier)
        ctrl = bool(e.modifiers() & Qt.ControlModifier) and not shift
        if ctrl and area in ("cell", "colhdr", "rowhdr") and self.doc.n_rows:
            # Ctrl+click: keep what is selected and add another block
            keep = self.extra + [(self.block(), self.mode)]
            if area == "colhdr":
                self.set_selection((self.stop, c), None, mode="cols", ensure=False, keep_extra=True)
                self.drag = "cols"
            elif area == "rowhdr":
                self.set_selection((r, self.active[1]), None, mode="rows", ensure=False, keep_extra=True)
                self.drag = "rows"
            else:
                self.set_selection((r, c), ensure=False, keep_extra=True)
                self.drag = "select"
            self.extra = keep
            self.viewport().update()
            self.selection_changed.emit()
            return
        if area == "colhdr":
            fb = self.filter_button_rect(c) if c >= 0 else None
            if fb is not None and fb.adjusted(-2, -2, 2, 2).contains(pos):
                self.set_selection((self.active[0], c), ensure=False)
                self.sheet.open_filter(c)
                return
            bc = self._near_col_border(pos.x())
            if bc is not None:
                self.drag, self.resize_col = "resize", (bc, pos.x(), self.col_width(bc))
                return
            b0, b1 = self.block()[1], self.block()[3]
            if not shift and self.mode == "cols" and b0 <= c <= b1:
                # press on an already selected column header: dragging it moves the column(s)
                self.drag, self.drag_start, self.move_gap = "movecol_pending", (pos.x(), c), None
                return
            if shift:
                self.ext = (self.ext[0], c)
                self.mode = "cols"
                self.viewport().update()
                self.selection_changed.emit()
            else:
                self.set_selection((self.stop, c), None, mode="cols", ensure=False)
                self.main.statusBar().showMessage(tr("Tip: drag the selected header to move the column."), 4000)
            self.drag = "cols"
            return
        if area == "rowhdr":
            if shift:
                self.ext = (r, self.ext[1])
                self.mode = "rows"
                self.viewport().update()
                self.selection_changed.emit()
            else:
                self.set_selection((r, self.active[1]), None, mode="rows", ensure=False)
            self.drag = "rows"
            return
        if area == "corner":
            self.set_selection(self.active, None, mode="all", ensure=False)
            return
        vr = self.validation_rect()
        if vr is not None and area == "cell" and vr.contains(pos):
            self.open_validation_list()
            return
        hr = self.handle_rect()
        if self.mode == "cells" and hr is not None and hr.adjusted(-3, -3, 3, 3).contains(pos):
            self.drag = "fill"
            self.fill_to = self.block()
            return
        if shift:
            self.ext = (r, c)
            self.mode = "cells"
            self.viewport().update()
            self.selection_changed.emit()
        else:
            self.set_selection((r, c), ensure=False)
        self.drag = "select"

    def _move(self, e):
        pos = e.position().toPoint()
        if self.drag is None:
            area, _, _ = self.hit(pos)
            hr = self.handle_rect() if self.mode == "cells" and not self.editor.isVisible() else None
            fb = self.filter_button_rect(self.col_at(pos.x())) if area == "colhdr" else None
            if fb is not None and fb.contains(pos):
                self.viewport().setCursor(Qt.PointingHandCursor)
            elif area == "summary":
                self.viewport().setCursor(Qt.PointingHandCursor)
            elif area == "colhdr" and self._near_col_border(pos.x()) is not None:
                self.viewport().setCursor(Qt.SplitHCursor)
            elif area == "colhdr" and self.mode == "cols" and self.block()[1] <= self.col_at(pos.x()) <= self.block()[3]:
                self.viewport().setCursor(Qt.OpenHandCursor)
            elif hr is not None and hr.adjusted(-3, -3, 3, 3).contains(pos):
                self.viewport().setCursor(Qt.CrossCursor)
            elif area == "cell":
                self.viewport().setCursor(Qt.CrossCursor if False else Qt.ArrowCursor)
            else:
                self.viewport().unsetCursor()
            return
        if self.drag == "movecol_pending":
            if abs(pos.x() - self.drag_start[0]) > 6:
                self.drag = "movecol"
                self.viewport().setCursor(Qt.ClosedHandCursor)
            else:
                return
        if self.drag == "resize":
            c, x0, w0 = self.resize_col
            w = max(16, w0 + pos.x() - x0)
            self.colw[self.doc.columns[c]] = int(w / self.zoom)
            self._update_scrollbars()
            self.viewport().update()
            return
        self._drag_to(pos)
        r = self.viewport().rect()
        if not r.adjusted(self.rhw, self.hh, 0, 0).contains(pos):
            if not self.autoscroll.isActive():
                self.autoscroll.start()
        else:
            self.autoscroll.stop()

    def _drag_to(self, pos):
        _, r, c = self.hit(pos)
        r = self.clamp_row(self.row_at(pos.y())) if pos.y() >= self.hh else self.clamp_row(self.stop - 1)
        c = self.clamp_col(self.col_at(max(pos.x(), self.rhw)))
        if self.drag == "select":
            if (r, c) != self.ext:
                self.ext = (r, c)
                self.viewport().update()
                self.selection_changed.emit()
        elif self.drag == "movecol":
            cx = self.content_x(max(pos.x(), self.rhw))
            i = max(0, min(bisect.bisect_right(self.cum, cx) - 1, self.doc.n_cols - 1))
            mid = (self.cum[i] + self.cum[i + 1]) / 2
            gap = i + 1 if cx > mid else i
            if gap != self.move_gap:
                self.move_gap = gap
                self.viewport().update()
        elif self.drag == "cols":
            self.ext = (self.ext[0], c)
            self.viewport().update()
            self.selection_changed.emit()
        elif self.drag == "rows":
            self.ext = (r, self.ext[1])
            self.viewport().update()
            self.selection_changed.emit()
        elif self.drag in ("point", "pointcol"):
            r0, c0 = self.drag_start
            if self.drag == "pointcol":
                blk = (0, min(c0, c), max(0, self.doc.n_rows - 1), max(c0, c))
            else:
                blk = (min(r0, r), min(c0, c), max(r0, r), max(c0, c))
            if blk != self.point_cell:
                self.insert_ref(blk, cols=self.drag == "pointcol")
        elif self.drag == "fill":
            b = self.block()
            r0, c0, r1, c1 = b
            dr = r - r1 if r > r1 else (r - r0 if r < r0 else 0)
            dc = c - c1 if c > c1 else (c - c0 if c < c0 else 0)
            if abs(dr) * self.rh >= abs(dc) * 60 and dr:
                to = (r0, c0, r, c1) if dr > 0 else (r, c0, r1, c1)
            elif dc:
                to = (r0, c0, r1, c) if dc > 0 else (r0, c, r1, c1)
            else:
                to = b
            if to != self.fill_to:
                self.fill_to = to
                self.viewport().update()
                n = (to[2] - to[0] + 1) * (to[3] - to[1] + 1)
                self.main.statusBar().showMessage(tr("Drag to fill: ") + f"{n:,} " + tr("cells"), 2000)

    def _autoscroll_tick(self):
        if self.drag is None:
            self.autoscroll.stop()
            return
        pos = self.viewport().mapFromGlobal(QCursor.pos())
        vb, hb = self.verticalScrollBar(), self.horizontalScrollBar()
        H, W = self.viewport().height(), self.viewport().width()
        if pos.y() > H:
            vb.setValue(self.top + max(1, (pos.y() - H) // 6))
        elif pos.y() < self.hh and self.drag not in ("cols", "pointcol"):
            vb.setValue(self.top - max(1, (self.hh - pos.y()) // 6))
        if pos.x() > W:
            hb.setValue(self.hx + max(10, pos.x() - W))
        elif pos.x() < self.rhw and self.drag not in ("rows",):
            hb.setValue(self.hx - max(10, self.rhw - pos.x()))
        self._drag_to(pos)

    def _release(self, e):
        self.autoscroll.stop()
        d, self.drag = self.drag, None
        if d == "fill":
            to, self.fill_to = self.fill_to, None
            if to is not None and to != self.block():
                self.main.do_fill(self.block(), to)
            self.viewport().update()
        elif d == "resize":
            self.resize_col = None
        elif d == "movecol":
            gap, self.move_gap = self.move_gap, None
            self.viewport().unsetCursor()
            _, b0, _, b1 = self.block()
            if gap is not None and not (b0 <= gap <= b1 + 1):
                self.main.move_columns(self.sheet, b0, b1, gap)
            self.viewport().update()
        elif d == "movecol_pending":
            self.set_selection((self.stop, self.drag_start[1]), None, mode="cols", ensure=False)
        elif d in ("point", "pointcol"):
            ed = self._point_target()
            if ed is not None and not self._foreign_edit():
                ed.setFocus()
        self.current_changed.emit()

    def _dbl(self, e):
        pos = e.position().toPoint()
        area, r, c = self.hit(pos)
        if area == "colhdr":
            bc = self._near_col_border(pos.x())
            if bc is not None:
                cols = range(self.block()[1], self.block()[3] + 1) if self.mode in ("cols", "all") \
                    and self.block()[1] <= bc <= self.block()[3] else [bc]
                self.auto_size(list(cols), force=True)
                self.viewport().update()
            else:
                self.main.rename_column(c)
            return
        hr = self.handle_rect()
        if self.mode == "cells" and hr is not None and hr.adjusted(-3, -3, 3, 3).contains(pos):
            r0, c0, r1, c1 = self.block()
            last = self._fill_end(r1, c0, c1)
            if r1 < last:
                self.main.do_fill((r0, c0, r1, c1), (r0, c0, last, c1))
            return
        if area == "cell":
            self.set_selection((r, c), ensure=False)
            self.start_edit(enter_mode=False)

    def _fill_end(self, r1, c0, c1):
        """How far a double-click on the fill handle fills: as far as the rows go. A sheet made here has empty rows
        after them: there the filled cells of the column beside count, like Excel."""
        doc = self.doc
        if not getattr(doc, "growable", False):
            return doc.n_rows - 1
        for c in (c0 - 1, c1 + 1):
            if 0 <= c < doc.n_cols:
                below = doc.nonempty_mask(c).slice(r1 + 1)
                n = int(below.arg_min()) if not below.all() else below.len()
                if n:
                    return r1 + n
        return r1

    def _wheel(self, e):
        dy = e.angleDelta().y()
        dx = e.angleDelta().x()
        if e.modifiers() & Qt.ControlModifier:
            if dy:
                self.main.zoom_step(1 if dy > 0 else -1)
            return
        if e.modifiers() & Qt.ShiftModifier or (dx and not dy):
            d = dy or dx
            self.horizontalScrollBar().setValue(self.hx - int(d / 120 * 60))
            return
        if dy:
            # a touchpad sends many small steps: what is less than a row is kept for the next one
            rest = getattr(self, "_wheel_rest", 0.0)
            rest = (rest if rest * dy > 0 else 0.0) + dy / 120 * 3
            steps = int(rest)
            self._wheel_rest = rest - steps
            self.verticalScrollBar().setValue(self.top - steps)

    def set_zoom(self, z):
        z = max(0.5, min(2.0, z))
        if abs(z - self.zoom) < 1e-6:
            return
        self.zoom = z
        self.invalidate()
        self._move_editor()

    # ================================================================ misc
    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.viewport().update()


def shifted_for(text, rows=0, cols=0):
    return shift_formula(text, rows=rows, cols=cols)
