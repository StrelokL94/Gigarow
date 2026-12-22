"""
Gigarow – spreadsheet for huge CSV files (GUI).
Run:  python Gigarow.py [file.csv]
"""
from __future__ import annotations

import os
import re
import sys
import time
import weakref
import cellstyle
from html import escape

import datetime as _dt
import json
import logging
import urllib.request

import polars as pl
from PySide6.QtCore import (QObject, QPoint, QRunnable, QSize, Qt,
                            QThread, QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QAction, QColor, QCursor, QDesktopServices, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QStackedWidget,
                               QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
                               QProgressBar, QProgressDialog, QPushButton,
                               QTableWidget, QTabWidget, QTextEdit, QToolButton,
                               QVBoxLayout, QWidget, QWidgetAction)

from engine import (AGG_FUNCS, JOIN_HOWS, ROWS_COL, TYPE_CHOICES, Document, LoadOptions, exact_text, fmt_value,
                    is_numeric, peek_columns)
from formula import FUNCTION_HELP, FormulaError, col_letter, column_ref, letters_to_index, to_float
from i18n import ct, tr, untr
import bigtools
import fill
import ui_kit
from formula_ui import FormulaAssist, InsertFunctionDialog, as_entry, close_parens
from grid import GridView
from ui_kit import THEME, Ribbon, ZoomControl
from ui_kit import icon as ui_icon
from version import APP_NAME, UPDATE_URL, VERSION, WEBSITE, newer, settings

log = logging.getLogger(APP_NAME)


def _rm_quiet(p):
    try:
        os.remove(p)
    except OSError:
        pass


def F_display(name):
    import functions as FN
    return FN.display_name(FN.FUNCTIONS[name])


def F_category(cat):
    import functions as FN
    return FN.category_label(cat)
HERE = os.path.dirname(os.path.abspath(__file__))
FILE_FILTER = ("Gigarow projects and data files (*.gigarow *.csv *.tsv *.txt *.parquet *.xlsx *.xlsm *.xls *.ods);;"
               "Gigarow project (*.gigarow);;All files (*)")


# =========================================================================== background jobs
class _Signals(QObject):
    done = Signal(object)
    fail = Signal(str)


def error_text(e) -> str:
    """An error as it is shown: without the technical name where the message was written for people."""
    if len(e.args) == 2 and all(isinstance(a, str) for a in e.args) and re.fullmatch(r"[0-9A-Z]{5}", e.args[0]):
        # ODBC: ('08001', '[08001] [Microsoft][ODBC Driver 17]Login timeout expired (0) (SQLDriverConnect)')
        return re.sub(r"\s*\(\d+\) \(SQL\w+\)|^(\s*\[[^\]]*\])+", "", e.args[1].split("; [")[0]).strip()[:1500]
    msg = str(e).strip().split("\n\nThis error occurred")[0][:1500]
    return msg if msg and isinstance(e, (ValueError, OSError, RuntimeError)) else f"{type(e).__name__}: {msg}"


class _Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.sig = _Signals()

    def run(self):
        try:
            res = self.fn()
        except FormulaError as e:
            self._emit(self.sig.fail, str(e))
        except MemoryError:
            self._emit(self.sig.fail, "Not enough memory (RAM) for this operation.")
        except Exception as e:  # noqa: BLE001
            log.exception("task failed")
            self._emit(self.sig.fail, error_text(e))
        else:
            self._emit(self.sig.done, res)

    @staticmethod
    def _emit(signal, value):
        try:
            signal.emit(value)
        except RuntimeError:          # the window was closed while the task was running
            pass


# =========================================================================== one sheet (tab)
class SheetWidget(QWidget):
    """A document shown in the custom grid (grid.GridView)."""

    def __init__(self, main, doc: Document):
        super().__init__()
        self.main, self.doc = main, doc
        self.grid = GridView(self)
        self.table = self.grid
        if getattr(main, "summary_row", False):
            self.grid.set_summary_row(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.grid)
        self.grid.selection_changed.connect(self.main.on_selection_changed)
        self.grid.current_changed.connect(self.main.on_current_changed)
        self._sized = False
        self.grid.zoom = main.zoom
        self.grid.formats = dict(getattr(doc, "col_formats", None) or {})
        self.grid.invalidate()

    def showEvent(self, e):
        super().showEvent(e)
        if not self._sized and self.doc.n_cols:
            self.grid.invalidate()
            self.grid.auto_size()
            self._sized = True

    @property
    def autofilter(self):
        return self.main.autofilter

    def open_filter(self, col):
        self.main.open_filter(self, col)

    # ---- API used by the main window
    def full_refresh(self):
        self.grid.invalidate()
        if self._sized:
            new = [i for i, c in enumerate(self.doc.columns) if c not in self.grid.colw]
            if new:
                self.grid.auto_size(new)
        self.main.update_status()

    def current_abs(self):
        if not self.doc.n_rows or not self.doc.n_cols:
            return None
        return self.grid.active

    def block(self):
        return self.grid.block()

    def selected_columns(self):
        if not self.doc.n_cols:
            return []
        _, c0, _, c1 = self.grid.block()
        return list(range(c0, c1 + 1))

    def full_columns_selected(self):
        return self.selected_columns() if self.grid.mode in ("cols", "all") else []

    def selected_rows(self):
        if not self.doc.n_rows:
            return range(0)
        r0, _, r1, _ = self.grid.block()
        return range(r0, r1 + 1)

    def visible_rows(self):
        return self.grid.full_visible_rows()

    def goto(self, abs_row, col=0):
        if self.doc.n_rows and self.doc.n_cols:
            self.grid.set_selection((abs_row, col))
        self.grid.setFocus()

    def cell_text(self, pos, col):
        return self.grid.cell_text(pos, col)

    # ---- context menus
    def header_menu(self, gpos, col):
        m = QMenu(self)
        a = self.main.actions
        for key in ("cut", "copy", "paste", None, "sort_asc", "sort_desc", None, "filter_col", "clear_filter", None,
                    "insert_col", "new_formula", "rename_col", "change_type", "materialize", "delete_col", None,
                    "move_left", "move_right", "autofit", None, "hide_cols", "unhide_cols", "table_format", "table_name", "table_banded", "table_remove", "hide_rows", "unhide_rows", "unhide_all_rows", "freeze_here", "unfreeze",
                    None, "col_stats", "remove_dups"):
            m.addSeparator() if key is None else m.addAction(a[key])
        m.addSeparator()
        m.addMenu(self.main.format_menu)
        m.addMenu(self.main.cf_menu)
        m.exec(gpos)

    def cell_menu(self, gpos):
        m = QMenu(self)
        a = self.main.actions
        for key in ("cut", "copy", "paste", "paste_values", None, "insert_function", "fill_down", "fill_right", "clear_cells", None,
                    "filter_value", "filter_col", "clear_filter", None, "insert_row", "delete_rows"):
            m.addSeparator() if key is None else m.addAction(a[key])
        m.addSeparator()
        m.addMenu(self.main.format_menu)
        m.exec(gpos)


# =========================================================================== dialogs
def _help():
    return FUNCTION_HELP


def _buttons(dlg, ok_text="OK"):
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(ok_text)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


class FormulaDialog(QDialog):
    def __init__(self, parent, doc: Document, name="", formula="", overwrite=False):
        super().__init__(parent)
        self.doc = doc
        self.setWindowTitle("Formula column")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name = QLineEdit(name or self._free_name())
        self.formula = QLineEdit(formula or "=")
        self.formula.setFont(QFont("Consolas", 11))
        self.assist = FormulaAssist(self.formula)
        self.assist.columns_fn = lambda: list(doc.columns)
        self.overwrite = QCheckBox("Replace the existing column if it has this name")
        self.overwrite.setChecked(overwrite)
        form.addRow("Column name:", self.name)
        form.addRow("Formula:", self.formula)
        form.addRow("", self.overwrite)
        lay.addLayout(form)
        row = QHBoxLayout()
        self.cols = QComboBox()
        self.cols.addItems([f"{col_letter(i)}  –  {c}" for i, c in enumerate(doc.columns)])
        ins = QPushButton("Insert column ↓")
        ins.clicked.connect(lambda: self.formula.insert(column_ref(doc.columns[self.cols.currentIndex()])))
        prev = QPushButton("Preview")
        prev.clicked.connect(self.preview)
        row.addWidget(QLabel("Columns:"))
        row.addWidget(self.cols, 1)
        row.addWidget(ins)
        row.addWidget(prev)
        lay.addLayout(row)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFont(QFont("Consolas", 9))
        self.out.setPlainText(_help())
        lay.addWidget(self.out, 1)
        tipl = QLabel("Tip: type [ or the first letters of a column name to see the column suggestions; "
                      "Enter or Tab picks one. Also works for functions and other open sheets.")
        tipl.setWordWrap(True)
        lay.addWidget(tipl)
        lay.addWidget(QLabel("The formula is computed for every row at once using all CPU cores, "
                             "and recalculates when you edit the data."))
        lay.addWidget(_buttons(self, "Create column"))

    def _free_name(self):
        i = 1
        while f"Calc{i}" in self.doc.columns:
            i += 1
        return f"Calc{i}"

    def preview(self):
        try:
            t = time.time()
            vals, deps = self.doc.preview_formula(self.formula.text(), 25)
            lines = [f"✓ OK ({time.time() - t:.2f}s on {self.doc.total_rows:,} rows). Uses: {', '.join(sorted(deps)) or '-'}", ""]
            lines += [f"{i + 1:>4}: {fmt_value(v)}" for i, v in enumerate(vals)]
            self.out.setPlainText("\n".join(lines))
        except Exception as e:  # noqa: BLE001
            self.out.setPlainText("✗ " + tr(str(e).split("\n\nThis error occurred")[0]) + "\n\n" + _help())


class FilterDialog(QDialog):
    OPS = ["equals", "does not equal", "greater than", "greater or equal", "less than", "less or equal",
           "contains", "does not contain", "begins with", "ends with", "is empty", "is not empty"]

    def __init__(self, parent, doc: Document, col=None, value=""):
        super().__init__(parent)
        self.doc = doc
        self.setWindowTitle("Filter rows")
        self.resize(640, 330)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Quick condition</b>"))
        g = QHBoxLayout()
        self.col = QComboBox()
        self.col.addItems(doc.columns)
        if col:
            self.col.setCurrentText(col)
        self.op = QComboBox()
        self.op.addItems(self.OPS)
        self.val = QLineEdit(value)
        add = QPushButton("Add (AND)")
        add_or = QPushButton("Add (OR)")
        add.clicked.connect(lambda: self.add("AND"))
        add_or.clicked.connect(lambda: self.add("OR"))
        for w in (self.col, self.op, self.val, add, add_or):
            g.addWidget(w)
        lay.addLayout(g)
        lay.addWidget(QLabel("<b>Filter formula</b> – rows where it is TRUE are shown "
                             "(e.g. <code>=AND([City]=\"Madrid\", [Price]&gt;100)</code>)"))
        self.formula = QLineEdit(doc.filter_text or "")
        self.formula.setFont(QFont("Consolas", 11))
        lay.addWidget(self.formula)
        self.info = QLabel("")
        lay.addWidget(self.info)
        lay.addStretch(1)
        lay.addWidget(_buttons(self, "Apply filter"))

    def condition(self):
        c = column_ref(ct(self.col))
        op = ct(self.op)
        v = self.val.text()
        numeric = is_numeric(self.doc.schema[ct(self.col)])
        try:
            x = to_float(v)
            lit = exact_text(x) if numeric else '"' + v.replace('"', '""') + '"'
        except ValueError:
            lit = '"' + v.replace('"', '""') + '"'
        q = '"' + v.replace('"', '""') + '"'
        return {
            "equals": f"{c}={lit}", "does not equal": f"{c}<>{lit}", "greater than": f"{c}>{lit}",
            "greater or equal": f"{c}>={lit}", "less than": f"{c}<{lit}", "less or equal": f"{c}<={lit}",
            "contains": f"CONTAINS({c},{q})", "does not contain": f"NOT(CONTAINS({c},{q}))",
            "begins with": f"STARTSWITH({c},{q})", "ends with": f"ENDSWITH({c},{q})",
            "is empty": f"ISBLANK({c})", "is not empty": f"NOT(ISBLANK({c}))",
        }[op]

    def add(self, joiner):
        cur = self.formula.text().strip().lstrip("=").strip()
        cond = self.condition()
        self.formula.setText("=" + (f"{joiner}({cur}, {cond})" if cur else cond))


class SortDialog(QDialog):
    def __init__(self, parent, doc: Document):
        super().__init__(parent)
        self.setWindowTitle("Sort")
        lay = QGridLayout(self)
        self.rows = []
        spec = doc.sort_spec + [(None, False)] * 4
        for i in range(4):
            c = QComboBox()
            c.addItem("(none)")
            c.addItems(doc.columns)
            d = QComboBox()
            d.addItems(["A → Z / smallest first", "Z → A / largest first"])
            if spec[i][0]:
                c.setCurrentText(spec[i][0])
                d.setCurrentIndex(1 if spec[i][1] else 0)
            lay.addWidget(QLabel("Sort by" if i == 0 else "then by"), i, 0)
            lay.addWidget(c, i, 1)
            lay.addWidget(d, i, 2)
            self.rows.append((c, d))
        lay.addWidget(_buttons(self, "Sort"), 5, 0, 1, 3)

    def spec(self):
        return [(ct(c), d.currentIndex() == 1) for c, d in self.rows if c.currentIndex() > 0]


class GroupDialog(QDialog):
    def __init__(self, parent, doc: Document):
        super().__init__(parent)
        self.doc = doc
        self.setWindowTitle("Group by / Pivot table")
        self.resize(700, 520)
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        left.addWidget(QLabel("<b>Group rows by</b> (tick one or more):"))
        self.keys = QListWidget()
        for c in doc.columns:
            it = QListWidgetItem(c)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.keys.addItem(it)
        left.addWidget(self.keys)
        left.addWidget(QLabel("Pivot: spread values of this column\ninto columns (optional):"))
        self.pivot = QComboBox()
        self.pivot.addItem("(none)")
        self.pivot.addItems(doc.columns)
        left.addWidget(self.pivot)
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        right.addWidget(QLabel("<b>Calculate</b>:"))
        self.aggs = QTableWidget(0, 2)
        self.aggs.setHorizontalHeaderLabels(["Column", "Function"])
        self.aggs.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        right.addWidget(self.aggs)
        b = QHBoxLayout()
        add = QPushButton("+ Add")
        rem = QPushButton("− Remove")
        add.clicked.connect(lambda: self.add_row())
        rem.clicked.connect(lambda: self.aggs.removeRow(self.aggs.currentRow()))
        b.addWidget(add)
        b.addWidget(rem)
        right.addLayout(b)
        right.addWidget(QLabel("The result opens in a new tab.\nOnly rows passing the current filter are used."))
        right.addWidget(_buttons(self, "Calculate"))
        lay.addLayout(right, 1)
        self.add_row(ROWS_COL, "Count")
        num = [c for c in doc.columns if is_numeric(doc.schema[c]) and not c.lower().endswith("id")]
        if num:
            self.add_row(num[-1], "Sum")

    def add_row(self, col=None, fn="Sum"):
        r = self.aggs.rowCount()
        self.aggs.insertRow(r)
        c = QComboBox()
        c.addItems([ROWS_COL] + self.doc.columns)
        if col:
            c.setCurrentText(col)
        f = QComboBox()
        f.addItems(list(AGG_FUNCS))
        f.setCurrentText(fn)
        self.aggs.setCellWidget(r, 0, c)
        self.aggs.setCellWidget(r, 1, f)

    def values(self):
        keys = [self.keys.item(i).text() for i in range(self.keys.count())
                if self.keys.item(i).checkState() == Qt.Checked]
        aggs = [(ct(self.aggs.cellWidget(r, 0)), ct(self.aggs.cellWidget(r, 1)))
                for r in range(self.aggs.rowCount())]
        piv = ct(self.pivot) if self.pivot.currentIndex() > 0 else None
        return keys, aggs, piv


class JoinDialog(QDialog):
    def __init__(self, parent, doc: Document):
        super().__init__(parent)
        self.doc = doc
        self.setWindowTitle("Merge with another file (like XLOOKUP / VLOOKUP for whole files)")
        self.resize(620, 240)
        form = QFormLayout(self)
        h = QHBoxLayout()
        self.path = QLineEdit()
        br = QPushButton("Browse…")
        br.clicked.connect(self.browse)
        h.addWidget(self.path)
        h.addWidget(br)
        form.addRow("Other file:", h)
        self.lkey = QComboBox()
        self.lkey.addItems(doc.columns)
        self.rkey = QComboBox()
        self.how = QComboBox()
        self.how.addItems(list(JOIN_HOWS))
        form.addRow("Key column in this sheet:", self.lkey)
        form.addRow("Key column in other file:", self.rkey)
        form.addRow("Type:", self.how)
        form.addRow(_buttons(self, "Merge"))

    def browse(self):
        p, _ = QFileDialog.getOpenFileName(self, tr("Other file"), "", tr(FILE_FILTER))
        if not p:
            return
        self.path.setText(p)
        try:
            cols = peek_columns(p)
            self.rkey.clear()
            self.rkey.addItems(cols)
            if ct(self.lkey) in cols:
                self.rkey.setCurrentText(ct(self.lkey))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, APP_NAME, f"Cannot read that file:\n{e}")


class FindDialog(QDialog):
    def __init__(self, main, replace=False):
        super().__init__(main)
        self.main = main
        self.setWindowTitle("Find and replace")
        self.setModal(False)
        form = QFormLayout(self)
        self.find = QLineEdit()
        self.repl = QLineEdit()
        self.case = QCheckBox("Match case")
        self.whole = QCheckBox("Match entire cell")
        self.scope = QComboBox()
        self.scope.addItems(["All columns", "Selected columns"])
        form.addRow("Find:", self.find)
        form.addRow("Replace with:", self.repl)
        opts = QHBoxLayout()
        opts.addWidget(self.case)
        opts.addWidget(self.whole)
        opts.addWidget(self.scope)
        form.addRow(opts)
        b = QHBoxLayout()
        for text, fn in (("Find next", self.find_next), ("Count", self.count), ("Replace all", self.replace_all),
                         ("Close", self.close)):
            btn = QPushButton(text)
            btn.clicked.connect(fn)
            b.addWidget(btn)
        form.addRow(b)
        self.status = QLabel("")
        form.addRow(self.status)
        self.find.returnPressed.connect(self.find_next)

    def _cols(self, sheet):
        if self.scope.currentIndex() == 1:
            return [sheet.doc.columns[c] for c in sheet.selected_columns()]
        return None

    def find_next(self):
        sheet = self.main.sheet()
        if not sheet or not self.find.text():
            return
        cur = sheet.current_abs()
        pos, col = (cur[0], sheet.doc.columns[cur[1]]) if cur else (-1, None)
        text, cols = self.find.text(), self._cols(sheet)

        def done(res):
            if res is None:
                self.status.setText(tr("Not found."))
                return
            p, c = res
            self.status.setText(tr(f"Found at row {p + 1:,}, column {c}"))
            sheet.full_refresh()
            sheet.goto(p, sheet.doc.columns.index(c))
        self.main.run_task("Searching…", lambda: sheet.doc.find(text, pos, col, cols, self.case.isChecked(),
                                                               self.whole.isChecked()), done)

    def count(self):
        sheet = self.main.sheet()
        if sheet and self.find.text():
            self.main.run_task("Counting…", lambda: sheet.doc.count_matches(
                self.find.text(), self._cols(sheet), self.case.isChecked(), self.whole.isChecked()),
                lambda n: self.status.setText(tr(f"{n:,} rows contain it (in the current filter).")))

    def replace_all(self):
        sheet = self.main.sheet()
        if not sheet or not self.find.text():
            return
        filtered = bool(sheet.doc.filter_text)              # rows hidden by a filter are not changed, like in Excel
        args = (self.find.text(), self.repl.text(), self._cols(sheet), self.case.isChecked(), self.whole.isChecked())
        args += (True,) if filtered else ()

        def done(n):
            self.status.setText(tr(f"Replaced in {n:,} cells.") + (" " + tr("(only the rows the filter shows)") if filtered else ""))
            self.main.after_change(sheet)
        self.main.run_task("Replacing…", lambda: sheet.doc.replace_all(*args), done)


class OpenOptionsDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Open with options")
        form = QFormLayout(self)
        self.sep = QComboBox()
        self.sep.addItems(["Auto-detect", "Comma ,", "Semicolon ;", "Tab", "Pipe |"])
        self.header = QCheckBox("First row contains column names")
        self.header.setChecked(True)
        self.text = QCheckBox("Load every column as text (safest for messy files)")
        self.enc = QComboBox()
        self.enc.addItems(["Auto-detect", "UTF-8", "Windows-1252 / Latin-1 (Spanish Excel)"])
        self.dec = QCheckBox("Numbers use decimal comma (1234,56)")
        self.large = QCheckBox("Large-file mode: keep the data on disk (for files bigger than memory)")
        form.addRow("Separator:", self.sep)
        form.addRow("Encoding:", self.enc)
        form.addRow(self.header)
        form.addRow(self.text)
        form.addRow(self.dec)
        form.addRow(self.large)
        form.addRow(_buttons(self, "Choose file…"))

    def options(self):
        sep = [None, ",", ";", "\t", "|"][self.sep.currentIndex()]
        enc = [None, "utf8-lossy", "windows-1252"][self.enc.currentIndex()]
        return LoadOptions(separator=sep, has_header=self.header.isChecked(), all_text=self.text.isChecked(),
                           encoding=enc, decimal_comma=self.dec.isChecked())


class WelcomeWidget(QWidget):
    """Start page: open / sample / recent files."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("Welcome")
        self.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        card = QWidget()
        card.setObjectName("WelcomeCard")
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setMaximumWidth(760)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(28, 26, 28, 24)
        lay.setSpacing(28)
        left = QVBoxLayout()
        logo = QLabel()
        icon = os.path.join(HERE, "assets", "icon.png")
        if os.path.exists(icon):
            logo.setPixmap(QIcon(icon).pixmap(56, 56))
        left.addWidget(logo)
        title = QLabel(APP_NAME)
        title.setObjectName("WelcomeTitle")
        left.addWidget(title)
        sub = QLabel(tr("Open CSV files with millions of rows. Filter, sort, use Excel formulas and pivot tables – "
                        "on every CPU core, and your data never leaves this PC."))
        sub.setObjectName("WelcomeSub")
        sub.setWordWrap(True)
        sub.setMaximumWidth(300)
        left.addWidget(sub)
        left.addSpacing(14)
        self.buttons = []
        bl = QVBoxLayout()
        bl.setSpacing(8)
        left.addLayout(bl)
        for text, ic, fn in (("Open a file…", "folder-open", main.open_file),
                             ("New blank sheet", "file-plus", main.new_sheet),
                             ("Try 1 million sample rows", "sparkles", main.open_sample),
                             ("Formula reference", "book-open", main.show_help)):
            b = QPushButton(tr(text))
            b.setObjectName("WelcomeAction")
            b.setIconSize(QSize(20, 20))
            b.clicked.connect(lambda _=False, fn=fn: fn())
            self.buttons.append((b, ic))
            bl.addWidget(b)
        left.addStretch(1)
        tip = QLabel(tr("Tip: you can also drag a file onto this window."))
        tip.setObjectName("WelcomeSub")
        left.addWidget(tip)
        lay.addLayout(left, 1)
        right = QVBoxLayout()
        rt = QLabel(tr("RECENT FILES"))
        rt.setObjectName("SectionTitle")
        right.addWidget(rt)
        self.recent = QListWidget()
        self.recent.setObjectName("RecentList")
        self.recent.setMinimumWidth(360)
        self.recent.setIconSize(QSize(18, 18))
        self.recent.itemActivated.connect(self._open_item)
        self.recent.itemClicked.connect(self._open_item)
        right.addWidget(self.recent, 1)
        lay.addLayout(right, 1)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(card, 4)
        h.addStretch(1)
        outer.addLayout(h)
        outer.addStretch(2)

    def _open_item(self, it):
        p = it.data(Qt.UserRole)
        if p:
            self.main.open_file(p)

    def refresh(self):
        for b, ic in self.buttons:
            b.setIcon(ui_icon(ic, 20))
        self.recent.clear()
        items = self.main._recent()
        for p in items:
            it = QListWidgetItem(ui_icon("file-spreadsheet", 18), f"{os.path.basename(p)}\n{os.path.dirname(p)}")
            it.setData(Qt.UserRole, p)
            it.setToolTip(p)
            self.recent.addItem(it)
        if not items:
            it = QListWidgetItem(tr("(none yet)"))
            it.setFlags(Qt.NoItemFlags)
            self.recent.addItem(it)


class RecipeDialog(QDialog):
    def __init__(self, main, doc):
        super().__init__(main)
        import recipes
        self.main, self.doc, self.recipes = main, doc, recipes
        self.setWindowTitle("Recipe – recorded steps")
        self.resize(640, 420)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Every change you make to columns, filters and sorting is recorded. Save it as a "
                             "recipe and apply it to next month's file with Data ▸ Apply recipe.\n"
                             "Cell edits and row deletions are not recorded (they depend on the exact rows)."))
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        b = QHBoxLayout()
        save = QPushButton("Save recipe…")
        save.clicked.connect(self.save)
        clear = QPushButton("Clear list")
        clear.clicked.connect(self.clear)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        b.addWidget(save)
        b.addWidget(clear)
        b.addStretch(1)
        b.addWidget(close)
        lay.addLayout(b)
        self.fill()

    def fill(self):
        self.list.clear()
        for i, st in enumerate(self.doc.recipe, 1):
            self.list.addItem(f"{i}. {tr(self.recipes.describe(st))}")
        if not self.doc.recipe:
            self.list.addItem(tr("(nothing recorded yet)"))

    def clear(self):
        self.doc.recipe = []
        self.fill()

    def save(self):
        if not self.doc.recipe:
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Save recipe"), "recipe.tgrecipe", tr("Recipe (*.tgrecipe)"))
        if path:
            if not path.lower().endswith(".tgrecipe"):
                path += ".tgrecipe"
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.recipes.to_json(self.doc.recipe))
            self.main.statusBar().showMessage(f"Recipe saved: {path}", 6000)


def apply_theme(app, theme):
    ui_kit.apply(app, theme)
    for w in app.topLevelWidgets():
        if isinstance(w, MainWindow):
            w.refresh_theme()


class SettingsDialog(QDialog):
    def __init__(self, main):
        super().__init__(main)
        self.main = main
        st = main.settings
        self.setWindowTitle("Settings")
        self.resize(560, 380)
        form = QFormLayout(self)
        self.theme = QComboBox()
        self.theme.addItems(["Light", "Dark"])
        self.theme.setCurrentIndex(1 if st.value("theme", "light") == "dark" else 0)
        self.threads = QComboBox()
        self.threads.addItem(f"All ({os.cpu_count()})")
        self.threads.addItems([str(i) for i in range(1, (os.cpu_count() or 1) + 1)])
        self.threads.setCurrentIndex(int(st.value("threads", 0) or 0))
        self.large = QComboBox()
        self.large.addItems(["Ask when a file may not fit in memory", "Always for files over 1 GB",
                             "Always for files over 2 GB", "Always for files over 5 GB"])
        self.large.setCurrentIndex({0: 0, 1: 1, 2: 2, 5: 3}.get(int(float(st.value("large_threshold_gb", 0) or 0)), 0))
        h = QHBoxLayout()
        self.cache = QLineEdit(st.value("cache_dir", "") or "")
        self.cache.setPlaceholderText("Default (local app data folder)")
        br = QPushButton("…")
        br.clicked.connect(self.pick_cache)
        h.addWidget(self.cache)
        h.addWidget(br)
        self.cache_info = QLabel()
        clear = QPushButton("Delete cached copies")
        clear.clicked.connect(self.clear_cache)
        self.decimal = QComboBox()
        self.decimal.addItems(["As on this computer", "Point (1,234 is 1234)", "Comma (1,234 is 1.234)"])
        self.decimal.setCurrentIndex({".": 1, ",": 2}.get(st.value("decimal_sign", "") or "", 0))
        self.updates = QCheckBox("Check for updates once a day")
        self.updates.setChecked(st.value("check_updates", "true") != "false")
        form.addRow("Theme:", self.theme)
        form.addRow("CPU threads:", self.threads)
        form.addRow("Large-file mode:", self.large)
        form.addRow("Decimal sign in typed numbers:", self.decimal)
        self.dates = QComboBox()
        self.dates.addItems(["As on this computer", "Day first (1 February)", "Month first (2 January)"])
        self.dates.setCurrentIndex({"dmy": 1, "mdy": 2}.get(st.value("date_order", "") or "", 0))
        self.dates.setToolTip(tr("Used when the values of a column do not tell it themselves: 13/02/2024 can only be a day first."))
        form.addRow("Dates like 01/02/2024 are read:", self.dates)
        form.addRow("Cache folder:", h)
        row = QHBoxLayout()
        row.addWidget(self.cache_info, 1)
        row.addWidget(clear)
        form.addRow("", row)
        form.addRow(self.updates)
        form.addRow(QLabel("Language, CPU threads and cache folder apply after restarting the program."))
        form.addRow(_buttons(self, "Save"))
        self.update_cache_info()

    def pick_cache(self):
        d = QFileDialog.getExistingDirectory(self, "Cache folder (needs free space about the size of your files)")
        if d:
            self.cache.setText(d)

    def update_cache_info(self):
        from largefile import cache_dir, free_disk_gb
        total = 0
        for folder, _, files in os.walk(cache_dir()):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(folder, f))
                except OSError:
                    pass
        self.cache_info.setText(f"Cached copies: {total / 1e9:.2f} GB · free disk: {free_disk_gb():.0f} GB")

    def clear_cache(self):
        from largefile import _remove, cache_dir, other_instances
        if other_instances():                       # its files are in the same folder
            return QMessageBox.information(self, APP_NAME, tr("Close the other Gigarow windows first."))
        in_use = {os.path.join(cache_dir(), "recovery")}
        for i in range(self.main.tabs.count()):
            in_use |= self.main.tabs.widget(i).doc.files_in_use()
        in_use = {os.path.normcase(os.path.abspath(p)) for p in in_use}
        for f in os.listdir(cache_dir()):
            p = os.path.join(cache_dir(), f)
            if os.path.normcase(os.path.abspath(p)) not in in_use:
                _remove(p)
        self.update_cache_info()

    def accept(self):
        st = self.main.settings
        st.setValue("theme", "dark" if self.theme.currentIndex() else "light")
        st.setValue("threads", self.threads.currentIndex())
        st.setValue("large_threshold_gb", [0, 1, 2, 5][self.large.currentIndex()])
        st.setValue("cache_dir", self.cache.text().strip())
        sign = ["", ".", ","][self.decimal.currentIndex()]
        st.setValue("decimal_sign", sign)
        import formula
        from PySide6.QtCore import QLocale
        formula.DECIMAL_COMMA = (sign or QLocale.system().decimalPoint()) != "."
        order = ["", "dmy", "mdy"][self.dates.currentIndex()]
        st.setValue("date_order", order)
        short = QLocale.system().dateFormat(QLocale.ShortFormat)
        formula.DAY_FIRST = (order or ("mdy" if -1 < short.find("M") < short.find("d") and not short.startswith("y")
                                       else "dmy")) == "dmy"
        st.setValue("check_updates", "true" if self.updates.isChecked() else "false")
        apply_theme(QApplication.instance(), st.value("theme"))
        super().accept()


class _UpdateSignals(QObject):
    found = Signal(dict)


class _UpdateJob(QRunnable):
    def __init__(self):
        super().__init__()
        self.sig = _UpdateSignals()

    def run(self):
        try:
            with urllib.request.urlopen(UPDATE_URL, timeout=6) as r:
                info = json.load(r)
            if newer(str(info.get("version", "0")), VERSION):
                self.sig.found.emit(info)
        except Exception as e:  # noqa: BLE001  (offline is normal)
            log.info("update check skipped: %s", e)


# =========================================================================== main window
def _parse_clipboard(text: str) -> list[list[str]]:
    """Text copied from Excel/other sheets: tab-separated, cells with line breaks, tabs or quotes are wrapped in
    double quotes ("" = a quote)."""
    text = text.rstrip("\r\n")
    if '"' not in text:
        return [ln.split("\t") for ln in text.replace("\r\n", "\n").split("\n")]
    import csv
    import io
    csv.field_size_limit(1 << 30)
    try:
        return [r if r else [""] for r in csv.reader(io.StringIO(text, newline=""), delimiter="\t", quotechar='"')]
    except csv.Error:
        return [ln.split("\t") for ln in text.replace("\r\n", "\n").split("\n")]


class FormulaBar(QLineEdit):
    """Excel-style formula bar. Esc cancels, Enter commits, Ctrl+Enter fills the selection."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("FormulaBar")
        self.editing = False
        self.assist = FormulaAssist(self)
        self.textEdited.connect(self._edited)

    def _edited(self, _t):
        if not self.editing:
            self.editing = True
            self.main.editor_started(self)
        s = self.main.sheet()
        if s:
            s.grid.point_span = None
            s.grid.viewport().update()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        if e.reason() != Qt.PopupFocusReason and not self.editing and self.main.sheet():
            g = self.main.sheet().grid
            if g.editor.isVisible():           # continue the in-cell entry here
                txt = g.editor.text()
                g.editor.hide()
                self.setText(txt)
            self.editing = True
            self.main.editor_started(self)

    def keyPressEvent(self, e):
        if self.assist.comp.popup().isVisible() and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab,
                                                               Qt.Key_Escape, Qt.Key_Up, Qt.Key_Down):
            e.ignore()
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.main.formula_bar_enter(block=bool(e.modifiers() & Qt.ControlModifier))
            return
        if e.key() == Qt.Key_Escape:
            self.main.formula_bar_cancel()
            return
        if e.key() == Qt.Key_Tab:
            self.main.formula_bar_enter(move="right")
            return
        if e.key() == Qt.Key_F4:
            from grid import toggle_absolute
            toggle_absolute(self)
            return
        super().keyPressEvent(e)


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 880)
        self.setMinimumSize(900, 560)
        self.setAcceptDrops(True)
        self.pool = QThreadPool.globalInstance()
        self._jobs = set()
        self._busy = False
        self._busy_doc = None          # the sheet a background calculation is changing (None: a modal task)
        self._busy_label = ""
        self.find_dlg = None
        self.clipboard_note = ""
        self._clip = None
        self.settings = settings()
        self.zoom = float(self.settings.value("zoom", 1.0) or 1.0)
        self.autofilter = self.settings.value("autofilter", "true") != "false"
        self.summary_row = self.settings.value("summary_row", "false") == "true"
        from getdata import GetData
        self.getdata = GetData(self)
        icon = os.path.join(HERE, "assets", "icon.png")
        if os.path.exists(icon):
            self.setWindowIcon(QIcon(icon))
        self._build_actions()
        self.quality_on = self.settings.value("quality_bars", "false") == "true"
        self.actions["quality_bars"].blockSignals(True)
        self.actions["quality_bars"].setChecked(self.quality_on)
        self.actions["quality_bars"].blockSignals(False)
        self._build_ribbon()

        central = QWidget()
        v = QVBoxLayout(central)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        host = QWidget()
        host.setObjectName("FormulaBarHost")
        host.setAttribute(Qt.WA_StyledBackground, True)
        bar = QHBoxLayout(host)
        bar.setContentsMargins(6, 5, 6, 5)
        bar.setSpacing(4)
        self.name_box = QLineEdit()
        self.name_box.setObjectName("NameBox")
        self.name_box.setFixedWidth(118)
        self.name_box.setPlaceholderText(tr("Go to: C1500"))
        self.name_box.setToolTip(tr("Name box: type a cell (C1500), a row number or a column letter and press Enter"))
        self.name_box.returnPressed.connect(self.goto_from_box)
        self.fb_cancel = QToolButton()
        self.fb_ok = QToolButton()
        self.fb_fx = QToolButton()
        for b, tip in ((self.fb_cancel, "Cancel (Esc)"), (self.fb_ok, "Enter (Enter)"),
                       (self.fb_fx, "Insert function (Shift+F3)")):
            b.setObjectName("FxButton")
            b.setToolTip(tr(tip))
            b.setIconSize(QSize(16, 16))
        self.fb_cancel.clicked.connect(self.formula_bar_cancel)
        self.fb_ok.clicked.connect(lambda: self.formula_bar_enter(move=None))
        self.fb_fx.clicked.connect(lambda: self.insert_function())
        self.formula_bar = FormulaBar(self)
        FormulaAssist.columns_fn = staticmethod(lambda: (self.sheet().doc.columns if self.sheet() else []))
        FormulaAssist.sheets_fn = staticmethod(lambda: [self.tabs.widget(i).doc.title for i in range(self.tabs.count())
                                                        if self.tabs.widget(i) is not self.sheet()])
        FormulaAssist.sheet_cols_fn = staticmethod(
            lambda n: (self.find_sheet_doc(n).columns if self.find_sheet_doc(n) else []))
        self.formula_bar.setFont(QFont("Consolas" if os.name == "nt" else "Monospace", 10))
        bar.addWidget(self.name_box)
        bar.addSpacing(4)
        bar.addWidget(self.fb_cancel)
        bar.addWidget(self.fb_ok)
        bar.addWidget(self.fb_fx)
        bar.addWidget(self.formula_bar, 1)
        v.addWidget(host)
        self.fbar_host = host
        self.tabs = QTabWidget()
        self.tabs.setObjectName("SheetTabs")
        self.tabs.setTabPosition(QTabWidget.South)
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.tabBar().tabBarDoubleClicked.connect(self.rename_sheet)
        self.tabs.tabBar().setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self.tab_menu)
        self.edit_sheet = None           # the sheet where a cell / formula-bar entry is open
        self.tabs.currentChanged.connect(lambda *_: (self._tab_changed_edit(), self.update_status(),
                                                     self.on_current_changed(), self.on_selection_changed(),
                                                     self._steps_follow()))
        self.add_sheet_btn = QToolButton()
        self.add_sheet_btn.setObjectName("AddSheet")
        self.add_sheet_btn.setToolTip(tr("New sheet"))
        self.add_sheet_btn.clicked.connect(self.new_sheet)
        self.tabs.setCornerWidget(self.add_sheet_btn, Qt.BottomLeftCorner)
        self.stack = QStackedWidget()
        self.welcome = WelcomeWidget(self)
        self.stack.addWidget(self.welcome)
        self.stack.addWidget(self.tabs)
        v.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        from PySide6.QtWidgets import QDockWidget
        from tools_ui import ProfilePanel
        self.profile_panel = ProfilePanel(self)
        self.profile_dock = QDockWidget(tr("Column profile"), self)
        self.profile_dock.setObjectName("ProfileDock")
        self.profile_dock.setWidget(self.profile_panel)
        self.profile_dock.setAllowedAreas(Qt.RightDockWidgetArea | Qt.LeftDockWidgetArea)
        self.addDockWidget(Qt.RightDockWidgetArea, self.profile_dock)
        self.profile_dock.hide()
        from steps_ui import AutoRefresh, StepsPanel
        self.steps_panel = StepsPanel(self)
        self.steps_dock = QDockWidget(tr("Applied steps"), self)
        self.steps_dock.setObjectName("StepsDock")
        self.steps_dock.setWidget(self.steps_panel)
        self.steps_dock.setAllowedAreas(Qt.RightDockWidgetArea | Qt.LeftDockWidgetArea)
        self.addDockWidget(Qt.RightDockWidgetArea, self.steps_dock)
        self.steps_dock.hide()
        self.steps_dock.visibilityChanged.connect(lambda on: (self.actions["steps_panel"].blockSignals(True),
                                                              self.actions["steps_panel"].setChecked(on),
                                                              self.actions["steps_panel"].blockSignals(False),
                                                              on and self.steps_panel.load_sheet()))
        self.auto_refresh = AutoRefresh(self)
        import query as _query
        try:
            _query.PARAMS.update(json.loads(self.settings.value("query_params", "{}") or "{}"))
        except ValueError:
            pass
        _query.SHEET_LOOKUP = lambda t: self.find_sheet_doc(t)
        self.last_report = None
        self.profile_dock.visibilityChanged.connect(lambda on: (self.actions["profile"].blockSignals(True),
                                                                self.actions["profile"].setChecked(on),
                                                                self.actions["profile"].blockSignals(False),
                                                                on and self.profile_panel.schedule()))

        self.lbl_mode = QLabel(tr("Ready"))
        self.lbl_info = QLabel()
        self.lbl_file = QLabel()
        self.lbl_file.setStyleSheet("font-weight: 600;")
        self.lbl_sel = QLabel()
        self.lbl_cpu = QLabel(tr(f"⚙ {os.cpu_count()} CPU threads · Polars pool {pl.thread_pool_size()}"))
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        sb.showMessage = lambda m, t=0: self._flash(tr(m), t)
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self.update_status)
        sb.addWidget(self.lbl_mode)
        sb.addWidget(self.lbl_file)
        self.lbl_open = QLabel()
        self.lbl_open.setStyleSheet("color: #1a7f37; font-weight: 600;")
        self._open_timer = QTimer(self)
        self._open_timer.setSingleShot(True)
        self._open_timer.timeout.connect(lambda: self.lbl_open.setText(""))
        sb.addWidget(self.lbl_open)
        sb.addWidget(self.lbl_info, 1)
        self.bg_box = QWidget()                       # a calculation running in the background (window stays usable)
        bl = QHBoxLayout(self.bg_box)
        bl.setContentsMargins(0, 0, 0, 0)
        self.bg_label = QLabel()
        self.bg_bar = QProgressBar()
        self.bg_bar.setRange(0, 0)
        self.bg_bar.setMaximumWidth(110)
        self.bg_bar.setMaximumHeight(12)
        self.bg_bar.setTextVisible(False)
        self.bg_cancel = QPushButton(tr("Cancel"))
        self.bg_cancel.setFlat(True)
        bl.addWidget(self.bg_label)
        bl.addWidget(self.bg_bar)
        bl.addWidget(self.bg_cancel)
        self.bg_box.hide()
        self._bg_cancel_fn = None
        self.bg_cancel.clicked.connect(lambda: self._bg_cancel_fn() if self._bg_cancel_fn else None)
        sb.addPermanentWidget(self.bg_box)
        sb.addPermanentWidget(self.lbl_sel)
        sb.addPermanentWidget(self.lbl_cpu)
        self.zoom_ctl = ZoomControl()
        self.zoom_ctl.set_zoom(self.zoom)
        self.zoom_ctl.changed.connect(self.set_zoom)
        sb.addPermanentWidget(self.zoom_ctl)
        self._stats_timer = QTimer(self)
        self._stats_timer.setSingleShot(True)
        self._stats_timer.setInterval(120)
        self._stats_timer.timeout.connect(self._update_selection_stats)

        import formula as _formula
        _formula.SHEET_LOOKUP = self.find_sheet_doc
        _formula.SHEET_NAMES = lambda: [self.tabs.widget(i).doc.title for i in range(self.tabs.count())]
        import sheetlinks
        sheetlinks.OPEN = lambda: [self.tabs.widget(i).doc for i in range(self.tabs.count())]
        self._xsheet_tokens = {}
        self._xsheet_undone = []                      # sheets that show older results after an undo
        self._xsheet_changed = weakref.WeakSet()      # sheets that were changed since they were opened
        self._follow_later = []
        self._xsheet_timer = QTimer(self)
        self._xsheet_timer.setInterval(1200)
        self._xsheet_timer.timeout.connect(self._check_cross_sheet)
        self._xsheet_timer.start()
        self._autosave_timer = QTimer(self)
        self._autosave_timer.timeout.connect(self.autosave)
        self._autosave_timer.start(4 * 60 * 1000)
        QTimer.singleShot(400, self._recovery_start)
        self.refresh_theme()
        self.update_status()
        self._show_welcome_if_empty()
        self.editor_finished()
        QTimer.singleShot(3000, self.check_updates)

    # ---- actions
    def _act(self, key, text, fn, shortcut=None, tip=None, icon=None, checkable=False):
        a = QAction(tr(text), self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
            a.setShortcutContext(Qt.WindowShortcut)
        tip_text = tr(tip) if tip else a.text().replace("&&", "&").rstrip("…")
        if shortcut:
            tip_text += f"  ({QKeySequence(shortcut).toString(QKeySequence.NativeText)})"
        a.setToolTip(tip_text)
        a.setStatusTip(tr(tip) if tip else "")
        a.setCheckable(checkable)
        if checkable:
            a.toggled.connect(lambda on: fn(on))
        else:
            def run(*_):
                if key not in self._SAFE_WHILE_BUSY and self._busy_doc is not None and self.read_only_blocked():
                    return
                fn()
            a.triggered.connect(run)
        self.actions[key] = a
        if icon:
            self._icons[key] = icon
        self.addAction(a)
        return a

    # what can still be done on a sheet whose data is being calculated in the background (only looking)
    _SAFE_WHILE_BUSY = {"new", "open", "open_opts", "copy", "select_all", "goto", "help", "about", "updates", "logs",
                        "notices", "settings", "zoom_in", "zoom_out", "zoom_100", "dark", "shortcuts", "tour",
                        "feedback", "freeze_panes", "freeze_top", "freeze_first", "freeze_here", "unfreeze",
                        "gd_csv", "gd_excel", "gd_folder", "gd_json", "gd_parquet", "gd_web", "gd_sqlite", "gd_odbc",
                        "gd_db", "gd_clip", "quit", "steps_panel", "params", "quality_bars"}

    def _build_actions(self):
        self.actions = {}
        self._icons = {}
        self._icons_extra = []
        A = self._act
        A("new", "New sheet", self.new_sheet, "Ctrl+N", icon="file-plus")
        A("open", "Open…", self.open_file, "Ctrl+O", icon="folder-open")
        A("open_opts", "Open with options…", self.open_with_options, icon="folder-clock")
        A("save", "Save", self.save, "Ctrl+S", icon="save")
        A("save_as", "Save as…", self.save_as, "Ctrl+Shift+S", icon="save")
        QShortcut(QKeySequence("F12"), self, activated=self.save_as)
        A("export_view", "Export filtered rows…", self.export_view, icon="file-output")
        A("export_workbook", "Export all sheets to one Excel workbook…", self.export_workbook, icon="file-output")
        A("close_tab", "Close tab", lambda: self.close_tab(self.tabs.currentIndex()), "Ctrl+W", icon="x")
        A("quit", "Exit", self.close, "Ctrl+Q", icon="log-out")
        A("undo", "Undo", self.undo, "Ctrl+Z", icon="undo-2")
        A("redo", "Redo", self.redo, "Ctrl+Y", icon="redo-2")
        A("cut", "Cut", self.cut, "Ctrl+X", icon="scissors")
        A("copy", "Copy", self.copy, "Ctrl+C", icon="copy")
        A("paste", "Paste", self.paste, "Ctrl+V", icon="clipboard-paste")
        A("paste_values", "Paste values only", lambda: self.paste(values_only=True), "Ctrl+Shift+V",
          icon="clipboard-paste")
        A("clear_cells", "Clear contents", self.clear_cells, icon="eraser", tip="Clear contents (Delete)")
        A("fill_down", "Fill down", self.fill_down, "Ctrl+D", icon="arrow-down-to-line")
        A("fill_right", "Fill right", self.fill_right, "Ctrl+R", icon="arrow-right-to-line")
        A("select_all", "Select all", self.select_all, icon="table-2")
        A("find", "Find…", lambda: self.show_find(False), "Ctrl+F", icon="search")
        A("replace", "Replace…", lambda: self.show_find(True), "Ctrl+H", icon="replace")
        A("goto", "Go to…", self.goto_dialog, "Ctrl+G", icon="text-search")
        A("sort_asc", "Sort A → Z", lambda: self.quick_sort(False), icon="arrow-up-a-z")
        A("sort_desc", "Sort Z → A", lambda: self.quick_sort(True), icon="arrow-down-z-a")
        A("sort", "Custom sort…", self.sort_dialog, icon="list-filter")
        A("filter", "Filter", self.toggle_autofilter, "Ctrl+Shift+L", icon="funnel", checkable=True,
          tip="Filter buttons on the column headers (like Excel's AutoFilter)")
        self.actions["filter"].blockSignals(True)
        self.actions["filter"].setChecked(self.autofilter)
        self.actions["filter"].blockSignals(False)
        A("adv_filter", "Advanced filter…", self.filter_dialog, icon="list-filter",
          tip="Filter with a formula, e.g. =AND([City]=\"Madrid\", [Price]>100)")
        A("filter_col", "Filter this column…", self.filter_column, icon="funnel")
        A("filter_value", "Filter by selected cell's value", self.filter_by_value, icon="funnel")
        A("clear_filter", "Clear sort && filter", self.clear_view, icon="funnel-x")
        A("remove_dups", "Remove duplicates…", self.remove_duplicates, icon="copy-x")
        A("group", "Group by / Pivot table…", self.group_dialog, "Ctrl+Shift+P", icon="group")
        A("join", "Merge with another file…", self.join_dialog, icon="merge")
        A("col_stats", "Column statistics", self.column_stats, icon="info")
        A("new_formula", "New formula column…", self.new_formula, "Ctrl+Shift+F", icon="square-function")
        A("edit_formula", "Edit formula of column…", self.edit_formula, icon="square-function")
        A("insert_function", "Insert function…", self.insert_function, "Shift+F3", icon="square-function")
        A("autosum", "AutoSum", lambda: self.autosum("SUM"), "Alt+=", icon="sigma",
          tip="AutoSum: adds the selected numbers below them, or starts =SUM( in the cell")
        A("insert_col", "Insert empty column", self.insert_column, icon="between-vertical-start")
        A("rename_col", "Rename column…", self.rename_column, icon="text-cursor-input")
        A("change_type", "Change type…", self.change_type, icon="type")
        A("materialize", "Convert formula to values", self.materialize, icon="layers")
        A("delete_col", "Delete column(s)", self.delete_columns, icon="trash-2")
        A("move_left", "Move column left", lambda: self.move_column(-1), "Ctrl+Alt+Left", icon="arrow-big-left")
        A("move_right", "Move column right", lambda: self.move_column(1), "Ctrl+Alt+Right", icon="arrow-big-right")
        A("insert_row", "Insert row", self.insert_row, "Ctrl+Shift++", icon="between-horizontal-start")
        A("delete_rows", "Delete selected rows", self.delete_rows, "Ctrl+-", icon="list-x")
        A("autofit", "AutoFit column width", self.autofit, icon="arrow-left-right")
        A("help", "Formula reference", self.show_help, "F1", icon="book-open")
        A("about", "About", self.about, icon="info")
        A("chart", "Chart…", self.chart_dialog, "F11", icon="chart-column")
        A("recalc", "Recalculate formulas", self.recalculate, "F9", icon="refresh-cw")
        A("recipe_show", "Recorded steps / save recipe…", self.recipe_dialog, icon="list-checks")
        A("recipe_apply", "Apply recipe…", self.apply_recipe, icon="wand-sparkles")
        gd = self.getdata
        A("gd_csv", "From Text/CSV…", gd.text_csv, icon="file-text")
        A("gd_excel", "From Excel workbook…", gd.workbook, icon="file-spreadsheet")
        A("gd_folder", "From Folder…", gd.folder, icon="folder-open")
        A("gd_json", "From JSON…", gd.json_file, icon="braces")
        A("gd_parquet", "From Parquet…", gd.parquet, icon="layers")
        A("gd_web", "From Web…", gd.web, icon="globe")
        A("gd_sqlite", "From SQLite database…", gd.sqlite, icon="database")
        A("gd_db", "From PostgreSQL, MySQL, SQL Server…", gd.database, icon="database",
          tip="Connect to a database without installing a driver; big results stream to disk")
        A("gd_odbc", "From other databases (ODBC)…", gd.odbc, icon="database")
        A("gd_clip", "From Clipboard", gd.clipboard, icon="clipboard-paste")
        A("refresh", "Refresh", gd.refresh, "Alt+F5", icon="refresh-cw",
          tip="Load this sheet's source again (file, folder, database or web)")
        A("refresh_all", "Refresh all", self.refresh_all, "Ctrl+Alt+F5", icon="refresh-cw",
          tip="Refresh every sheet that has a source, in the right order (sheets that read other sheets last)")
        A("steps_panel", "Applied steps", self.toggle_steps, icon="layers", checkable=True,
          tip="The source and the recorded steps of this sheet: preview, edit, reorder, delete, then apply")
        A("params", "Parameters…", self.edit_params, icon="braces",
          tip="Values such as a folder or a year that sources can use as {Name}")
        A("ref_sheet", "Reference this sheet", self.reference_sheet, icon="copy",
          tip="A new sheet that starts from this sheet's result and has its own steps")
        A("append_sheets", "Append sheets…", self.append_sheets, icon="rows-3",
          tip="Stack the rows of several open sheets into a new sheet (refreshable)")
        A("merge_sheet", "Merge with sheet…", self.merge_with_sheet, icon="merge",
          tip="Bring columns from another open sheet by a key column (a step that Refresh repeats)")
        A("quality_bars", "Column quality bars", self.toggle_quality, icon="list-checks", checkable=True,
          tip="A thin bar under each header: valid (green), empty (grey) and errors (red) in the first 10,000 rows")
        A("conv_errors", "Conversion errors", self.show_conversion_errors, icon="info",
          tip="Rows whose values could not be converted by a Change type step")
        A("sample", "Open sample data (1M rows)", self.open_sample, icon="sparkles")
        A("updates", "Check for updates", lambda: self.check_updates(manual=True), icon="refresh-cw")
        A("logs", "Open log folder", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(__import__("crash").log_dir())),
          icon="file-text")
        A("notices", "Third-party licences", self.show_notices, icon="scroll-text")
        A("settings", "Settings…", lambda: SettingsDialog(self).exec(), "Ctrl+,", icon="settings")
        A("zoom_in", "Zoom in", lambda: self.zoom_step(1), "Ctrl+=", icon="zoom-in")
        A("zoom_out", "Zoom out", lambda: self.zoom_step(-1), "Ctrl+_", icon="zoom-out")
        A("zoom_100", "100%", lambda: self.set_zoom(1.0), "Ctrl+Alt+0", icon="table")
        A("project_light", "Small project files (link to the source CSV instead of copying its data)",
          self.set_project_light, icon="settings", checkable=True,
          tip="Projects save only the steps and a link to the source CSV; the file must stay where it is")
        self.actions["project_light"].blockSignals(True)
        self.actions["project_light"].setChecked(self.settings.value("project_light", "false") == "true")
        self.actions["project_light"].blockSignals(False)
        A("dark", "Dark mode", self.toggle_dark, icon="settings", checkable=True)
        self.actions["dark"].blockSignals(True)
        self.actions["dark"].setChecked(self.settings.value("theme", "light") == "dark")
        self.actions["dark"].blockSignals(False)
        A("fmt_general", "General", lambda: self.set_format({"kind": "general"}), icon="type")
        A("fmt_number", "Number  1,234.50", lambda: self.set_format({"kind": "number", "dec": 2}), icon="hash")
        A("fmt_integer", "Number  1,235", lambda: self.set_format({"kind": "number", "dec": 0}), icon="hash")
        A("fmt_eur", "Currency  1,234.50 €", lambda: self.set_format({"kind": "currency", "dec": 2, "sym": "€"}),
          icon="euro")
        A("fmt_usd", "Currency  $1,234.50", lambda: self.set_format({"kind": "currency", "dec": 2, "sym": "$"}),
          icon="euro")
        A("fmt_percent", "Percent  12.5%", lambda: self.set_format({"kind": "percent", "dec": 1}), icon="percent")
        A("fmt_sci", "Scientific  1.23E+04", lambda: self.set_format({"kind": "scientific", "dec": 2}), icon="hash")
        A("dec_more", "Increase decimals", lambda: self.change_decimals(1), icon="decimals-arrow-right")
        A("dec_less", "Decrease decimals", lambda: self.change_decimals(-1), icon="decimals-arrow-left")
        A("clean_trim", "Trim spaces", lambda: self.clean("trim"), icon="brush-cleaning")
        A("clean_clean", "Clean (spaces and invisible characters)", lambda: self.clean("clean"), icon="brush-cleaning")
        A("clean_upper", "UPPER CASE", lambda: self.clean("upper"), icon="type")
        A("clean_lower", "lower case", lambda: self.clean("lower"), icon="type")
        A("clean_proper", "Proper Case", lambda: self.clean("proper"), icon="type")
        A("fill_blanks_down", "Fill empty cells from above", self.fill_blanks_down, icon="arrow-down-to-line")
        A("fill_blanks_with", "Fill empty cells with…", self.fill_blanks_with, icon="text-cursor-input")
        A("remove_empty", "Remove empty rows", self.remove_empty_rows, icon="list-x")
        A("first_row_headers", "Use first row as column names", self.first_row_as_headers, icon="table-properties",
          tip="After pasting data with its headers into a new sheet: the first row becomes the column names "
              "and columns of numbers or dates get the right type")
        A("split_col", "Split column…", self.split_column, icon="split")
        A("merge_cols", "Merge columns…", self.merge_columns, icon="combine")
        A("fix_spelling", "Fix similar spellings…", self.fix_spellings, icon="spell-check")
        A("dup_highlight", "Highlight duplicate values", lambda: self.cf_quick({"type": "dup", "style": {"bg": "#ffc7ce", "fg": "#9c0006"}}),
          icon="copy-check")
        A("dup_show", "Show only duplicate rows", self.show_duplicates, icon="funnel")
        A("compare", "Compare two sheets…", self.compare_sheets, icon="git-compare")
        A("quality", "Data quality report", self.quality_report, icon="list-checks",
          tip="Per column: empty cells, distinct values, extra spaces, numbers stored as text, duplicates")
        A("rand_sample", "Random sample…", self.random_sample, icon="sparkles",
          tip="Copy a random sample of the rows into a new sheet to explore quickly")
        A("split_file", "Split into several files…", self.split_file, icon="split",
          tip="Cut the sheet into files of N rows each, or one file per value of a column")
        A("by_date", "Group by date…", self.group_by_date, icon="calendar",
          tip="Totals per day, week, month, quarter or year")
        A("match_names", "Match names…", self.match_names, icon="spell-check",
          tip="Match company or person names written differently (Ltd, GmbH, accents, capitals)")
        A("sql", "SQL query…", self.sql_query, "Ctrl+Alt+Q", icon="square-terminal")
        A("pivot", "PivotTable…", self.pivot_designer, icon="table-properties")
        A("profile", "Column profile", self.toggle_profile, "Ctrl+Alt+P", icon="panel-right", checkable=True,
          tip="Panel with blanks, distinct values, statistics and the most frequent values of the selected column")
        A("summary_row", "Summary row", self.toggle_summary_row, icon="sigma", checkable=True,
          tip="A row under the column headers with Sum, Average, Min, Max or Count of the shown rows. "
              "Click a cell of that row to choose the function.")
        self.actions["summary_row"].blockSignals(True)
        self.actions["summary_row"].setChecked(self.summary_row)
        self.actions["summary_row"].blockSignals(False)
        A("save_project", "Save project (all sheets, formulas, formats)…", lambda: self.save_project(), icon="file-archive")
        A("pdf", "Export to PDF / Print…", self.export_pdf, "Ctrl+P", icon="printer")
        A("schedule", "Schedule a recipe…", self.schedule_recipe, icon="calendar-clock")
        A("shortcuts", "Keyboard shortcuts", self.show_shortcuts, "Ctrl+F1", icon="keyboard")
        A("tour", "Quick tour", self.show_tour, icon="graduation-cap")
        A("feedback", "Send feedback…", lambda: __import__("extras").FeedbackDialog(self).exec(), icon="message-square")
        A("cf_manage", "Manage rules…", self.cf_manage, icon="palette")
        A("cf_clear_sel", "Clear rules from selected columns", self.cf_clear_selected, icon="eraser")
        A("cf_clear_all", "Clear rules from the whole sheet", self.cf_clear_all, icon="eraser")
        A("validation", "Data validation…", self.validation_dialog, icon="list-checks")
        A("customize_ribbon", "Customize the ribbon…", self.customize_ribbon, icon="settings")
        A("table_format", "Format as table", lambda: self.format_table(None), "Ctrl+T", icon="table")
        A("table_name", "Table name…", self.table_rename, icon="table-properties")
        A("table_banded", "Banded rows", self.table_toggle_banded, icon="rows-3")
        A("table_remove", "Remove table", self.table_remove, icon="eraser")
        A("flash_fill", "Flash Fill", self.flash_fill, "Ctrl+E", icon="wand-sparkles")
        A("fmt_bold", "Bold", lambda: self.toggle_font("bold"), "Ctrl+B", icon="bold")
        A("fmt_italic", "Italic", lambda: self.toggle_font("italic"), "Ctrl+I", icon="italic")
        A("fmt_underline", "Underline", lambda: self.toggle_font("underline"), "Ctrl+U", icon="underline")
        A("fmt_left", "Align left", lambda: self.set_align("left"), icon="align-left")
        A("fmt_center", "Center", lambda: self.set_align("center"), icon="align-center")
        A("fmt_right", "Align right", lambda: self.set_align("right"), icon="align-right")
        A("fmt_fg", "Text colour", lambda: self.pick_color("fg"), icon="baseline")
        A("fmt_bg", "Fill colour", lambda: self.pick_color("bg"), icon="paint-bucket")
        A("fmt_clear", "Clear formatting", self.clear_formatting, icon="eraser")
        A("freeze_panes", "Freeze panes (rows above and columns left of the selected cell)", lambda: self.freeze_panes("both"), icon="snowflake")
        A("freeze_top", "Freeze top row", lambda: self.freeze_panes("top"), icon="snowflake")
        A("freeze_first", "Freeze first column", lambda: self.freeze_panes("first"), icon="snowflake")
        A("freeze_here", "Freeze columns up to the selection", lambda: self.freeze(None), icon="snowflake")
        A("unfreeze", "Unfreeze panes", lambda: self.freeze_panes("none"), icon="snowflake")
        A("hide_rows", "Hide rows", self.hide_rows, "Ctrl+9", icon="eye-off")
        A("unhide_rows", "Unhide rows", self.unhide_rows, "Ctrl+Shift+9", icon="eye")
        A("unhide_all_rows", "Unhide all rows", self.unhide_all_rows, icon="eye")
        A("hide_cols", "Hide columns", self.hide_columns, "Ctrl+0", icon="eye-off")
        A("unhide_cols", "Unhide columns", self.unhide_columns, "Ctrl+Shift+0", icon="eye")
        QShortcut(QKeySequence("F5"), self, activated=self.goto_dialog)
        QShortcut(QKeySequence("Shift+F11"), self, activated=self.new_sheet)
        QShortcut(QKeySequence("Ctrl+PgDown"), self, activated=lambda: self.step_sheet(1))
        QShortcut(QKeySequence("Ctrl+PgUp"), self, activated=lambda: self.step_sheet(-1))
        QShortcut(QKeySequence("Ctrl++"), self, activated=self.insert_row)
        QShortcut(QKeySequence("Ctrl+F4"), self, activated=lambda: self.close_tab(self.tabs.currentIndex()))
        QShortcut(QKeySequence("Ctrl+Alt+V"), self, activated=lambda: self.paste(values_only=True))
        self._default_shortcuts = {k: act.shortcut().toString() for k, act in self.actions.items()}
        self.apply_custom_shortcuts()
        self.format_menu = QMenu(tr("Number format"), self)
        for k in ("fmt_general", "fmt_number", "fmt_integer", "fmt_eur", "fmt_usd", "fmt_percent", "fmt_sci", None,
                  "dec_more", "dec_less"):
            self.format_menu.addSeparator() if k is None else self.format_menu.addAction(self.actions[k])

    def _build_ribbon(self):
        a = self.actions
        fm = QMenu(self)
        fm.setObjectName("FileMenu")
        for k in ("new", "open", "open_opts", "recent", None, "save", "save_as", "save_project", "project_light", "export_view", "export_workbook", "pdf",
                  None, "recipe_show", "recipe_apply", "schedule", None, "settings", "customize_ribbon", "shortcuts", None,
                  "close_tab", "quit"):
            if k == "recent":
                self.recent_menu = fm.addMenu(tr("Open recent"))
                self.recent_menu.aboutToShow.connect(self._fill_recent)
                continue
            fm.addSeparator() if k is None else fm.addAction(a[k])
        import condfmt as CF
        self.cf_menu = QMenu(tr("Conditional formatting"), self)
        hm = self.cf_menu.addMenu(tr("Highlight cells rules"))
        for t in ("gt", "lt", "between", "eq", "contains", "blank", "dup"):
            hm.addAction(tr(CF.TYPES[t][0] + "…"), lambda t=t: self.cf_add(t))
        tm = self.cf_menu.addMenu(tr("Top / bottom rules"))
        for t in ("top", "toppct", "bottom", "bottompct", "above", "below"):
            tm.addAction(tr(CF.TYPES[t][0].replace("N", "10") + "…"), lambda t=t: self.cf_add(t))
        bm = self.cf_menu.addMenu(tr("Data bars"))
        for label, c in CF.BAR_COLORS:
            bm.addAction(tr(label), lambda c=c: self.cf_quick({"type": "bars", "colors": [c]}))
        sm = self.cf_menu.addMenu(tr("Colour scales"))
        for label, cols in CF.SCALES:
            sm.addAction(tr(label), lambda cols=cols: self.cf_quick({"type": "scale", "colors": cols}))
        self.cf_menu.addSeparator()
        self.cf_menu.addAction(tr("New rule with a formula…"), lambda: self.cf_add("formula"))
        self.cf_menu.addSeparator()
        for k in ("cf_clear_sel", "cf_clear_all", "cf_manage"):
            self.cf_menu.addAction(a[k])
        self.clean_menu = QMenu(tr("Clean"), self)
        for k in ("save_project", "pdf", "clean_trim", "clean_clean", None, "clean_upper", "clean_lower", "clean_proper", None,
                  "fill_blanks_down", "fill_blanks_with", "remove_empty", "first_row_headers", None, "split_col", "merge_cols", "fix_spelling"):
            self.clean_menu.addSeparator() if k is None else self.clean_menu.addAction(a[k])
        self.dup_menu = QMenu(tr("Duplicates"), self)
        for k in ("dup_highlight", "dup_show", "remove_dups"):
            self.dup_menu.addAction(a[k])
        self.freeze_menu = QMenu(tr("Freeze"), self)
        for k in ("freeze_panes", "freeze_top", "freeze_first", "freeze_here", "unfreeze"):
            self.freeze_menu.addAction(a[k])
        self.getdata_menu = QMenu(tr("Get data"), self)
        for k in ("gd_csv", "gd_excel", "gd_folder", "gd_json", "gd_parquet", None, "gd_db", "gd_sqlite", "gd_odbc", None,
                  "gd_web", "gd_clip"):
            self.getdata_menu.addSeparator() if k is None else self.getdata_menu.addAction(a[k])
        self.getdata_menu.addSeparator()
        self.sources_menu = self.getdata_menu.addMenu(tr("Recent sources"))
        self.sources_menu.aboutToShow.connect(self._fill_sources)
        fm.insertMenu(fm.actions()[3], self.getdata_menu)
        self.ribbon = Ribbon(fm, [a["save"], a["undo"], a["redo"]])
        self.ribbon.file_btn.setText(tr("File"))
        self.ribbon.collapse_btn.setToolTip(tr("Collapse the ribbon (double-click a tab)"))
        sum_menu = QMenu(self)
        for fn in ("SUM", "AVERAGE", "COUNT", "MAX", "MIN"):
            label = F_display(fn)
            sum_menu.addAction(label, lambda fn=fn: self.autosum(fn))
        sort_menu = QMenu(self)
        for k in ("sort_asc", "sort_desc", "sort"):
            sort_menu.addAction(a[k])

        p = self.ribbon.add_page(tr("Home"))
        g = p.group(tr("Clipboard"))
        g.large(a["paste"])
        g.small(a["cut"]); g.small(a["copy"]); g.small(a["paste_values"]); g.end_column()
        g = p.group(tr("Font"))
        g.small(a["fmt_bold"], text=tr("Bold")); g.small(a["fmt_italic"], text=tr("Italic")); g.small(a["fmt_underline"], text=tr("Underline")); g.end_column()
        self.fg_menu = self._color_menu("fg")
        self.bg_menu = self._color_menu("bg")
        g.small(a["fmt_fg"], self.fg_menu, text=tr("Text colour")); g.small(a["fmt_bg"], self.bg_menu, text=tr("Fill colour")); g.small(a["fmt_clear"], text=tr("Clear format")); g.end_column()
        g.small(a["fmt_left"], text=tr("Left")); g.small(a["fmt_center"], text=tr("Center")); g.small(a["fmt_right"], text=tr("Right")); g.end_column()
        g = p.group(tr("Number"))
        self.fmt_btn = g.large(a["fmt_number"], self.format_menu, text=tr("Format"))
        g.small(a["fmt_eur"], text=tr("Currency")); g.small(a["fmt_percent"], text=tr("Percent")); g.small(a["fmt_general"], text=tr("General")); g.end_column()
        g.small(a["dec_more"], text=tr("Decimals +")); g.small(a["dec_less"], text=tr("Decimals −")); g.end_column()
        g = p.group(tr("Styles"))
        cf_act = QAction(ui_icon("palette", 32), tr("Conditional formatting"), self)
        cf_act.triggered.connect(lambda: self.cf_menu.exec(QCursor.pos()))
        self._icons_extra.append((cf_act, "palette"))
        g.large(cf_act, self.cf_menu, text=tr("Conditional\nformatting"))
        g = p.group(tr("Cells"))
        g.small(a["insert_row"]); g.small(a["delete_rows"], text=tr("Delete rows")); g.small(a["autofit"], text=tr("AutoFit")); g.end_column()
        g.small(a["insert_col"], text=tr("Insert column")); g.small(a["delete_col"], text=tr("Delete column")); g.small(a["rename_col"], text=tr("Rename")); g.end_column()
        g = p.group(tr("Editing"))
        g.large(a["autosum"])
        g.small(a["fill_down"]); g.small(a["fill_right"]); g.small(a["clear_cells"]); g.end_column()
        g = p.group(tr("Sort & Filter"))
        g.large(a["filter"])
        g.small(a["sort_asc"]); g.small(a["sort_desc"]); g.small(a["clear_filter"], text=tr("Clear")); g.end_column()
        find_menu = QMenu(self)
        for k in ("find", "replace", "goto"):
            find_menu.addAction(a[k])
        g = p.group(tr("Find"))
        fa = QAction(ui_icon("search", 32), tr("Find"), self)
        fa.triggered.connect(lambda: self.actions["find"].trigger())
        self._icons_extra.append((fa, "search"))
        g.large(fa, find_menu, text=tr("Find &&\nselect"))

        p = self.ribbon.add_page(tr("Insert"))
        g = p.group(tr("Columns"))
        g.large(a["new_formula"])
        g.small(a["insert_col"], text=tr("Insert column")); g.small(a["move_left"], text=tr("Move left")); g.small(a["move_right"], text=tr("Move right")); g.end_column()
        g = p.group(tr("Rows"))
        g.large(a["insert_row"])
        self.table_menu = QMenu(self)
        self.table_menu.aboutToShow.connect(self._fill_table_menu)
        g = p.group(tr("Tables"))
        g.large(a["table_format"], self.table_menu, text=tr("Format as\ntable"))
        g.small(a["table_name"], text=tr("Table name")); g.small(a["table_banded"], text=tr("Banded rows")); g.small(a["table_remove"], text=tr("Remove table")); g.end_column()
        g = p.group(tr("Analysis"))
        g.large(a["pivot"]); g.large(a["chart"]); g.large(a["group"], text=tr("Group\nby"))
        g = p.group(tr("Sheets"))
        g.large(a["new"]); g.large(a["sample"], text=tr("Sample\ndata"))

        p = self.ribbon.add_page(tr("Formulas"))
        g = p.group(tr("Function library"))
        g.large(a["insert_function"], text=tr("Insert\nfunction"))
        g.large(a["autosum"], sum_menu)
        cat_menus = self._function_menus()
        for cat, ic in (("Math", "calculator"), ("Logical", "braces" if False else "check"), ("Text", "type"),
                        ("Date & time", "calendar"), ("Lookup", "search")):
            act = QAction(ui_icon(ic, 32), F_category(cat), self)
            act.triggered.connect(lambda *_, m=cat_menus[cat]: m.exec(QCursor.pos()))
            self._icons_extra.append((act, ic))
            b = g.large(act, cat_menus[cat], text=F_category(cat).replace(" ", "\n", 1))
            b.setPopupMode(QToolButton.InstantPopup)
        g = p.group(tr("Formula columns"))
        g.large(a["new_formula"])
        g.small(a["edit_formula"], text=tr("Edit formula")); g.small(a["materialize"], text=tr("To values")); g.end_column()
        g = p.group(tr("Calculation"))
        g.large(a["recalc"])
        g = p.group(tr("Help"))
        g.large(a["help"])

        p = self.ribbon.add_page(tr("Data"))
        g = p.group(tr("Get & transform data"))
        gd_act = QAction(ui_icon("database", 32), tr("Get data"), self)
        gd_act.triggered.connect(lambda: self.getdata_menu.exec(QCursor.pos()))
        self._icons_extra.append((gd_act, "database"))
        b = g.large(gd_act, self.getdata_menu, text=tr("Get\ndata"))
        g.large(a["gd_csv"], text=tr("Text/\nCSV"))
        g.small(a["gd_web"], text=tr("From Web")); g.small(a["gd_folder"], text=tr("From Folder"))
        g.small(a["gd_excel"], text=tr("From Excel")); g.end_column()
        g.small(a["gd_db"], text=tr("From Database")); g.small(a["gd_clip"], text=tr("From Clipboard"))
        rs = QAction(ui_icon("folder-clock", 16), tr("Recent sources"), self)
        self._icons_extra.append((rs, "folder-clock"))
        g.small(rs, self.sources_menu); g.end_column()
        g = p.group(tr("Queries"))
        g.large(a["refresh"]); g.large(a["steps_panel"], text=tr("Applied\nsteps"))
        g.small(a["refresh_all"]); g.small(a["params"]); g.small(a["conv_errors"], text=tr("Errors")); g.end_column()
        g.small(a["ref_sheet"], text=tr("Reference")); g.small(a["append_sheets"], text=tr("Append"))
        g.small(a["merge_sheet"], text=tr("Merge sheets")); g.end_column()
        g.small(a["quality_bars"], text=tr("Quality bars")); g.small(a["join"]); g.small(a["export_view"]); g.end_column()
        g = p.group(tr("Clean & fix"))
        cl = QAction(ui_icon("brush-cleaning", 32), tr("Clean"), self)
        cl.triggered.connect(lambda: self.clean_menu.exec(QCursor.pos()))
        self._icons_extra.append((cl, "brush-cleaning"))
        g.large(cl, self.clean_menu, text=tr("Clean\ndata"))
        dp = QAction(ui_icon("copy-check", 32), tr("Duplicates"), self)
        dp.triggered.connect(lambda: self.dup_menu.exec(QCursor.pos()))
        self._icons_extra.append((dp, "copy-check"))
        g.large(dp, self.dup_menu, text=tr("Dupli-\ncates"))
        g.small(a["split_col"]); g.small(a["merge_cols"]); g.small(a["fix_spelling"], text=tr("Fix spellings")); g.end_column()
        g = p.group(tr("Sort & Filter"))
        g.large(a["sort"]); g.large(a["filter"])
        g.small(a["sort_asc"]); g.small(a["sort_desc"]); g.small(a["clear_filter"]); g.end_column()
        g.small(a["adv_filter"]); g.small(a["validation"], text=tr("Validation")); g.small(a["flash_fill"]); g.end_column()
        g = p.group(tr("Data tools"))
        g.large(a["profile"], text=tr("Column\nprofile"))
        g.large(a["summary_row"], text=tr("Summary\nrow"))
        g.small(a["change_type"]); g.small(a["col_stats"]); g.small(a["filter_value"], text=tr("Filter by value")); g.end_column()
        g = p.group(tr("Analysis"))
        g.large(a["pivot"]); g.large(a["chart"]); g.small(a["group"], text=tr("Group by")); g.small(a["compare"], text=tr("Compare"))
        g.small(a["sql"], text=tr("SQL query")); g.end_column()
        g.small(a["quality"], text=tr("Data quality")); g.small(a["rand_sample"], text=tr("Random sample")); g.small(a["by_date"], text=tr("Group by date")); g.end_column()
        g.small(a["split_file"], text=tr("Split file")); g.small(a["match_names"], text=tr("Match names")); g.end_column()
        g = p.group(tr("Automation"))
        g.large(a["recipe_show"], text=tr("Recorded\nsteps")); g.large(a["recipe_apply"], text=tr("Apply\nrecipe"))
        g.large(a["schedule"], text=tr("Schedule\nrecipe"))

        p = self.ribbon.add_page(tr("View"))
        g = p.group(tr("Zoom"))
        g.large(a["zoom_in"]); g.large(a["zoom_out"]); g.large(a["zoom_100"])
        g = p.group(tr("Columns"))
        g.large(a["autofit"])
        g = p.group(tr("Show"))
        g.large(a["profile"], text=tr("Column\nprofile"))
        g = p.group(tr("Window"))
        fz = QAction(ui_icon("snowflake", 32), tr("Freeze"), self)
        fz.triggered.connect(lambda: self.freeze_menu.exec(QCursor.pos()))
        self._icons_extra.append((fz, "snowflake"))
        g.large(fz, self.freeze_menu, text=tr("Freeze\npanes"))
        g.small(a["hide_cols"]); g.small(a["unhide_cols"]); g.end_column()
        g.small(a["hide_rows"]); g.small(a["unhide_rows"]); g.end_column()
        g = p.group(tr("Appearance"))
        self.dark_btn = g.large(a["dark"])
        g = p.group(tr("Options"))
        g.large(a["settings"])

        p = self.ribbon.add_page(tr("Help"))
        g = p.group(tr("Learn"))
        g.large(a["help"]); g.large(a["tour"], text=tr("Quick\ntour")); g.large(a["shortcuts"], text=tr("Keyboard\nshortcuts"))
        g.large(a["sample"], text=tr("Sample\ndata"))
        g = p.group(tr("Support"))
        g.large(a["feedback"], text=tr("Send\nfeedback"))
        g.small(a["updates"]); g.small(a["logs"]); g.small(a["notices"]); g.end_column()
        g.large(a["about"])
        self._builtin_names = ["Home", "Insert", "Formulas", "Data", "View", "Help"]
        self._builtin_tabs = self.ribbon.bar.count()
        self.ribbon.bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ribbon.bar.customContextMenuRequested.connect(self._ribbon_menu)
        import ribbon_custom
        ribbon_custom.apply(self)
        self.setMenuWidget(self.ribbon)

    def _function_menus(self):
        import functions as FN
        menus = {}
        for cat in FN.CATEGORIES:
            m = QMenu(self)
            names = sorted((n for n, e in FN.FUNCTIONS.items() if e["category"] == cat or
                            (cat == "Math" and e["category"] == "Statistical") or
                            (cat == "Logical" and e["category"] == "Information")),
                           key=lambda n: FN.display_name(FN.FUNCTIONS[n]))
            for n in names:
                e = FN.FUNCTIONS[n]
                act = m.addAction(FN.display_name(e), lambda n=n: self.insert_function(n))
                act.setToolTip(FN.syntax(e) + "\n" + FN.description(e))
            m.setToolTipsVisible(True)
            menus[cat] = m
        return menus

    def refresh_theme(self):
        for k, name in self._icons.items():
            self.actions[k].setIcon(ui_icon(name, 32))
        for act, name in getattr(self, "_icons_extra", []):
            act.setIcon(ui_icon(name, 32))
        self.actions["dark"].setIcon(ui_icon("sun" if THEME["name"] == "dark" else "layers", 32))
        if os.path.exists(os.path.join(HERE, "assets", "icons", "moon.svg")):
            self.actions["dark"].setIcon(ui_icon("sun" if THEME["name"] == "dark" else "moon", 32))
        self.ribbon._update_collapse_icon()
        self.fb_cancel.setIcon(ui_icon("x", 16))
        self.fb_ok.setIcon(ui_icon("check", 16))
        self.fb_fx.setIcon(ui_icon("square-function", 16))
        self.add_sheet_btn.setIcon(ui_icon("plus", 16))
        self.welcome.refresh()
        for i in range(self.tabs.count()):
            self.tabs.widget(i).grid.invalidate(relayout=False)

    # ---- helpers
    def sheet(self) -> SheetWidget | None:
        return self.tabs.currentWidget()

    def current_col(self):
        s = self.sheet()
        if not s:
            return None
        cols = s.selected_columns()
        return s.doc.columns[cols[0]] if cols else None

    def error(self, msg):
        QMessageBox.warning(self, APP_NAME, tr(msg))

    def busy_with(self, doc):
        """True while a background calculation is changing this sheet's data."""
        return self._busy and self._busy_doc is not None and self._busy_doc is doc

    def run_task(self, label, fn, on_done=None, cancellable=False, watch=None, background=None):
        """Run fn in a worker thread. background=<document>: no window-blocking dialog; only that sheet waits
        (the rest of the window can still be used), with the progress shown in the status bar."""
        if self._busy:
            self.statusBar().showMessage(tr("Wait a moment – still working on: ") + self._busy_label, 5000)
            return
        label = tr(label)
        self._busy = True
        self._busy_label = label.rstrip("…")
        self._busy_doc = background
        dlg = None
        if background is None:
            dlg = QProgressDialog(label, None, 0, 0, self)
            dlg.setWindowTitle(APP_NAME)
            dlg.setWindowModality(Qt.WindowModal)
            dlg.setMinimumDuration(0)
            if not cancellable:
                dlg.setCancelButton(None)
            else:
                dlg.setCancelButtonText(tr("Cancel"))
            dlg.hide()
        t0 = time.time()
        tick = QTimer(self)
        def tick_label():
            extra = ""
            if watch:                              # a file being written: show how much of it exists so far
                done_b = sum(os.path.getsize(p) for p in watch if os.path.isfile(p))
                if done_b:
                    extra = f" – {done_b / 1024 ** 3:.2f} GB written" if done_b > 1024 ** 3 else \
                        f" – {done_b / 1024 ** 2:.0f} MB written"
            if dlg is None:
                self.bg_label.setText(f"{label} {time.time() - t0:.0f} s")
                return
            dlg.setLabelText(tr(f"{label}\n{time.time() - t0:.0f} s{extra or ' – using all CPU cores'}"))
        tick.timeout.connect(tick_label)
        tick.start(500)
        if dlg is not None:
            QTimer.singleShot(250, lambda: dlg.show() if self._busy else None)
        else:
            self.bg_label.setText(label)
            self.bg_label.setToolTip(tr("Calculating in the background. You can scroll, switch sheets and work "
                                        "in other sheets meanwhile; this sheet can be edited again when it is done."))
            self.bg_cancel.setVisible(cancellable)
            self.bg_box.show()
        job = _Job(fn)
        job.cancelled = False
        self._jobs.add(job)

        def finish():
            tick.stop()
            if dlg is not None:
                dlg.close()
            else:
                self.bg_box.hide()
                self._bg_cancel_fn = None
            self._busy = False
            self._busy_doc = None
            self._jobs.discard(job)
            self.lbl_info.setToolTip(f"Last operation: {time.time() - t0:.2f} s")

        def discard(res):                      # a cancelled task's result is thrown away (its files are cleaned up)
            for d in (res if isinstance(res, (list, tuple)) else [res]):
                d = d[0] if isinstance(d, tuple) and d else d
                if getattr(d, "large", False) and hasattr(d, "close"):
                    try:
                        d.close()
                    except Exception:  # noqa: BLE001
                        pass

        def cancel():
            if job.cancelled or not self._busy:
                return
            job.cancelled = True
            finish()
            hook, self._on_fail = getattr(self, "_on_fail", None), None
            if hook:
                hook()
            self.statusBar().showMessage(tr("Cancelled."), 6000)

        if cancellable:
            if dlg is not None:
                dlg.canceled.connect(cancel)
            else:
                self._bg_cancel_fn = cancel

        def ok(res):
            if job.cancelled:
                return discard(res)
            finish()
            self._on_fail = None
            if on_done:
                on_done(res)

        def fail(msg):
            if job.cancelled:
                return
            finish()
            hook, self._on_fail = getattr(self, "_on_fail", None), None
            if hook:
                hook()
            s = self.sheet()
            if s:
                s.full_refresh()
            self.error(msg)

        job.sig.done.connect(ok)
        job.sig.fail.connect(fail)
        self.pool.start(job)

    def _steps_follow(self):
        p = getattr(self, "steps_panel", None)
        if p is not None and p.isVisible() and p.sheet is not self.sheet():
            p.load_sheet()

    def after_change(self, sheet=None):
        sheet = sheet or self.sheet()
        if getattr(self, "steps_panel", None) is not None:
            QTimer.singleShot(0, self.steps_panel.sync)
        if not sheet:
            return
        self.follow_moves()
        sheet.full_refresh()
        self.update_tab_title(sheet)
        self.on_current_changed()
        if sheet.doc.formula_errors:
            msg = "\n".join(f"• {k}: {v}" for k, v in list(sheet.doc.formula_errors.items())[:5])
            self.statusBar().showMessage("Formula problem – " + msg.replace("\n", "  "), 15000)

    def rename_sheet(self, i=None):
        """Double-click a tab (or right-click ▸ Rename sheet) to give the sheet a name; formulas can then
        refer to it, e.g. Prices![Price]."""
        if not isinstance(i, int) or i < 0:
            i = self.tabs.currentIndex()
        sh = self.tabs.widget(i) if 0 <= i < self.tabs.count() else None
        if sh is None:
            return
        name, ok = QInputDialog.getText(self, tr("Rename sheet"), tr("Sheet name:"), text=sh.doc.title)
        name = (name or "").strip()
        if ok and name:
            sh.doc.title = name
            self.follow_moves()                       # formulas that name the sheet use the new name
            self.update_tab_title(sh)
            if self.sheet() is sh:
                self.update_status()

    def tab_menu(self, pos):
        i = self.tabs.tabBar().tabAt(pos)
        if i < 0:
            return
        m = QMenu(self)
        m.addAction(tr("Rename sheet…"), lambda: self.rename_sheet(i))
        m.addAction(tr("Close"), lambda: self.close_tab(i))
        m.exec(self.tabs.tabBar().mapToGlobal(pos))

    def _unique_title(self, name):
        """A tab title that is just the sheet name (no file name); " (2)" is added only if another tab has it."""
        have = {self.tabs.widget(i).doc.title for i in range(self.tabs.count())}
        t, n = name, 2
        while t in have:
            t, n = f"{name} ({n})", n + 1
        return t

    def update_tab_title(self, sheet):
        i = self.tabs.indexOf(sheet)
        if i >= 0:
            self.tabs.setTabText(i, ("● " if sheet.doc.dirty else "") + sheet.doc.title)
            full = sheet.doc.path or getattr(sheet.doc, "source", None) or ""
            self.tabs.setTabToolTip(i, (f"{sheet.doc.title}\n{full}" if full else sheet.doc.title))

    def add_doc(self, doc):
        sheet = SheetWidget(self, doc)
        doc.linked_title = doc.title
        self._xsheet_tokens[id(doc)] = self._xsheet_token(doc)
        i = self.tabs.addTab(sheet, doc.title)
        self._show_welcome_if_empty()
        self.tabs.setCurrentIndex(i)
        self.update_tab_title(sheet)
        sheet.table.setFocus()
        if doc.n_rows:
            sheet.goto(0, 0)
        return sheet

    _NEEDS_SHEET = ("save", "save_as", "export_view", "export_workbook", "close_tab", "undo", "redo", "cut", "copy", "paste",
                    "clear_cells", "fill_down", "fill_right", "select_all", "paste_values", "find", "replace", "goto", "sort_asc",
                    "sort_desc", "sort", "filter", "filter_col", "filter_value", "clear_filter", "remove_dups",
                    "group", "join", "col_stats", "new_formula", "edit_formula", "insert_function", "autosum", "adv_filter", "refresh",
                    "insert_col", "rename_col", "change_type", "materialize", "delete_col", "move_left",
                    "move_right", "insert_row", "delete_rows", "autofit", "chart", "recalc", "recipe_show",
                    "recipe_apply", "fmt_general", "fmt_number", "fmt_integer", "fmt_eur", "fmt_usd",
                    "fmt_percent", "fmt_sci", "dec_more", "dec_less", "cf_manage", "cf_clear_sel",
                    "cf_clear_all", "validation", "flash_fill", "fmt_bold", "fmt_italic", "fmt_underline", "fmt_left", "fmt_center", "fmt_right", "fmt_fg", "fmt_bg", "fmt_clear", "freeze_panes", "freeze_top", "freeze_first", "freeze_here", "unfreeze", "hide_cols", "unhide_cols",
                    "save_project", "pdf", "clean_trim", "clean_clean", "clean_upper", "clean_lower", "clean_proper", "fill_blanks_down",
                    "fill_blanks_with", "remove_empty", "first_row_headers", "split_col", "merge_cols", "fix_spelling", "dup_highlight",
                    "dup_show", "compare", "sql", "pivot", "quality", "rand_sample", "split_file", "by_date", "match_names",
                    "steps_panel", "ref_sheet", "append_sheets", "merge_sheet", "conv_errors")

    def _update_enabled(self):
        has = self.tabs.count() > 0
        for k in self._NEEDS_SHEET:
            self.actions[k].setEnabled(has)
        self.format_menu.setEnabled(has)
        self.fbar_host.setVisible(has)

    def _show_welcome_if_empty(self):
        self._update_enabled()
        if self.tabs.count():
            self.stack.setCurrentWidget(self.tabs)
        else:
            self.welcome.refresh()
            self.stack.setCurrentWidget(self.welcome)

    def _flash(self, msg, ms=0):
        """Transient message in the status bar's info area (keeps the zoom and stats in place)."""
        self.lbl_info.setText(msg)
        if ms:
            self._flash_timer.start(ms)

    def update_status(self):
        s = self.sheet()
        if not s:
            self.lbl_info.setText(tr("Open a CSV file (Ctrl+O) or drop it on the window."))
            self.lbl_file.setText("")
            self.setWindowTitle(APP_NAME)
            return
        d = s.doc
        proj = getattr(d, "project_path", None) or ""       # Ctrl+S saves into the project, so show that
        full = proj or d.path or getattr(d, "source", None) or ""
        fname = os.path.basename(full) if full else ""
        self.lbl_file.setText(f"📄 {fname}  ·" if fname else "")
        src = d.path or getattr(d, "source", None) or ""
        self.lbl_file.setToolTip(full + (f"\n{tr('Data from')}: {src}" if proj and src else ""))
        if d.view_idx is not None and d.filter_text:
            txt = tr(f"{d.n_rows:,} rows (filtered from {d.total_rows:,}) × {d.n_cols:,} columns")
        else:
            txt = tr(f"{d.n_rows:,} rows × {d.n_cols:,} columns")
        if d.sort_spec:
            txt += f"   ·  {tr('sorted by')} " + ", ".join(f"{c} {'↓' if desc else '↑'}" for c, desc in d.sort_spec)
        if d.filter_text:
            txt += f"   ·  {tr('filter:')} {d.filter_text}"
        if d.large:
            txt += f"   ·  {tr('Large-file mode (data on disk)')}"
            if (d.formulas or d.regions) and (d.overlay or getattr(d, "stale_formulas", False)):
                txt += f"  –  {tr('press F9 to recalculate formulas')}"
        elif d.overlay:
            txt += f"   ·  {len(d.overlay):,} {tr('pending edits')}"
        self.lbl_info.setText(txt)
        if fname and fname.lower() != d.title.lower() and fname not in d.title:
            self.setWindowTitle(f"{fname} – {d.title} – {APP_NAME}")
        else:
            self.setWindowTitle(f"{d.title} – {APP_NAME}")

    # ---- formula bar / navigation
    def formula_bar_editing(self):
        return getattr(self, "formula_bar", None) is not None and self.formula_bar.editing

    def read_only_blocked(self):
        s = self.sheet()
        if s and getattr(s, "loading", False):
            self.statusBar().showMessage(tr("Still loading the file – editing is possible in a moment."), 4000)
            return True
        if s and self.busy_with(s.doc):
            self.statusBar().showMessage(tr("This sheet is still calculating – you can edit it again in a moment "
                                            "(other sheets can be used meanwhile)."), 5000)
            return True
        return False

    def edit_target(self):
        """The line edit that holds the formula being typed (cell editor or formula bar), even on a hidden sheet."""
        src = getattr(self, "edit_sheet", None)
        if src is None:
            return None
        if self.formula_bar.editing:
            return self.formula_bar
        ed = src.grid.editor
        return None if ed.isHidden() else ed

    def sheet_ref_prefix(self, sheet):
        """'Sheet2!' (quoted when needed) for a reference to a cell of `sheet` typed on another sheet."""
        import analysis
        title = sheet.doc.title
        tail = re.split(r"\s[–-]\s", title)[-1].strip()
        cands = [tail, os.path.splitext(tail)[0], os.path.splitext(title)[0], title]
        for c in cands:
            if c and self.find_sheet_doc(c) is sheet.doc:
                name = c
                break
        else:
            name = analysis.table_name(title, set())
        if re.fullmatch(r"[A-Za-z_][\w.]*", name):
            return name + "!"
        return "'" + name.replace("'", "''") + "'!"

    def xedit_return(self):
        src = getattr(self, "edit_sheet", None)
        if src is not None:
            self.tabs.setCurrentWidget(src)

    def xedit_finish(self, how):
        """Enter on another sheet: the formula is entered into the cell it was typed in."""
        src = getattr(self, "edit_sheet", None)
        ed = self.edit_target()
        if src is None or ed is None:
            return
        text = ed.text()
        self.tabs.setCurrentWidget(src)
        if ed is self.formula_bar:
            self.formula_bar_enter(block=how == "block", move=None if how in ("block", "stay") else how)
        else:
            src.grid._editor_finished(text, how)

    def xedit_cancel(self):
        src = getattr(self, "edit_sheet", None)
        if src is None:
            return
        self.tabs.setCurrentWidget(src)
        if self.formula_bar.editing:
            self.formula_bar_cancel()
        else:
            src.grid.cancel_edit()

    def _tab_changed_edit(self):
        for i in range(self.tabs.count()):
            g = self.tabs.widget(i).grid
            g.point_span = g.point_cell = None
        s = self.sheet()
        src = getattr(self, "edit_sheet", None)
        if src is not None and s is self.edit_sheet:
            ed = self.edit_target()
            if ed is not None:
                ed.setFocus()
        elif src is not None and s is not None:
            self._auto_reference(s)
        self.update_mode()

    def _auto_reference(self, s):
        """Switching sheets while a formula is open puts the reference of the cell / column selected on the new
        sheet into the formula (Excel does the same); a reference from an earlier switch is replaced."""
        ed = self.edit_target()
        g = s.grid
        if ed is None or not s.doc.n_cols or not s.doc.n_rows:
            return
        auto = getattr(self, "_auto_ref", None)
        if auto and auto[0] is ed:
            _, a, b, ref = auto
            t = ed.text()
            if t[a:b] == ref and ed.cursorPosition() == b:
                ed.setText(t[:a] + t[b:])
                ed.setCursorPosition(a)
        self._auto_ref = None
        if not g.can_point():
            return
        a = ed.cursorPosition()
        g.insert_ref(g.block(), cols=g.mode == "cols")
        b = ed.cursorPosition()
        self._auto_ref = (ed, a, b, ed.text()[a:b])

    def editor_started(self, editor):
        self.edit_sheet = self.sheet() if editor is self.formula_bar else editor.grid.sheet
        self.fb_cancel.setEnabled(True)
        self.fb_ok.setEnabled(True)
        if editor is not self.formula_bar:
            if getattr(self, "_mirrored", None) is not editor:
                editor.textChanged.connect(self._mirror_editor)
                self._mirrored = editor
            self._mirror_editor(editor.text())
        self.update_mode()

    def _mirror_editor(self, text):
        if not self.formula_bar.editing:
            self.formula_bar.setText(text)

    def editor_finished(self):
        self.edit_sheet = None
        self._auto_ref = None
        self.fb_cancel.setEnabled(False)
        self.fb_ok.setEnabled(False)
        ed = getattr(self, "_mirrored", None)
        if ed is not None:
            try:
                ed.textChanged.disconnect(self._mirror_editor)
            except (RuntimeError, TypeError):
                pass
            self._mirrored = None
        self.update_mode()

    def update_mode(self):
        s = self.sheet()
        g = s.grid if s else None
        src = self.edit_sheet
        if g is not None and src is not None and src is not s:
            ed = src.grid.editor
            mode = "Point" if g.point_span else ("Enter" if getattr(ed, "enter_mode", True) else "Edit")
        elif g is not None and (g.editor.isVisible() or self.formula_bar.editing):
            if g.point_span:
                mode = "Point"
            elif g.editor.isVisible():
                mode = "Enter" if g.editor.enter_mode else "Edit"
            else:
                mode = "Edit"
        else:
            mode = "Ready"
        self.lbl_mode.setText(tr(mode))

    def on_current_changed(self):
        s = self.sheet()
        if self.edit_sheet is not None or self.formula_bar.editing or (s is not None and s.grid.editor.isVisible()):
            return
        cur = s.current_abs() if s else None
        if not cur or cur[1] >= len(s.doc.columns):
            self.name_box.clear()
            self.formula_bar.clear()
            return
        pos, ci = cur
        r0, c0, r1, c1 = s.block()
        if (r0, c0) != (r1, c1) and s.grid.mode == "cells":
            self.name_box.setText(f"{r1 - r0 + 1:,}R × {c1 - c0 + 1}C" if s.grid.drag == "select"
                                  else f"{col_letter(ci)}{pos + 1}")
        else:
            self.name_box.setText(f"{col_letter(ci)}{pos + 1}")
        self.formula_bar.setText(s.grid.entry_text(pos, ci))
        self.formula_bar.setCursorPosition(0)
        col = s.doc.columns[ci]
        self.formula_bar.setToolTip(tr("Formula column: every row uses this formula. Typing in one cell replaces "
                                       "the formula in that cell only.") if col in s.doc.formulas else "")

    def formula_bar_enter(self, block=False, move="down"):
        s = self.sheet()
        cur = s.current_abs() if s else None
        text = self.formula_bar.text()
        self.formula_bar.editing = False
        self.formula_bar.assist.hide_tip()
        if not cur:
            return self.editor_finished()
        g = s.grid
        g.point_span = g.point_cell = None
        g.editor.hide()
        if block:
            self.commit_entry(text, block=True)
        elif text != g.entry_text(*cur):
            self.commit_entry(text, block=False)
        self.editor_finished()
        g.setFocus()
        if move:
            g.move_in_selection(move)
        self.on_current_changed()

    def formula_bar_cancel(self):
        s = self.sheet()
        self.formula_bar.editing = False
        self.formula_bar.assist.hide_tip()
        if s:
            s.grid.cancel_edit()
            s.grid.setFocus()
        self.editor_finished()
        self.on_current_changed()

    def goto_from_box(self):
        s = self.sheet()
        t = self.name_box.text().strip().replace(".", "").replace(",", "").upper()
        if not s or not t:
            return
        m = re.fullmatch(r"([A-Z]{1,3})?(\d+)?(?::([A-Z]{1,3})?(\d+)?)?", t)
        if not m or not (m.group(1) or m.group(2)):
            return self.error("Type a cell like C1500, a range like A1:C20, a row number like 250000, "
                              "or a column letter like F.")
        cur = s.current_abs() or (0, 0)
        col = letters_to_index(m.group(1)) if m.group(1) else cur[1]
        row = int(m.group(2)) - 1 if m.group(2) else cur[0]
        col, row = min(col, s.doc.n_cols - 1), max(0, min(row, s.doc.n_rows - 1))
        if m.group(3) or m.group(4):
            c2 = min(letters_to_index(m.group(3)) if m.group(3) else col, s.doc.n_cols - 1)
            r2 = max(0, min(int(m.group(4)) - 1 if m.group(4) else row, s.doc.n_rows - 1))
            s.grid.set_selection((row, col), (r2, c2))
        elif m.group(1) and not m.group(2):
            s.grid.set_selection((s.grid.stop, col), None, mode="cols")
        else:
            s.goto(row, col)
        s.grid.setFocus()

    def goto_dialog(self):
        """F5 / Ctrl+G, like Excel's Go To: a cell (C1500), a range (A1:C20), a row number or a column letter."""
        s = self.sheet()
        if s:
            t, ok = QInputDialog.getText(self, tr("Go to"), tr("Reference (C1500, A1:C20, 250000 or F):"))
            if ok and t.strip():
                self.name_box.setText(t.strip())
                self.goto_from_box()

    def step_sheet(self, d):
        n = self.tabs.count()
        if n > 1:
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + d) % n)
            s = self.sheet()
            if s:
                s.grid.setFocus()

    def on_selection_changed(self):
        self._stats_timer.start()
        if getattr(self, "profile_panel", None) is not None:
            self.profile_panel.schedule()

    def _update_selection_stats(self):
        s = self.sheet()
        if not s or not s.doc.n_cols or not s.doc.n_rows:
            self.lbl_sel.setText("")
            return
        full = s.full_columns_selected()
        if len(full) == 1:
            col = s.doc.columns[full[0]]
            self._stats_token = token = object()
            self.lbl_sel.setText(tr(f"Whole column {col} → calculating…"))
            job = _Job(lambda: s.doc.quick_stats(col))
            self._jobs.add(job)

            def shown(st):
                self._jobs.discard(job)
                if getattr(self, "_stats_token", None) is token:
                    parts = [f"{tr(k)}: {fmt_value(round(v, 4) if isinstance(v, float) else v)}" for k, v in st.items()]
                    self.lbl_sel.setText(tr(f"Whole column {col} → ") + "   ".join(parts))

            def failed(_msg):
                self._jobs.discard(job)
                self.lbl_sel.setText("")
            job.sig.done.connect(shown)
            job.sig.fail.connect(failed)
            if not self._busy:
                self.pool.start(job)
            return
        self._stats_token = None
        blocks = [b for b, _m in getattr(s.grid, "extra", [])] + [s.block()]
        sizes = [(b[2] - b[0] + 1) * (b[3] - b[1] + 1) for b in blocks]
        if sum(sizes) < 2:
            self.lbl_sel.setText("")
            return
        if sum(sizes) > 500_000 or any(b[2] - b[0] + 1 > 50_000 for b in blocks):
            self.lbl_sel.setText(f"{tr('Count')}: {sum(sizes):,} {tr('cells')}")
            return
        nums, count = [], 0
        for r0, c0, r1, c1 in blocks:
            rows, _, _ = s.doc.get_block(r0, r1 - r0 + 1, exact_text)
            for row in rows:
                for v in row[c0:c1 + 1]:
                    if v != "":
                        count += 1
                        try:
                            nums.append(float(v.replace(",", "")))
                        except ValueError:
                            pass
        txt = tr(f"Count: {count:,}")
        if nums:
            txt = f"{tr('Average')}: {fmt_value(sum(nums) / len(nums))}    " + txt + \
                  f"    {tr('Sum')}: {fmt_value(sum(nums))}"
        self.lbl_sel.setText(txt)

    # ---- editing
    def validation_dialog(self):
        s = self.sheet()
        if not s:
            return
        import validation
        from validation_ui import ValidationDialog
        cols = [s.doc.columns[c] for c in s.selected_columns()]
        dlg = ValidationDialog(self, s.doc, cols)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            rule = dlg.rule()
        except ValueError as e:
            return self.error(str(e))
        rs = validation.rules(s.doc)
        for c in cols:
            if rule is None:
                rs.pop(c, None)
            else:
                rs[c] = dict(rule)
        s.grid.viewport().update()
        self.statusBar().showMessage(tr("Data validation set for ") + ", ".join(cols) if rule else tr("Data validation removed."), 4000)

    def edit_cells(self, sheet, items):
        import validation
        if self.busy_with(sheet.doc):
            self.read_only_blocked()
            sheet.full_refresh()
            return
        msg = validation.first_error(sheet.doc, items)
        if msg:
            self.error(msg)
            sheet.full_refresh()
            return
        doc = sheet.doc
        heavy = any(isinstance(t, str) and t.startswith("=") and len(t) > 1 for _, _, t in items) and \
            (doc.large or doc.n_rows > 200_000)
        if heavy:                 # a formula on a big table: calculated in the background, the window stays usable
            def work():
                if doc.set_cells(items):
                    doc.commit()
            return self.run_task("Calculating the formula…", work, lambda _: self.after_change(sheet), background=doc)
        try:
            need = doc.set_cells(items)
        except Exception as e:  # noqa: BLE001
            self.error(str(e).split("\n\nThis error occurred")[0])
            sheet.full_refresh()
            return
        if need:
            self.run_task("Recalculating formulas…", doc.commit, lambda _: self.after_change(sheet), background=doc)
        else:
            self.after_change(sheet)

    def _big(self, s, cells):
        return s.doc.large or cells > 200_000

    def _fill_task(self, label, s, fn, select=None, force_task=False, then=None):
        def done(_res):
            self.after_change(s)
            if select is not None:
                s.grid.select_block(select)
            if then:
                then()
        if force_task or self._big(s, (select[2] - select[0] + 1) * (select[3] - select[1] + 1) if select else 0):
            self.run_task(label, fn, done, background=s.doc)
        else:
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                s.full_refresh()
                return self.error(str(e).split("\n\nThis error occurred")[0])
            done(None)

    def commit_entry(self, text, block=False):
        """The user typed text (a value or =formula) into the active cell, or Ctrl+Enter for the selection."""
        if self.read_only_blocked():
            return
        s = self.sheet()
        cur = s.current_abs() if s else None
        if not cur:
            return
        text = close_parens(text)
        entry = as_entry(text)
        if entry != text:                       # '+A1*2' → '=+A1*2', unless it is not a valid formula ('-abc')
            try:
                s.doc.compile(entry)
                text = entry
            except Exception:  # noqa: BLE001
                pass
        if block and s.grid.mode != "cells" or block and s.block()[0:2] != s.block()[2:4]:
            blk = s.block()
            self._fill_task("Filling the selection…", s, lambda: fill.enter_in_block(s.doc, text, cur, blk), blk)
            return
        self.edit_cells(s, [(cur[0], s.doc.columns[cur[1]], text)])

    def clear_cells(self):
        if self.read_only_blocked():
            return
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        block = s.block()
        blocks = [b for b, _m in getattr(s.grid, "extra", [])] + [block]     # (more of them: Ctrl+click)
        if sum((b[2] - b[0] + 1) * (b[3] - b[1] + 1) for b in blocks) <= 5000:
            cols = s.doc.columns
            items = [(p, cols[c], "") for (a0, b0, a1, b1) in blocks for p in range(a0, a1 + 1)
                     for c in range(b0, b1 + 1)]
            self.edit_cells(s, items)
        else:
            self._fill_task("Clearing…", s, lambda: s.doc.one_step(
                lambda: [fill.clear_block(s.doc, b) for b in blocks]), block)

    def do_fill(self, src, dst):
        """Fill handle / Ctrl+D / Ctrl+R: copy formulas with relative references, continue series."""
        if self.read_only_blocked():
            return
        s = self.sheet()
        if not s:
            return
        n = (dst[2] - dst[0] + 1) * (dst[3] - dst[1] + 1)
        self.statusBar().showMessage(tr(f"Filling {n:,} cells…"), 3000)
        import validation

        def job():
            doc = s.doc
            fill.fill(doc, src, dst)
            msg = validation.first_error_block(doc, dst)
            if msg:
                doc.undo()
                raise ValueError(msg)
        self._fill_task("Filling…", s, job, dst)

    # ---- customizable ribbon
    def customize_ribbon(self):
        import ribbon_custom
        d = ribbon_custom.CustomizeDialog(self)
        if d.exec():
            ribbon_custom.save(self.settings, d.cfg)
            ribbon_custom.apply(self, d.cfg)

    def _ribbon_menu(self, pos):
        m = QMenu(self)
        m.addAction(self.actions["customize_ribbon"])
        m.addAction(tr("Collapse the ribbon"), lambda: self.ribbon.set_collapsed(not self.ribbon.collapsed))
        m.exec(self.ribbon.bar.mapToGlobal(pos))

    # ---- tables
    def _table_names(self, skip=None):
        return [d.table["name"] for d in (self.tabs.widget(i).doc for i in range(self.tabs.count()))
                if d is not skip and getattr(d, "table", None)]

    def _ask_open_tables(self, tables):
        """True = open each Excel table as its own tab, False = open the whole sheets, None = cancel."""
        names = ", ".join(t["name"] for t in tables[:8]) + (" …" if len(tables) > 8 else "")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(tr("Excel tables"))
        box.setText(tr(f"This workbook has {len(tables)} Excel table(s): {names}"))
        box.setInformativeText(tr("Open each table as its own tab, or open the whole sheets?"))
        b_tables = box.addButton(tr("Open the tables"), QMessageBox.AcceptRole)
        b_sheets = box.addButton(tr("Open whole sheets"), QMessageBox.ActionRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(b_tables)
        box.exec()
        c = box.clickedButton()
        return True if c is b_tables else False if c is b_sheets else None

    def _fill_table_menu(self):
        import xltables
        m = self.table_menu
        m.clear()
        s = self.sheet()
        cur = (getattr(s.doc, "table", None) or {}).get("style") if s else None
        for label, style, hc, bc in xltables.STYLES:
            act = m.addAction(ui_icon("table", 16), tr(label), lambda st=style: self.format_table(st))
            act.setCheckable(True)
            act.setChecked(style == cur)
        m.addSeparator()
        m.addAction(self.actions["table_remove"])

    def format_table(self, style):
        """Ctrl+T / Format as table. With two or more rows selected (cells) only that range becomes the table: its
        first row is the header. Otherwise the whole sheet is the table (coloured column headers, banded rows).
        Saved as a real Excel table in .xlsx."""
        import xltables
        s = self.sheet()
        if not s or not s.doc.n_cols:
            return
        doc = s.doc
        g = s.grid
        t = getattr(doc, "table", None)
        reg = None
        if g.mode == "cells":
            r0, c0, r1, c1 = s.block()
            whole = r0 == 0 and r1 >= doc.n_rows - 1 and c0 == 0 and c1 >= doc.n_cols - 1
            if r1 > r0 and not whole:
                rids = doc.rids_range(r0, r1).to_list()
                if len(rids) > 50_000:
                    return self.error("Select at most 50,000 rows for a table, or select a single cell to make the whole sheet a table.")
                reg = {"hdr": int(rids[0]), "rid0": int(min(rids)), "rid1": int(max(rids)), "rids": [int(x) for x in rids],
                       "cols": [doc.columns[c] for c in range(c0, c1 + 1)]}
        with cellstyle.undoable(doc, styles=False):
            if t:
                t = dict(t)
                t["style"] = style or t.get("style") or xltables.DEFAULT_STYLE
                if reg is not None or g.mode == "cells":
                    t["range"] = reg
            else:
                name = xltables.clean_name(re.sub(r"\.[A-Za-z0-9]{1,5}$", "", doc.title.split("–")[-1].strip()) or "Table",
                                           self._table_names(doc))
                t = xltables.make(name, style)
                t["range"] = reg
            doc.table = t
        self._table_changed(s)

    def _table_changed(self, s):
        s.grid._page = None
        s.grid.viewport().update()
        self.after_change(s)

    def table_rename(self):
        import xltables
        s = self.sheet()
        if not s:
            return
        t = getattr(s.doc, "table", None)
        if not t:
            self.format_table(None)
            t = s.doc.table
        name, ok = QInputDialog.getText(self, tr("Table name"), tr("Table name:"), text=t["name"])
        name = name.strip()
        if not ok or name == t["name"]:
            return
        bad = xltables.valid_name(name)
        if not bad and name.lower() in {n.lower() for n in self._table_names(s.doc)}:
            bad = "Another sheet already has a table with that name."
        if bad:
            return self.error(bad)
        t = dict(t)
        t["name"] = name
        with cellstyle.undoable(s.doc, styles=False):
            s.doc.table = t
        self._table_changed(s)

    def table_toggle_banded(self):
        s = self.sheet()
        t = getattr(s.doc, "table", None) if s else None
        if not t:
            return
        with cellstyle.undoable(s.doc, styles=False):
            s.doc.table = dict(t, banded=not t.get("banded", True))
        self._table_changed(s)

    def table_remove(self):
        s = self.sheet()
        if s and getattr(s.doc, "table", None):
            with cellstyle.undoable(s.doc, styles=False):
                s.doc.table = None
            self._table_changed(s)

    def _set_hidden_rows(self, s, hidden):
        import autofilter
        doc = s.doc
        cf = dict(autofilter.filters_of(doc))
        try:
            cond = autofilter.hidden_condition(hidden)
        except ValueError as e:
            return self.error(str(e))
        if cond:
            cf[autofilter.HIDDEN] = {"kind": "custom", "cond": cond, "label": "Hidden rows"}
        else:
            cf.pop(autofilter.HIDDEN, None)
        doc.hidden_rows = set(hidden)
        self.apply_col_filters(s, cf)

    def hide_rows(self):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        r0, c0, r1, c1 = s.block()
        if r1 - r0 + 1 >= s.doc.n_rows:
            return self.error("At least one row must stay visible.")
        import autofilter
        autofilter.filters_of(s.doc)
        hidden = set(getattr(s.doc, "hidden_rows", set())) | set(s.doc.rids_range(r0, r1).to_list())
        self._set_hidden_rows(s, hidden)

    def unhide_rows(self):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        import autofilter
        autofilter.filters_of(s.doc)
        hidden = set(getattr(s.doc, "hidden_rows", set()))
        if not hidden:
            return
        r0, c0, r1, c1 = s.block()
        lo, hi = s.doc.rid_at(r0), s.doc.rid_at(r1)
        if lo > hi:
            lo, hi = hi, lo
        if r0 == r1:                         # one row selected: show the hidden rows right next to it
            a = lo - 1
            while a in hidden:
                hidden.discard(a)
                a -= 1
            b = lo + 1
            while b in hidden:
                hidden.discard(b)
                b += 1
        else:
            hidden = {h for h in hidden if not lo < h < hi}
        self._set_hidden_rows(s, hidden)

    def unhide_all_rows(self):
        s = self.sheet()
        if not s:
            return
        import autofilter
        autofilter.filters_of(s.doc)                 # (a sheet from a project file: finds its hidden rows)
        if s.doc.hidden_rows:
            self._set_hidden_rows(s, set())

    def flash_fill(self):
        """Ctrl+E: fill the column below the typed examples with the same pattern."""
        if self.read_only_blocked():
            return
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        import flashfill
        r, c = s.grid.active
        doc = s.doc
        try:
            n = flashfill.run(doc, c, r) if not doc.large else None
        except ValueError as e:
            return self.error(str(e))
        except Exception as e:  # noqa: BLE001
            s.full_refresh()
            return self.error(str(e).split("\n\nThis error occurred")[0])
        if doc.large:
            self._fill_task("Flash Fill…", s, lambda: flashfill.run(doc, c, r), force_task=True)
            return
        self.after_change(s)
        self.statusBar().showMessage(tr(f"Flash Fill: {n:,} cells filled."), 4000)

    def fill_down(self):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        r0, c0, r1, c1 = s.block()
        if r1 > r0:
            self.do_fill((r0, c0, r0, c1), (r0, c0, r1, c1))
        elif r0 > 0:
            self.do_fill((r0 - 1, c0, r0 - 1, c1), (r0 - 1, c0, r0, c1))

    def fill_right(self):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        r0, c0, r1, c1 = s.block()
        if c1 > c0:
            self.do_fill((r0, c0, r1, c0), (r0, c0, r1, c1))
        elif c0 > 0:
            self.do_fill((r0, c0 - 1, r1, c0 - 1), (r0, c0 - 1, r1, c0))

    def select_all(self):
        s = self.sheet()
        if s:
            s.grid.set_selection(s.grid.active, None, mode="all", ensure=False)
            s.grid.setFocus()

    def _block_cells(self, s, blk, with_formulas=True):
        r0, c0, r1, c1 = blk
        rows, rids, _ = s.doc.get_block(r0, r1 - r0 + 1, exact_text)
        doc = s.doc
        regions_cols = {r["col"] for r in getattr(doc, "regions", [])}
        out = []
        fcols = {c for c in range(c0, c1 + 1) if doc.columns[c] in doc.formulas or doc.columns[c] in regions_cols}
        for row, rid in zip(rows, rids):
            line = []
            for c in range(c0, c1 + 1):
                f = doc.formula_at(rid, doc.columns[c]) if with_formulas and c in fcols else None
                line.append((row[c], f, rid, c))
            out.append(line)
        return out

    @staticmethod
    def _tsv_cell(v: str) -> str:
        """A cell for the clipboard the way Excel writes it: cells with tabs, line breaks or quotes are quoted."""
        if v and ("\t" in v or "\n" in v or "\r" in v or '"' in v):
            return '"' + v.replace('"', '""') + '"'
        return v

    def copy(self, cut=False):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        if s.grid.extra:
            return self.statusBar().showMessage(tr("This command can't be used on several separate selections."), 5000)
        blk = s.block()
        h, w = blk[2] - blk[0] + 1, blk[3] - blk[1] + 1
        if h * w > 40_000_000:
            return self.error(f"The selection has {h * w:,} cells – too many for the clipboard (maximum 40,000,000).\n"
                              "Use File ▸ Save as or Export filtered rows to copy large amounts of data.")
        q = self._tsv_cell

        def finish(text, cells):
            QApplication.clipboard().setText(text)
            self._clip = {"text": text, "cells": cells, "sheet": s, "block": blk, "cut": cut}
            s.grid.copy_block = blk
            s.grid.viewport().update()
            self.statusBar().showMessage(tr("Cut" if cut else "Copied") + f" {h:,} × {w} " + tr("cells") +
                                         tr(" – select a cell and press Ctrl+V"), 5000)
        if h * w <= 300_000:
            cells = self._block_cells(s, blk, with_formulas=True)
            finish("\n".join("\t".join(q(v) for v, *_ in line) for line in cells), cells)
            return
        r0, c0, r1, c1 = blk
        doc = s.doc

        def build():
            parts = []
            for a in range(r0, r1 + 1, 50_000):
                rows, _rids, _ = doc.get_block(a, min(50_000, r1 - a + 1), exact_text)
                parts.append("\n".join("\t".join(q(v) for v in row[c0:c1 + 1]) for row in rows))
            return "\n".join(parts)
        self.run_task(f"Copying {h * w:,} cells…", build, lambda text: finish(text, None))

    def cut(self):
        self.copy(cut=True)

    def paste(self, values_only=False):
        if self.read_only_blocked():
            return
        s = self.sheet()
        cur = s.current_abs() if s else None
        if not cur:
            return
        text = QApplication.clipboard().text()
        if not text:
            return
        clip = self._clip if self._clip and self._clip["text"] == text else None
        top, left = cur
        r0, c0, r1, c1 = s.block()
        rows = None
        away = clip["sheet"] if clip and clip["cut"] and clip["sheet"] is not s and \
            self.tabs.indexOf(clip["sheet"]) >= 0 else None        # cut on another sheet: its cells are emptied afterwards
        if away and (self.busy_with(away.doc) or getattr(away, "loading", False)):
            return self.statusBar().showMessage(tr("The sheet with the cut cells is still calculating – paste again in a moment."),
                                                5000)
        if clip and clip["cells"] is not None:
            had_formulas = away and any(f for line in clip["cells"] for _v, f, *_r in line)
            cells = [[(v, None if values_only or away else f, rid, c) for v, f, rid, c in line] for line in clip["cells"]]
        else:
            rows = _parse_clipboard(text)
            has_formula = (not values_only and "=" in text
                           and any(v.startswith("=") and len(v) > 1 for ln in rows for v in ln))
            if has_formula:
                cells = [[(v, v if v.startswith("=") and len(v) > 1 else None, None, None) for v in ln] for ln in rows]
            else:
                cells = None
        h = len(cells) if cells is not None else len(rows)
        w = max(len(r) for r in (cells if cells is not None else rows))
        # Excel: a single copied cell pasted on a selection fills the whole selection
        if h == 1 and w == 1 and (r1 > r0 or c1 > c0) and s.grid.mode == "cells":
            if cells is None:
                cells = [[(rows[0][0], None, None, None)]]
            v, f, rid, c = cells[0][0]
            cells = [[(v, f, rid, c) for _ in range(c1 - c0 + 1)] for _ in range(r1 - r0 + 1)]
            top, left = r0, c0
            h, w = len(cells), c1 - c0 + 1
        doc = s.doc
        grow = fill.can_grow(doc)
        end_r = (top + h - 1) if grow else min(top + h, doc.n_rows) - 1
        end_c = (left + w - 1) if grow else min(left + w, doc.n_cols) - 1
        if not grow and (top + h > doc.n_rows or left + w > doc.n_cols):
            self.statusBar().showMessage(tr("Clear the filter or sorting to paste past the end of the sheet; "
                                            "the part outside was not pasted."), 8000)
        import validation
        msg = validation.first_error_grid(doc, rows if cells is None else
                                          [[v for v, *_r in line] for line in cells], left)
        if msg:
            return self.error(msg)
        if away:
            def move_here():
                fill.ensure_size(doc, top + h, left + w)
                if cells is None:
                    return fill.paste_plain(doc, rows, top, left)
                return fill.paste_cells(doc, cells, top, left)

            def moved():
                src = clip["block"]
                if self.tabs.indexOf(away) >= 0 and src[2] < away.doc.n_rows and src[3] < away.doc.n_cols:
                    fill.clear_block(away.doc, src)
                    self.after_change(away)
                    away.grid.copy_block = None
                self._clip = None
                QApplication.clipboard().clear()
                if clip["cells"] is not None and had_formulas:
                    self.statusBar().showMessage(tr("Moved. Formulas were replaced by their results, because they belong to "
                                                    "the other sheet."), 8000)
            self._fill_task("Pasting…", s, lambda: doc.one_step(move_here), (top, left, end_r, end_c),
                            force_task=h * w > 200_000, then=moved)
            return
        if clip and clip["cut"] and clip["sheet"] is s:
            src = clip["block"]
            if src != (top, left, top + h - 1, left + w - 1):
                def move():
                    # empty the old place first: the two blocks can overlap
                    fill.clear_block(doc, src)
                    fill.ensure_size(doc, top + h, left + w)
                    if cells is None:
                        return fill.paste_plain(doc, rows, top, left)
                    # moved formulas keep their references, like in Excel (copied ones are adjusted)
                    return fill.paste_cells(doc, [[(v, f, None, None) for v, f, *_r in ln] for ln in cells], top, left)
                self._fill_task("Pasting…", s, lambda: doc.one_step(move), (top, left, end_r, end_c),
                                force_task=h * w > 200_000)
        elif cells is None:                    # plain values (the common case: copied from Excel)
            if h * w <= 5000:
                try:
                    fill.ensure_size(doc, top + h, left + w)
                except Exception as e:  # noqa: BLE001
                    return self.error(str(e).split("\n\nThis error occurred")[0])
                cols = doc.columns
                items = [(top + i, cols[left + j], v) for i, line in enumerate(rows) for j, v in enumerate(line)
                         if top + i < doc.n_rows and left + j < len(cols)]
                self.edit_cells(s, items)
                s.grid.select_block((top, left, min(top + h, doc.n_rows) - 1, min(left + w, len(cols)) - 1))
            else:
                self._fill_task("Pasting…", s, lambda: fill.paste_plain(doc, rows, top, left),
                                (top, left, end_r, end_c), force_task=h * w > 200_000)
        else:
            has_formula = any(f for line in cells for _, f, _, _ in line)
            small = not has_formula and len(cells) * w <= 5000
            def job():
                fill.ensure_size(doc, top + h, left + w)
                return fill.paste_cells(doc, cells, top, left)
            if small:
                try:
                    fill.ensure_size(doc, top + h, left + w)
                except Exception as e:  # noqa: BLE001
                    return self.error(str(e).split("\n\nThis error occurred")[0])
                cols = doc.columns
                items = [(top + i, cols[left + j], v) for i, line in enumerate(cells) for j, (v, *_r) in enumerate(line)
                         if top + i < doc.n_rows and left + j < len(cols)]
                self.edit_cells(s, items)
                s.grid.select_block((top, left, min(top + len(cells), doc.n_rows) - 1,
                                     min(left + w, len(cols)) - 1))
            else:
                self._fill_task("Pasting…", s, job, (top, left, end_r, end_c), force_task=len(cells) * w > 200_000)
        if clip and clip["cut"] and clip["sheet"] is s:
            self._clip = None
            QApplication.clipboard().clear()
        s.grid.copy_block = None if (clip and clip["cut"]) else s.grid.copy_block

    def autosum(self, fn="SUM"):
        s = self.sheet()
        if not s or not s.doc.n_rows:
            return
        name = F_display(fn)
        r0, c0, r1, c1 = s.block()
        g = s.grid
        if g.mode == "cells" and r1 > r0 and r1 + 1 < s.doc.n_rows:
            items = []
            for c in range(c0, c1 + 1):
                L = col_letter(c)
                a, b = s.doc.rid_at(r0) + 1, s.doc.rid_at(r1) + 1
                items.append((r1 + 1, s.doc.columns[c], f"={name}({L}{a}:{L}{b})"))
            self.edit_cells(s, items)
            g.set_selection((r1 + 1, c0), (r1 + 1, c1))
            return
        if g.mode in ("cols",) and c0 == c1:
            g.set_selection((g.active[0], c0))
        g.start_edit(f"={name}(", enter_mode=True)

    def insert_function(self, name=None):
        if not isinstance(name, str):          # a button's clicked(bool) must not be taken as a name
            name = None
        s = self.sheet()
        if not s or not s.doc.n_cols:
            return
        if name is None:
            ctx = None
            from formula_ui import formula_context
            ed = s.grid.editor if s.grid.editor.isVisible() else self.formula_bar
            ctx = formula_context(ed.text(), ed.cursorPosition())
            d = InsertFunctionDialog(self, ctx[0] if ctx else None)
            if not d.exec() or not d.chosen():
                return
            name = d.chosen()
        else:
            name = F_display(name)
        g = s.grid
        if g.editor.isVisible() or self.formula_bar.editing:
            ed = g.editor if g.editor.isVisible() else self.formula_bar
            t, pos = ed.text(), ed.cursorPosition()
            if not t[:1] in "=+-":
                t, pos = "=" + t, pos + 1
            ed.setText(t[:pos] + name + "(" + t[pos:])
            ed.setCursorPosition(pos + len(name) + 1)
            ed.setFocus()
            ed.assist.update_tip()
        else:
            g.start_edit(f"={name}(", enter_mode=True)
            g.editor.assist.update_tip()

    # ---- formats, zoom, theme
    def set_format(self, fmt):
        s = self.sheet()
        if not s:
            return
        for c in s.selected_columns():
            name = s.doc.columns[c]
            if fmt.get("kind") == "general":
                s.grid.formats.pop(name, None)
            else:
                s.grid.formats[name] = dict(fmt)
        s.doc.col_formats = dict(s.grid.formats)
        s.grid.viewport().update()

    def change_decimals(self, d):
        s = self.sheet()
        if not s:
            return
        for c in s.selected_columns():
            name = s.doc.columns[c]
            f = dict(s.grid.formats.get(name) or {"kind": "number", "dec": 2 if is_numeric(s.doc.schema[name]) else 0})
            f["dec"] = max(0, min(10, int(f.get("dec", 2)) + d))
            if f["kind"] == "general":
                f["kind"] = "number"
            s.grid.formats[name] = f
        s.doc.col_formats = dict(s.grid.formats)
        s.grid.viewport().update()

    def follow_moves(self):
        """Formulas on other sheets follow the rows and columns that were inserted, deleted, moved or renamed on a sheet
        (and its name), like in Excel. See sheetlinks.py."""
        import analysis
        import sheetlinks
        busy = self._busy_doc if self._busy else None         # a sheet that calculates in the background: its turn is later
        if self._busy and busy is None:
            return                                            # when the calculation is finished (_check_cross_sheet)
        docs = [self.tabs.widget(i).doc for i in range(self.tabs.count())]

        def is_gone(name):
            try:
                return self.find_sheet_doc(name) is None
            except FormulaError:
                return False
        jobs, self._follow_later = self._follow_later, []     # (sheet, its source, names it had, changes), oldest first
        for src in docs:
            if src is busy:
                continue
            todo = sheetlinks.take(src)
            old, src.linked_title = getattr(src, "linked_title", src.title), src.title
            names = set()
            if old != src.title:
                was = {n.lower() for n in src._own_names(old)} | {analysis.table_name(old, set())}
                names = {n for d in docs if d is not busy for n in sheetlinks.sheet_names(d)}
                names = {n for n in names if n.strip().lower() in was and is_gone(n)} if busy is None else \
                    {n for n in was if is_gone(n)}
            if todo or names:
                jobs += [(d, src, names, todo) for d in docs]
        touched, alone = [], []
        for job in jobs:
            d, src, names, todo = job
            if d is busy:
                self._follow_later.append(job)
                continue
            if not any(d is x for x in docs):                 # closed meanwhile
                continue
            changed = bool(names) and sheetlinks.rename_sheet(d, names, src.title)
            if todo and d is not src:
                more, cols = sheetlinks.follow(d, src, todo)
                changed = changed or more
                alone += [f"{d.title}: {c}" for c in cols]
            if changed and not any(d is x for x in touched):
                touched.append(d)
        for i in range(self.tabs.count()):
            sh = self.tabs.widget(i)
            if any(sh.doc is d for d in touched):
                sh.doc.dirty = True
                self.update_tab_title(sh)
        if alone:
            self.statusBar().showMessage(tr("Rows were deleted in many places; these formulas keep reading row by row: ")
                                         + ", ".join(dict.fromkeys(alone)), 15000)

    @staticmethod
    def _xsheet_token(d):
        return (getattr(d, "version", 0), len(getattr(d, "undo_stack", ())), len(getattr(d, "redo_stack", ())),
                len(getattr(d, "overlay", {}) or {}))

    def _check_cross_sheet(self):
        """When a sheet changes, formulas on OTHER sheets that read from it are recalculated (like Excel), and then those
        that read from these. Large files show "press F9" instead: it can take a while."""
        if getattr(self, "_busy", False) or not self.tabs.count():
            return
        import sheetlinks
        self.follow_moves()
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        changed = []
        for sh in sheets:
            d = sh.doc
            tok = self._xsheet_token(d)
            old = self._xsheet_tokens.get(id(d))
            self._xsheet_tokens[id(d)] = tok
            if old is not None and old != tok:
                changed.append(d)
        self._xsheet_changed.update(changed)
        undone, self._xsheet_undone = self._xsheet_undone, []
        if not changed and not undone:
            return
        reads = {}                                        # sheet -> the other sheets its formulas read
        for sh in sheets:
            if sh.doc.formulas or sh.doc.regions:
                reads[sh] = [d for d in map(self.find_sheet_doc, sheetlinks.sheet_names(sh.doc)) if d is not sh.doc]
        need = [sh for sh in reads if any(sh.doc is d for d in undone) and any(d in self._xsheet_changed for d in reads[sh])]
        news = changed + [sh.doc for sh in need]
        while news:
            more = [sh for sh in reads if sh not in need and any(d is c for d in reads[sh] for c in news)]
            need += more
            news = [sh.doc for sh in more]
        for sh in need:
            if sh.doc.large:
                sh.doc.stale_formulas = True
        self.update_status()
        order, seen = [], set()

        def put(sh):                                      # first the sheets it reads, then the sheet itself
            if sh in seen:
                return
            seen.add(sh)
            for other in need:
                if any(other.doc is d for d in reads[sh]):
                    put(other)
            if not sh.doc.large:
                order.append(sh)
        for sh in need:
            put(sh)
        if not order:
            return

        def work():
            import lookupindex
            for sh in order:
                sh.doc.recalc()
                sh.doc.data_stamp = lookupindex.new_stamp()

        def done(_r):
            for sh in order:
                sh.full_refresh()
                self.update_tab_title(sh)
            self.after_change()
        self.run_task(tr("Updating formulas…"), work, done)

    def find_sheet_doc(self, name):
        """'Sheet name'!A:A in a formula: the open sheet with that tab name (with or without extension; for
        Excel sheets also just the sheet name, e.g. Prices! for the tab 'book.xlsx – Prices')."""
        import analysis
        want = name.strip().lower()
        tabs = [self.tabs.widget(i).doc for i in range(self.tabs.count())]
        for d in tabs:
            t = d.title.lower()
            if want in (t, os.path.splitext(t)[0], analysis.table_name(d.title, set())):
                if self.busy_with(d) and QThread.currentThread() is self.thread():
                    raise FormulaError(f"The sheet '{d.title}' is still calculating – try again in a moment.")
                return d
        for d in tabs:
            if (getattr(d, "table", None) or {}).get("name", "").lower() == want:
                return d
        hits = []
        for d in tabs:
            tail = re.split(r"\s[–-]\s", d.title.lower())[-1].strip()
            if want in (tail, os.path.splitext(tail)[0]):
                hits.append(d)
        return hits[0] if len(hits) == 1 else None

    # ---- extras
    def apply_custom_shortcuts(self):
        try:
            custom = json.loads(self.settings.value("shortcuts", "{}") or "{}")
        except ValueError:
            custom = {}
        for k, act in self.actions.items():
            act.setShortcut(QKeySequence(custom.get(k, self._default_shortcuts.get(k, ""))))

    def show_shortcuts(self):
        from extras import ShortcutsDialog
        ShortcutsDialog(self).exec()

    def show_tour(self):
        from extras import TourDialog
        TourDialog(self).exec()
        self.settings.setValue("tour_done", "true")

    def export_pdf(self):
        from extras import PdfDialog, export_pdf, print_sheet
        s = self.sheet()
        if not s:
            return
        d = PdfDialog(self, s.doc)
        if not d.exec():
            return
        rows, land = d.rows.value(), d.landscape.currentIndex() == 0
        if d.choice == "print":
            print_sheet(self, s.doc, s.grid, rows, land)
            return
        start = os.path.splitext(s.doc.path or s.doc.title)[0] + ".pdf"
        path, _ = QFileDialog.getSaveFileName(self, tr("Export to PDF"), start, "PDF (*.pdf)")
        if path:
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            n = export_pdf(path, s.doc, s.grid, rows, land)
            self.statusBar().showMessage(tr(f"PDF saved: {n} page(s)"), 6000)
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def schedule_recipe(self):
        from extras import ScheduleDialog
        ScheduleDialog(self, self.sheet()).exec()

    # ---- data tools
    def _sel_cols(self):
        s = self.sheet()
        return s, ([s.doc.columns[c] for c in s.selected_columns()] if s else [])

    def clean(self, op):
        s, cols = self._sel_cols()
        if cols:
            self._doc_task("Cleaning…", lambda: s.doc.clean_text(cols, op),
                           lambda n: self.statusBar().showMessage(tr(f"Cleaned {n} column(s)."), 4000))

    def fill_blanks_down(self):
        s, cols = self._sel_cols()
        if cols:
            self._doc_task("Filling empty cells…", lambda: s.doc.fill_down(cols))

    def fill_blanks_with(self):
        s, cols = self._sel_cols()
        if not cols:
            return
        val, ok = QInputDialog.getText(self, tr("Fill empty cells"), tr("Value for the empty cells of") + " " + ", ".join(cols) + ":")
        if ok:
            self._doc_task("Filling empty cells…", lambda: s.doc.fill_blanks(cols, val))

    def first_row_as_headers(self):
        s = self.sheet()
        if s:
            self._doc_task("Setting the column names…", s.doc.first_row_as_headers)

    def remove_empty_rows(self):
        s = self.sheet()
        if s:
            self._doc_task("Removing empty rows…", s.doc.remove_empty_rows,
                           lambda n: QMessageBox.information(self, APP_NAME, tr(f"{n:,} empty rows removed.")))

    def split_column(self):
        from tools_ui import SplitDialog
        s, cols = self._sel_cols()
        if not cols:
            return
        d = SplitDialog(self, cols[0])
        if d.exec():
            sep, n = d.values()
            self._doc_task("Splitting…", lambda: s.doc.split_column(cols[0], sep, n))

    def merge_columns(self):
        from tools_ui import MergeDialog
        s, cols = self._sel_cols()
        if len(cols) < 2:
            return self.error("Select two or more columns to merge (click a header, then Shift+click another).")
        d = MergeDialog(self, cols)
        if d.exec():
            sep, name = d.sep.text(), d.name.text().strip()
            self._doc_task("Merging…", lambda: s.doc.merge_columns(cols, sep, name))

    def fix_spellings(self):
        import analysis
        from tools_ui import SimilarDialog
        s, cols = self._sel_cols()
        if not cols:
            return
        col = cols[0]

        def found(groups):
            if not groups:
                return QMessageBox.information(self, APP_NAME, tr("No similar spellings found in this column."))
            d = SimilarDialog(self, col, groups)
            if d.exec() and d.mapping():
                m = d.mapping()
                self._doc_task("Fixing spellings…", lambda: s.doc.map_values(col, m),
                               lambda *_: self.statusBar().showMessage(tr(f"{len(m):,} spellings fixed."), 5000))
        self.run_task("Looking for similar spellings…", lambda: analysis.similar_groups(s.doc, col), found)

    def show_duplicates(self):
        s, cols = self._sel_cols()
        if not cols:
            return
        from autofilter import filters_of
        cf = dict(filters_of(s.doc))
        cf["__other__"] = {"kind": "custom", "cond": "ISDUPLICATE(" + ", ".join(column_ref(c) for c in cols) + ")",
                           "label": "Duplicates"}
        self.apply_col_filters(s, cf)

    def _new_sheet_from(self, df, title):
        doc = Document(df, title=self._unique_title(title))
        doc.dirty = True
        return self.add_doc(doc)

    def compare_sheets(self):
        import analysis
        from tools_ui import CompareDialog
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        if len(sheets) < 2:
            return self.error("Open the two files to compare first (each one opens in its own tab).")
        d = CompareDialog(self, sheets, self.sheet())
        if not d.exec():
            return
        a, b, keys, same = d.values()
        if not keys:
            return self.error("Choose at least one key column.")

        def done(df):
            summ = analysis.compare_summary(df)
            self._new_sheet_from(df, tr("Comparison"))
            self.statusBar().showMessage(tr("Comparison: ") + ", ".join(f"{tr(k)} {v:,}" for k, v in summ.items()), 15000)
        self.run_task("Comparing…", lambda: analysis.compare(a, b, keys, show_same=same), done, cancellable=True)

    def quality_report(self):
        import analysis
        s = self.sheet()
        if not s:
            return
        doc = s.doc

        def work():
            return analysis.quality(doc), analysis.duplicate_rows(doc)

        def done(res):
            df, dups = res
            self._new_sheet_from(df, tr("Data quality"))
            self.statusBar().showMessage(tr(f"Data quality: {df.height:,} columns checked, {dups:,} duplicate rows"),
                                         15000)
        self.run_task("Checking the data quality…", work, done, cancellable=True)

    def random_sample(self):
        import analysis
        s = self.sheet()
        if not s:
            return
        n, ok = QInputDialog.getInt(self, tr("Random sample"), tr("How many rows?"), min(100_000, max(1, s.doc.n_rows)),
                                    1, 50_000_000)
        if not ok:
            return
        self.run_task("Taking a random sample…", lambda: analysis.sample(s.doc, n),
                      lambda df: self._new_sheet_from(df, tr("Sample")), cancellable=True)

    def split_file(self):
        import bigtools
        from bigtools_ui import SplitDialog
        s = self.sheet()
        if not s:
            return
        d = SplitDialog(self, s.doc)
        if not d.exec():
            return
        v = d.values()
        if not v["folder"]:
            return self.error("Pick the folder where the files should go.")
        doc = s.doc

        def work():
            if v["by_column"]:
                return bigtools.split_by_column(doc, v["folder"], v["column"], v["fmt"], v["view_only"])
            return bigtools.split_rows(doc, v["folder"], v["rows"], v["fmt"], v["view_only"])

        def done(paths):
            self.statusBar().showMessage(tr(f"{len(paths):,} files written to {v['folder']}"), 15000)
            QDesktopServices.openUrl(QUrl.fromLocalFile(v["folder"]))
        self.run_task("Splitting the file…", work, done, cancellable=True)

    def group_by_date(self):
        import bigtools
        from bigtools_ui import PeriodDialog
        s = self.sheet()
        if not s:
            return
        d = PeriodDialog(self, s.doc)
        if not d.exec():
            return
        col, period, aggs, fill_gaps, view_only = d.values()
        doc = s.doc

        def done(res):
            df, bad = res
            self._new_sheet_from(df, tr(f"By {period.lower()}"))
            if bad:
                self.statusBar().showMessage(tr(f"{bad:,} rows have no readable date and were left out."), 15000)
        self.run_task("Grouping by date…", lambda: bigtools.period_summary(doc, col, period, aggs, fill_gaps, view_only),
                      done, cancellable=True)

    def match_names(self):
        import bigtools
        from bigtools_ui import MatchDialog
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        if not sheets:
            return
        d = MatchDialog(self, sheets, self.sheet())
        if not d.exec():
            return
        da, ac, db, bc, ret, typo, same = d.values()
        if same:
            return self.run_task("Looking for names written in several ways…", lambda: bigtools.similar_names(da, ac),
                                 lambda df: self._new_sheet_from(df, tr("Same name, different spelling")),
                                 cancellable=True)
        self.run_task("Matching names…",
                      lambda: bigtools.fuzzy_lookup(da, ac, db, bc, ret, 0.88 if typo else 0.0),
                      lambda df: self._new_sheet_from(df, tr("Name matches")), cancellable=True)

    def sql_query(self):
        import analysis
        from tools_ui import SqlDialog
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        if not sheets:
            return
        d = SqlDialog(self, sheets)
        if d.exec():
            q = d.query()
            self.run_task("Running the query…", lambda: analysis.run_sql(q, d.tables),
                          lambda df: self._new_sheet_from(df, tr("Query result")), cancellable=True)

    def pivot_designer(self):
        import analysis
        from tools_ui import PivotDialog
        s = self.sheet()
        if not s:
            return
        d = PivotDialog(self, s.doc)
        if not d.exec():
            return
        rows, cols, vals, tot = d.spec()
        want_chart = d.chart.isChecked()

        def done(df):
            sh = self._new_sheet_from(df, tr("PivotTable") + f" – {s.doc.title}")
            if want_chart and df.width > 1:
                from charts import ChartDialog
                ChartDialog(self, sh.doc, sh.doc.columns[0]).exec()
        self.run_task("Building the PivotTable…", lambda: analysis.pivot(s.doc, rows, cols, vals, tot), done)

    def toggle_profile(self, on):
        self.profile_dock.setVisible(bool(on))
        if on:
            self.profile_panel._key = None
            self.profile_panel.schedule()

    # ---- conditional formatting, freeze, hide
    def _set_rules(self, s, rules):
        s.doc.cond_formats = rules
        s.doc.dirty = True
        self.update_tab_title(s)
        s.grid._cf, s.grid._styles = None, None
        s.grid._cf_start()
        s.grid.viewport().update()

    def cf_add(self, rule_type):
        from cf_ui import RuleDialog
        s = self.sheet()
        cols = [s.doc.columns[c] for c in s.selected_columns()] if s else []
        if not cols:
            return
        d = RuleDialog(self, s.doc, cols[0] if len(cols) == 1 else ", ".join(cols), rule_type)
        if not d.exec():
            return
        base = d.rule()
        rules = list(getattr(s.doc, "cond_formats", None) or [])
        for c in cols:
            rules.append(dict(base, col=c))
        self._set_rules(s, rules)

    def cf_quick(self, rule):
        s = self.sheet()
        if not s:
            return
        rules = list(getattr(s.doc, "cond_formats", None) or [])
        for c in s.selected_columns():
            rules.append(dict(rule, col=s.doc.columns[c]))
        self._set_rules(s, rules)

    def cf_clear_selected(self):
        s = self.sheet()
        if s:
            cols = {s.doc.columns[c] for c in s.selected_columns()}
            self._set_rules(s, [r for r in (getattr(s.doc, "cond_formats", None) or []) if r["col"] not in cols])

    def cf_clear_all(self):
        s = self.sheet()
        if s:
            self._set_rules(s, [])

    def cf_manage(self):
        from cf_ui import ManagerDialog
        s = self.sheet()
        if not s:
            return
        cols = s.selected_columns()
        d = ManagerDialog(self, s.doc, s.doc.columns[cols[0]] if cols else None)
        if d.exec():
            self._set_rules(s, d.rules)

    # ---- cell formatting (bold, colours, alignment)
    def _color_menu(self, key):
        import cellstyle
        m = QMenu(self)
        wid = QWidget()
        grid = QGridLayout(wid)
        grid.setContentsMargins(6, 6, 6, 6)
        grid.setSpacing(3)
        for i, col in enumerate(cellstyle.PALETTE):
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setStyleSheet(f"background:{col}; border:1px solid #888;")
            b.setToolTip(col)
            b.clicked.connect(lambda _=False, c=col, menu=m: (menu.close(), self.apply_format({key: c})))
            grid.addWidget(b, i // 12, i % 12)
        wa = QWidgetAction(m)
        wa.setDefaultWidget(wid)
        m.addAction(wa)
        m.addAction(tr("No colour"), lambda: self.apply_format({key: None}))
        m.addAction(tr("More colours…"), lambda: self.pick_color(key, dialog=True))
        return m

    def _format_target(self):
        s = self.sheet()
        if not s:
            return None
        g = s.grid
        return s, g.block(), g.mode

    def apply_format(self, changes):
        import cellstyle
        t = self._format_target()
        if not t:
            return
        s, blk, mode = t
        try:
            with cellstyle.undoable(s.doc):
                for b, m in getattr(s.grid, "extra", []):
                    cellstyle.apply(s.doc, b, m, changes)
                cellstyle.apply(s.doc, blk, mode, changes)
        except ValueError as e:
            return self.error(str(e))
        s.grid._page = None
        s.grid.viewport().update()
        self.after_change(s)

    def toggle_font(self, key):
        import cellstyle
        t = self._format_target()
        if not t:
            return
        s, blk, mode = t
        g = s.grid
        r, c = g.active
        cur = cellstyle.effective(s.doc, s.doc.rid_at(r), s.doc.columns[c]).get(key) if s.doc.n_rows else None
        self.apply_format({key: None if cur else True})

    def set_align(self, how):
        self.apply_format({"align": how})

    def pick_color(self, key, dialog=False):
        from PySide6.QtWidgets import QColorDialog
        last = self.__dict__.setdefault("_last_colors", {"fg": "#c00000", "bg": "#ffff00"})
        if dialog:
            col = QColorDialog.getColor(QColor(last[key]), self, tr("Colour"))
            if not col.isValid():
                return
            last[key] = col.name()
        self.apply_format({key: last[key]})

    def clear_formatting(self):
        import cellstyle
        t = self._format_target()
        if not t:
            return
        s, blk, mode = t
        with cellstyle.undoable(s.doc):
            for b, m in getattr(s.grid, "extra", []):
                cellstyle.clear(s.doc, b, m)
            cellstyle.clear(s.doc, blk, mode)
        s.grid._page = None
        s.grid.viewport().update()
        self.after_change(s)

    def freeze_panes(self, how):
        """Excel's Freeze Panes: rows above and columns left of the selected cell stay while you scroll."""
        s = self.sheet()
        if not s:
            return
        g = s.grid
        r, c = g.active if how == "both" else (0, 0)
        g.verticalScrollBar().setValue(0)
        g.horizontalScrollBar().setValue(0)
        if how == "none":
            g.frozen_rows = g.frozen_cols = 0
        elif how == "top":
            g.frozen_rows, g.frozen_cols = 1, 0
        elif how == "first":
            g.frozen_cols, g.frozen_rows = 1, 0
        else:
            g.frozen_rows = r
            g.frozen_cols = max(0, min(c, s.doc.n_cols - 1))
        g.frozen_rows = max(0, min(g.frozen_rows, max(0, s.doc.n_rows - 1)))
        g.invalidate()
        msg = []
        if g.frozen_rows:
            msg.append(tr(f"rows 1 to {g.frozen_rows}"))
        if g.frozen_cols:
            msg.append(tr(f"columns A to {col_letter(g.frozen_cols - 1)}"))
        self.statusBar().showMessage(tr("Frozen: ") + " and ".join(msg) if msg else tr("Panes unfrozen."), 5000)

    def freeze(self, n):
        s = self.sheet()
        if not s:
            return
        if n is None:
            n = s.block()[3] + 1
        s.grid.frozen_cols = max(0, min(n, s.doc.n_cols - 1))
        s.grid.horizontalScrollBar().setValue(0)
        s.grid.invalidate()
        if n:
            self.statusBar().showMessage(tr(f"Columns A to {col_letter(s.grid.frozen_cols - 1)} stay visible while you scroll."), 5000)

    def hide_columns(self):
        s = self.sheet()
        if not s:
            return
        cols = [s.doc.columns[c] for c in s.selected_columns()]
        if len(cols) >= s.doc.n_cols - len(s.grid.hidden):
            return self.error("At least one column must stay visible.")
        s.grid.hidden |= set(cols)
        s.grid.invalidate()
        nxt = next((i for i in range(s.doc.n_cols) if s.doc.columns[i] not in s.grid.hidden), 0)
        s.grid.set_selection((s.grid.active[0], max(nxt, s.block()[3] + 1 if s.block()[3] + 1 < s.doc.n_cols else nxt)))

    def unhide_columns(self):
        s = self.sheet()
        if not s or not s.grid.hidden:
            return
        _, c0, _, c1 = s.block()
        near = {s.doc.columns[c] for c in range(max(0, c0 - 1), min(s.doc.n_cols, c1 + 2))}
        target = (s.grid.hidden & near) or set(s.grid.hidden) if s.grid.mode != "all" else set(s.grid.hidden)
        s.grid.hidden -= target
        s.grid.invalidate()

    def autofit(self):
        s = self.sheet()
        if s:
            s.grid.auto_size(s.selected_columns(), force=True)
            s.grid.viewport().update()

    def set_zoom(self, z):
        self.zoom = max(0.5, min(2.0, z))
        self.zoom_ctl.set_zoom(self.zoom)
        self.settings.setValue("zoom", self.zoom)
        for i in range(self.tabs.count()):
            self.tabs.widget(i).grid.set_zoom(self.zoom)

    def zoom_step(self, d):
        steps = ZoomControl.STEPS
        z = self.zoom
        nxt = next((s for s in steps if s > z + 0.001), steps[-1]) if d > 0 else \
            next((s for s in reversed(steps) if s < z - 0.001), steps[0])
        self.set_zoom(nxt)

    def toggle_dark(self, on):
        self.settings.setValue("theme", "dark" if on else "light")
        apply_theme(QApplication.instance(), "dark" if on else "light")

    def undo(self):
        s = self.sheet()
        if s and s.doc.undo():
            self._xsheet_undone.append(s.doc)         # its values from other sheets may be older than those sheets
            self.after_change(s)

    def redo(self):
        s = self.sheet()
        if s and s.doc.redo():
            self._xsheet_undone.append(s.doc)
            self.after_change(s)

    # ---- file
    def new_sheet(self):
        """Sheet1, Sheet2, Sheet3 … like Excel (the first free number)."""
        have = {self.tabs.widget(i).doc.title for i in range(self.tabs.count())}
        n = 1
        while f"Sheet{n}" in have:
            n += 1
        doc = Document.blank()
        doc.title = f"Sheet{n}"
        self.add_doc(doc)

    def open_file(self, path=None, opts=None, large=None, then=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, tr("Open"), "", tr(FILE_FILTER))
        if not path:
            return
        if not os.path.isfile(path):
            self._remove_recent(path)
            return self.error(f"File not found:\n{path}")
        size = os.path.getsize(path) / 1e9
        if path.lower().endswith(".gigarow"):
            return self.open_project(path, then)
        from excel_io import is_excel, read_sheets
        if is_excel(path):
            self._add_recent(path)
            base = os.path.basename(path)
            import xltables
            tables = xltables.find_tables(path)
            if tables:
                choice = self._ask_open_tables(tables)
                if choice is None:
                    return
                if choice:
                    failed = []

                    def read_tables():
                        out = []
                        for t in tables:
                            try:
                                out.append((t, xltables.read_table(path, t)))
                            except Exception:  # noqa: BLE001
                                log.exception("table %s", t.get("name"))
                                failed.append(str(t.get("name")))
                        return out

                    def tables_opened(items):
                        items = [(t, df) for t, df in items if df.width > 0]
                        if not items:
                            return self.error("The tables of this workbook could not be read.")
                        if failed:
                            self.error("These tables could not be read and were left out:\n\n" + "\n".join(failed))
                        for t, df in items:
                            doc = Document(df, title=self._unique_title(str(t["name"])))
                            doc.path = None
                            doc.source = path
                            doc.table = xltables.make(t["name"], t.get("style"), t.get("banded", True))
                            self.add_doc(doc)
                        if then:
                            then()
                    self.run_task(f"Reading {base}…", read_tables, tables_opened, cancellable=True)
                    return

            def opened(sheets):
                if not sheets:
                    return self.error("This workbook has no data.")
                for name, df in sheets.items():
                    doc = Document(df, title=self._unique_title(str(name)) if len(sheets) > 1 else base)
                    doc.path = None       # Save asks where: saving one sheet over the workbook would lose the others
                    doc.source = path
                    self.add_doc(doc)
                if then:
                    then()
            self.run_task(f"Reading {base}…", lambda: read_sheets(path), opened, cancellable=True)
            return
        if large is None:
            large = self._choose_mode(path, size)
            if large is None:
                return
        self._add_recent(path)
        log.info("open %s (%.2f GB, large=%s)", path, size, large)

        t_open = time.time()

        def load():
            if large:
                from largefile import DiskDocument
                return DiskDocument.open(path, opts)
            return Document.open(path, opts)

        preview = None
        if size > 0.02:                       # show the first rows at once while the whole file loads
            try:
                from engine import read_table
                pdf, _ = read_table(path, opts, n_rows=2000)
                preview = self.add_doc(Document(pdf, title=os.path.basename(path) + " " + tr("(loading…)")))
                preview.loading = True
                self.statusBar().showMessage(tr("Showing the first rows while the whole file loads…"))
            except Exception:  # noqa: BLE001
                preview = None

        def done(doc):
            doc.source = path
            if large and getattr(doc, "query", None) is None and not path.lower().endswith((".parquet", ".pq")):
                import dataclasses
                doc.query = {"kind": "csv", "path": path, "opts": dataclasses.asdict(opts) if opts else {}}
            secs = time.time() - t_open
            if size > 0.02:
                how = tr("large-file mode") if large else tr("in memory")
                msg = tr(f"Opened {os.path.basename(path)} ({size:.1f} GB) in {secs:.0f} s – {how}")
                log.info(msg)
                self.lbl_open.setText("⏱ " + msg)
                self.lbl_open.setToolTip(msg)
                self._open_timer.start(120_000)
            if preview is not None and self.tabs.indexOf(preview) >= 0:
                g = preview.grid
                keep = (g.active, g.top, dict(g.colw))
                preview.doc = doc
                preview.loading = False
                g.colw = keep[2]
                g._page = None
                self.after_change(preview)
                self.update_tab_title(preview)
                g.set_selection(keep[0], ensure=False)
            else:
                self.add_doc(doc)
            if doc.load_note:
                QMessageBox.information(self, APP_NAME, doc.load_note)
            if then:
                then()

        def failed_cleanup():
            if preview is not None and self.tabs.indexOf(preview) >= 0:
                self.tabs.removeTab(self.tabs.indexOf(preview))
                self._show_welcome_if_empty()
        self._on_fail = failed_cleanup
        what = "Preparing large-file mode (first time only)" if large else "Loading"
        self.run_task(f"{what}: {os.path.basename(path)} ({size:.2f} GB)…", load, done, cancellable=True)

    def _choose_mode(self, path, size_gb):
        """True = large-file mode, False = in memory, None = cancelled."""
        try:
            import psutil
            avail = psutil.virtual_memory().available / 1e9
        except Exception:  # noqa: BLE001
            avail = 8.0
        factor = 3.0 if path.lower().endswith((".parquet", ".pq")) else 3.5
        need = size_gb * factor
        always = float(self.settings.value("large_threshold_gb", 0) or 0)
        if always and size_gb >= always:
            return True
        if need <= avail * 0.6:
            return False
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(f"This file needs about {need:.1f} GB of memory to load and {avail:.1f} GB is free.")
        box.setInformativeText(
            "Large-file mode keeps the data on disk and only reads what you look at, so it works with files "
            "of any size. Formulas recalculate when you press F9, and some steps take as long as a save.\n\n"
            "Loading into memory is faster to use, but may make this PC very slow.")
        b_large = box.addButton("Large-file mode (recommended)", QMessageBox.AcceptRole)
        b_mem = box.addButton("Load into memory", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(b_large)
        box.exec()
        if box.clickedButton() is b_large:
            return True
        if box.clickedButton() is b_mem:
            return False
        return None

    def _recent(self):
        v = self.settings.value("recent", [])
        return [p for p in (v if isinstance(v, list) else [v]) if p]

    def _add_recent(self, path):
        lst = [p for p in self._recent() if os.path.normcase(p) != os.path.normcase(path)]
        self.settings.setValue("recent", [path] + lst[:9])

    def _remove_recent(self, path):
        self.settings.setValue("recent", [p for p in self._recent() if p != path])

    def _fill_recent(self):
        self.recent_menu.clear()
        items = self._recent()
        if not items:
            self.recent_menu.addAction("(empty)").setEnabled(False)
        for p in items:
            act = self.recent_menu.addAction(p)
            act.triggered.connect(lambda _=False, p=p: self.open_file(p))

    def save_session(self):
        items, seen = [], set()
        for i in range(self.tabs.count()):
            d = self.tabs.widget(i).doc
            src = getattr(d, "project_path", None) or getattr(d, "source", None) or d.path
            if src and src not in seen and os.path.exists(src):
                seen.add(src)
                items.append({"path": src, "large": bool(d.large)})
        self.settings.setValue("session", json.dumps(items))

    def restore_session(self):
        return              # every start is a clean start: files are never reopened automatically
        try:
            items = [it for it in json.loads(self.settings.value("session", "[]") or "[]") if os.path.exists(it["path"])]
        except (ValueError, KeyError, TypeError):
            items = []

        def step(i=0):
            if i < len(items):
                self.open_file(items[i]["path"], large=items[i]["large"], then=lambda: step(i + 1))
        step()

    def open_sample(self):
        self.run_task("Generating 1,000,000 sample rows…", Document.sample, self.add_doc)

    def open_with_options(self):
        self.getdata.text_csv()

    def save(self):
        s = self.sheet()
        if not s:
            return
        if getattr(s.doc, "project_path", None):
            return self.save_project(s.doc.project_path)
        if not s.doc.path or s.doc.path.lower().endswith((".txt", ".xls", ".xlsm", ".ods", ".xlsb")):
            return self.save_as()
        self._save(s, s.doc.path, False)

    def save_as(self, view_only=False):
        s = self.sheet()
        if not s:
            return
        parts = ["CSV (*.csv)", "CSV for Excel – semicolon + UTF-8 BOM (*.csv)", "Excel workbook (*.xlsx)",
                 "TSV (*.tsv)", "Parquet – fast & small (*.parquet)"]
        if not view_only:
            parts.insert(0, "Gigarow project – keeps formulas, formats and all open sheets (*.gigarow)")
        filt = ";;".join(tr(p) for p in parts)
        start = s.doc.path or (s.doc.title if s.doc.title.endswith(".csv") else s.doc.title + ".csv")
        path, chosen = QFileDialog.getSaveFileName(self, tr("Export filtered rows" if view_only else "Save as"), start, filt)
        if not path:
            return
        chosen = untr(chosen)
        if chosen.startswith("Gigarow project") or path.lower().endswith(".gigarow"):
            return self.save_project(path if path.lower().endswith(".gigarow") else path + ".gigarow")
        sep, bom = None, False
        if chosen.startswith("CSV for Excel"):
            sep, bom = ";", True
        elif chosen.startswith("TSV"):
            sep = "\t"
        elif chosen.startswith("CSV ("):
            sep = s.doc.separator if s.doc.separator in (",", ";") else ","
        if chosen.startswith("Parquet") and not path.lower().endswith(".parquet"):
            path += ".parquet"
        if chosen.startswith("Excel"):
            if not path.lower().endswith(".xlsx"):
                path += ".xlsx"
            n = s.doc.n_rows if view_only or not s.doc.filter_text else s.doc.total_rows
            if n > 1_048_575 and QMessageBox.question(
                    self, APP_NAME, f"Excel sheets hold 1,048,576 rows. These {n:,} rows will be split over "
                    f"{n // 1_048_575 + 1} sheets. Continue?") != QMessageBox.Yes:
                return
        self._save(s, path, view_only, sep, bom)

    def export_view(self):
        self.save_as(view_only=True)

    # ---- project files (*.gigarow) and crash recovery
    def set_project_light(self, on):
        self.settings.setValue("project_light", "true" if on else "false")

    def save_project(self, path=None):
        import project
        if not self.tabs.count():
            return
        if not path:
            s = self.sheet()
            start = getattr(s.doc, "project_path", None) or os.path.splitext(s.doc.path or s.doc.title)[0] + ".gigarow"
            path, _ = QFileDialog.getSaveFileName(self, tr("Save project"), start, tr("Gigarow project (*.gigarow)"))
            if not path:
                return
            if not path.lower().endswith(".gigarow"):
                path += ".gigarow"
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        items = [(sh.doc, project.sheet_state(sh)) for sh in sheets]

        def done(n):
            for sh in sheets:
                sh.doc.project_path = path
                sh.doc.dirty = False
                self.update_tab_title(sh)
            self._add_recent(path)
            self.update_status()
            self.statusBar().showMessage(tr(f"Project saved: {n} sheet(s) in {os.path.basename(path)}"), 8000)
        self.run_task(f"Saving {os.path.basename(path)}…", lambda: project.save(path, items, light=self.settings.value("project_light", "false") == "true"), done)

    def open_project(self, path, then=None, remember=True, finally_=None):
        """then: called when it is open; finally_: called afterwards, also when it could not be opened."""
        import project

        def opened(items):
            for doc, state in items:
                sh = self.add_doc(doc)
                self.apply_sheet_state(sh, state)
                if getattr(doc, "load_note", None) and getattr(doc, "query", None):
                    QMessageBox.information(self, APP_NAME, doc.load_note)
            if remember:
                self._add_recent(path)
            if then:
                then()
            if finally_:
                finally_()
        if finally_:
            self._on_fail = finally_
        self.run_task(f"Opening {os.path.basename(path)}…", lambda: project.load(path), opened)

    def apply_sheet_state(self, sh, state):
        g = sh.grid
        if state.get("auto_refresh"):
            sh.doc.auto_refresh = dict(state["auto_refresh"])
            QTimer.singleShot(0, self.auto_refresh.update)
        if state.get("query_title") and getattr(sh.doc, "query", None):
            sh.doc.query_title = state["query_title"]
        if state.get("params"):
            import query
            for k, v in state["params"].items():
                query.PARAMS.setdefault(k, v)
        g.colw.update({k: int(v) for k, v in (state.get("widths") or {}).items()})
        g.formats = dict(state.get("formats") or {})
        sh.doc.col_formats = dict(g.formats)
        g.frozen_cols = int(state.get("frozen_cols") or 0)
        g.frozen_rows = int(state.get("frozen_rows") or 0)
        if state.get("validations"):
            sh.doc.validations = dict(state["validations"])
        if state.get("table"):
            sh.doc.table = dict(state["table"])
        if state.get("styles"):
            import cellstyle
            cellstyle.from_state(sh.doc, state["styles"])
        g.hidden = set(state.get("hidden") or [])
        g.summary = dict(state.get("summary") or {})
        sh.doc.cond_formats = list(state.get("cond") or [])
        sh._sized = True
        g.invalidate()

    def autosave(self):
        """Every few minutes: unsaved in-memory sheets go to the recovery folder (restored after a crash)."""
        import project
        if self._busy or not self.tabs.count():
            return
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        dirty = [sh for sh in sheets if sh.doc.dirty and not getattr(sh.doc, "large", False)]
        target = os.path.join(project.recovery_dir(), f"autosave-{os.getpid()}.gigarow")
        if not dirty:
            return
        key = tuple((id(sh.doc), sh.doc.version) for sh in dirty)
        if key == getattr(self, "_autosaved", None):
            return
        try:
            size = sum(sh.doc.base.estimated_size() for sh in dirty)
            if size > 300e6:
                return
            project.save(target, [(sh.doc, project.sheet_state(sh)) for sh in dirty])
            self._autosaved = key
            self._forget_recovered()
            log.info("autosaved %d sheet(s)", len(dirty))
        except Exception:  # noqa: BLE001
            log.exception("autosave")

    def _recovery_start(self):
        if os.environ.get("GR_NO_RECOVERY"):
            return
        import glob
        import project
        d = project.recovery_dir()
        lock = os.path.join(d, "running.lock")
        # (the files of another window that is still open are not leftovers)
        from largefile import other_instances
        files = sorted(glob.glob(os.path.join(d, "autosave-*.gigarow")), key=os.path.getmtime)
        if files:
            alive = {str(p) for p in other_instances()}
            files = [f for f in files if os.path.basename(f)[len("autosave-"):-len(".gigarow")] not in alive]
        if files:
            if QMessageBox.question(self, APP_NAME, tr("Gigarow was not closed normally last time. Restore the "
                                                       "unsaved sheets?")) == QMessageBox.Yes:
                self._restore_files(files)
            else:
                for f in files:
                    _rm_quiet(f)
        with open(lock, "w") as fh:
            fh.write(str(os.getpid()))

    def _restore_files(self, files):
        """Open the recovery files one after the other. A file is kept until its sheets are saved again or closed;
        one that cannot be opened stays where it is."""
        if not files:
            return
        first, rest = files[0], files[1:]
        have = {id(self.tabs.widget(i)) for i in range(self.tabs.count())}

        def opened():
            for i in range(self.tabs.count()):
                sh = self.tabs.widget(i)
                if id(sh) not in have:
                    sh.doc.dirty, sh.doc.project_path = True, None
            self._recovered = [*getattr(self, "_recovered", ()), first]
        self.open_project(first, then=opened, remember=False, finally_=lambda: self._restore_files(rest))

    def _forget_recovered(self):
        for f in getattr(self, "_recovered", ()):
            _rm_quiet(f)
        self._recovered = []

    def _recovery_clean_exit(self):
        import glob
        import project
        d = project.recovery_dir()
        for f in glob.glob(os.path.join(d, f"autosave-{os.getpid()}.gigarow")) + [os.path.join(d, "running.lock")]:
            _rm_quiet(f)
        self._forget_recovered()

    def _save(self, s, path, view_only, sep=None, bom=False):
        log.info("save %s (view_only=%s)", path, view_only)

        def done(n):
            self.update_tab_title(s)
            self.update_status()
            self.statusBar().showMessage(f"Saved {n:,} rows to {path}", 8000)
            self._show_save_note(s.doc, path)
        if path.lower().endswith(".xlsx"):          # column widths, hidden columns and frozen panes go into the workbook
            g = s.grid
            s.doc.xlsx_view = {"hidden": set(g.hidden), "colw": dict(g.colw), "frozen": (g.frozen_rows, g.frozen_cols)}
        self.run_task(f"Saving {os.path.basename(path)}…", lambda: s.doc.save(path, view_only, sep, bom), done,
                      watch=[path + ".tmp-gigarow", path + ".tmp-gigarow.body"])

    def _show_save_note(self, doc, path):
        note = getattr(doc, "save_note", "")
        if note and path.lower().endswith(".xlsx"):
            QMessageBox.information(self, APP_NAME, note)

    def export_workbook(self):
        """All open sheets into one Excel workbook (one worksheet each)."""
        s = self.sheet()
        if not s or self.tabs.count() < 1:
            return
        start = os.path.splitext(s.doc.path or s.doc.title)[0] + ".xlsx"
        path, _ = QFileDialog.getSaveFileName(self, tr("Export all sheets to one Excel workbook"), start,
                                              tr("Excel workbook (*.xlsx)"))
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        docs = [self.tabs.widget(i).doc for i in range(self.tabs.count())]
        first = s.doc
        g = s.grid
        first.xlsx_view = {"hidden": set(g.hidden), "colw": dict(g.colw), "frozen": (g.frozen_rows, g.frozen_cols)}

        def work():
            extra = []
            for d in docs:
                if d is first:
                    continue
                cols, total, chunk = d._export_source(False)
                extra.append((d.title, cols, total, chunk))
            from excel_io import unique_sheet_name
            first.xlsx_extra, first.xlsx_sheet_name = extra, unique_sheet_name(first.title, set())
            try:
                return first.save(path, False, None, False)
            finally:
                first.xlsx_extra = first.xlsx_sheet_name = None

        def done(_n):
            self.statusBar().showMessage(f"Saved {len(docs)} sheets to {path}", 8000)
            self._show_save_note(first, path)
        self.run_task(f"Saving {os.path.basename(path)}…", work, done)

    def close_tab(self, i):
        w = self.tabs.widget(i)
        if not w:
            return
        if self.busy_with(w.doc):
            return self.statusBar().showMessage(tr("This sheet is still calculating – close it when it is done."), 5000)
        if w.doc.dirty:
            r = QMessageBox.question(self, APP_NAME, f"'{w.doc.title}' has unsaved changes. Close anyway?")
            if r != QMessageBox.Yes:
                return
        if w is self.edit_sheet:
            self.formula_bar.editing = False
            w.grid.editor.hide()
            self.editor_finished()
        self.tabs.removeTab(i)
        QTimer.singleShot(0, self.auto_refresh.update)
        try:
            w.doc.close()
        except Exception:  # noqa: BLE001
            log.exception("close")
        self._drop_cache(w.doc)
        w.deleteLater()
        self.update_status()
        self._show_welcome_if_empty()

    def _drop_cache(self, doc):
        """Large files: delete the converted copy when the file is closed (nothing is kept between sessions)."""
        sc = getattr(doc, "src_cache", None)
        if not sc or not getattr(doc, "large", False):
            return
        for i in range(self.tabs.count()):
            o = getattr(self.tabs.widget(i), "doc", None)
            if o is not doc and getattr(o, "src_cache", None) == sc:
                return                                  # the same file is still open in another tab
        from largefile import _remove
        _remove(sc)
        _remove(sc + ".json")

    def closeEvent(self, e):
        if self._busy and self._busy_doc is not None and QMessageBox.question(
                self, APP_NAME, tr("A calculation is still running. Exit anyway?")) != QMessageBox.Yes:
            e.ignore()
            return
        dirty = [self.tabs.widget(i).doc.title for i in range(self.tabs.count()) if self.tabs.widget(i).doc.dirty]
        if dirty and QMessageBox.question(self, APP_NAME, "Unsaved changes in:\n" + "\n".join(dirty) +
                                          "\n\nExit anyway?") != QMessageBox.Yes:
            e.ignore()
            return
        self.settings.setValue("session", "[]")
        self._recovery_clean_exit()
        self.settings.setValue("maximized", "true" if self.isMaximized() else "false")
        docs = [self.tabs.widget(i).doc for i in range(self.tabs.count())]
        for d in docs:
            try:
                d.close()
            except Exception:  # noqa: BLE001
                log.exception("close")
        from largefile import _remove
        for sc in {getattr(d, "src_cache", None) for d in docs if getattr(d, "large", False)} - {None}:
            _remove(sc)
            _remove(sc + ".json")
        e.accept()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            if url.isLocalFile():
                self.open_file(url.toLocalFile())
                break

    # ---- data operations
    def _doc_task(self, label, fn, then=None):
        if self.read_only_blocked():
            return
        s = self.sheet()
        if not s:
            return

        def done(res):
            self.after_change(s)
            if then:
                then(res)
        self.run_task(label, fn, done, background=s.doc)

    def quick_sort(self, desc):
        col = self.current_col()
        if col:
            s = self.sheet()
            self._doc_task(f"Sorting by {col}…", lambda: s.doc.set_sort([(col, desc)]))

    def sort_dialog(self):
        s = self.sheet()
        if not s:
            return
        d = SortDialog(self, s.doc)
        if d.exec():
            spec = d.spec()
            self._doc_task("Sorting…", lambda: s.doc.set_sort(spec))

    def filter_dialog(self, col=None, value=""):
        """Advanced filter: one formula for the whole sheet (replaces the column filters)."""
        s = self.sheet()
        if not s:
            return
        d = FilterDialog(self, s.doc, col, value)
        if d.exec():
            text = d.formula.text().strip()
            if text in ("", "="):
                text = ""
            s.doc.col_filters = {}
            self._doc_task("Filtering…", lambda: s.doc.set_filter(text))

    def toggle_summary_row(self, on):
        self.summary_row = bool(on)
        self.settings.setValue("summary_row", "true" if on else "false")
        for i in range(self.tabs.count()):
            self.tabs.widget(i).grid.set_summary_row(bool(on))
        if on:
            self.statusBar().showMessage(tr("Click a cell of the Σ row to choose Sum, Average, Min, Max or Count."), 6000)

    # ---- AutoFilter (Excel-style column filter menus)
    def toggle_autofilter(self, on):
        self.autofilter = bool(on)
        self.settings.setValue("autofilter", "true" if on else "false")
        for i in range(self.tabs.count()):
            g = self.tabs.widget(i).grid
            g.auto_size(force=False)
            g.viewport().update()
        self.statusBar().showMessage(tr("Filter buttons on") if on else tr("Filter buttons off"), 3000)

    def open_filter(self, sheet, c):
        from autofilter import FilterPopup
        if not sheet or not (0 <= c < sheet.doc.n_cols):
            return
        g = sheet.grid
        if not self.autofilter:
            self.actions["filter"].setChecked(True)
        g.ensure_visible(g.stop, c)
        x0 = g.rhw + g.cum[c] - g.hx
        pop = FilterPopup(self, sheet, c)
        pop.adjustSize()
        pos = g.viewport().mapToGlobal(QPoint(max(g.rhw, x0), g.hh))
        scr = self.screen().availableGeometry()
        pop.move(max(scr.left(), min(pos.x(), scr.right() - pop.width())),
                 min(pos.y() + 2, scr.bottom() - pop.height()))
        pop.show()
        pop.search.setFocus()

    def apply_col_filters(self, sheet, cf):
        from autofilter import compose
        doc = sheet.doc
        text = compose(cf, doc.columns)

        def run():
            out = doc.set_filter(text)
            doc.col_filters = cf               # after it, so that the undo step keeps the filters from before
            return out
        self._doc_task("Filtering…", run, lambda *_: self._after_filter(sheet))

    def _after_filter(self, sheet):
        d = sheet.doc
        if d.filter_text:
            self.statusBar().showMessage(tr(f"{d.n_rows:,} of {d.total_rows:,} rows shown"), 6000)
        sheet.grid.set_selection((0, sheet.grid.active[1]), ensure=True)

    def sort_by(self, sheet, col, desc):
        self._doc_task(f"Sorting by {col}…", lambda: sheet.doc.set_sort([(col, desc)]))

    def _fill_sources(self):
        from getdata import describe
        self.sources_menu.clear()
        items = self.getdata.recent()
        for spec in items:
            act = self.sources_menu.addAction(describe(spec)[-90:], lambda spec=spec: self.getdata.open_recent(spec))
            act.setToolTip(describe(spec))
        if not items:
            self.sources_menu.addAction(tr("(none yet)")).setEnabled(False)

    def filter_column(self):
        s = self.sheet()
        cols = s.selected_columns() if s else []
        if cols:
            self.open_filter(s, cols[0])

    def filter_by_value(self):
        from autofilter import filters_of, one_condition, kind_of
        s = self.sheet()
        cur = s.current_abs() if s else None
        if not cur:
            return
        col = s.doc.columns[cur[1]]
        val = s.cell_text(*cur)
        cf = dict(filters_of(s.doc))
        if val == "":
            cf[col] = {"kind": "values", "mode": "include", "values": [], "blanks": True}
        else:
            kind = kind_of(s.doc.schema[col])
            try:
                cond = one_condition(col, kind, "equals", val)
            except ValueError:
                cond = one_condition(col, "text", "equals", val)
            cf[col] = {"kind": "custom", "cond": cond, "label": f"= {val}"}
        self.apply_col_filters(s, cf)

    def clear_view(self):
        s = self.sheet()
        if s and (s.doc.filter_text or s.doc.sort_spec):
            s.doc.col_filters = {}
            self._doc_task("Clearing…", s.doc.clear_view)

    def remove_duplicates(self):
        s = self.sheet()
        if not s:
            return
        cols = [s.doc.columns[c] for c in s.selected_columns()]
        full = s.full_columns_selected()
        scope = [s.doc.columns[c] for c in full] if full else None
        msg = ("Remove rows that repeat the values of the selected column(s):\n" + ", ".join(scope)) if scope else \
            "Remove rows that are exact duplicates (all columns equal)?\n\n(Tip: select column headers first to compare only those columns.)"
        if QMessageBox.question(self, "Remove duplicates", msg) != QMessageBox.Yes:
            return
        _ = cols
        self._doc_task("Removing duplicates…", lambda: s.doc.remove_duplicates(scope),
                       lambda n: QMessageBox.information(self, APP_NAME, f"{n:,} duplicate rows removed."))

    def group_dialog(self):
        s = self.sheet()
        if not s:
            return
        d = GroupDialog(self, s.doc)
        if not d.exec():
            return
        keys, aggs, piv = d.values()

        def done(df):
            doc = Document(df, title=f"Summary of {s.doc.title}")
            doc.dirty = True
            self.add_doc(doc)
        self.run_task("Grouping…", lambda: s.doc.group_by(keys, aggs, piv), done)

    def join_dialog(self):
        s = self.sheet()
        if not s:
            return
        d = JoinDialog(self, s.doc)
        if not d.exec() or not d.path.text() or not ct(d.rkey):
            return
        args = (d.path.text(), ct(d.lkey), ct(d.rkey), JOIN_HOWS[ct(d.how)])
        doc = s.doc

        def previewed(r):
            msg = (f"{r['matched']:,} of {r['left_rows']:,} rows here find a partner in the other file "
                   f"({r['unmatched']:,} do not).\nThe result will have {r['result_rows']:,} rows.")
            if r["duplicate_keys_in_other"]:
                msg += (f"\n\nCareful: {r['duplicate_keys_in_other']:,} keys appear more than once in the other file, "
                        "so some rows will be repeated.")
            warn = bigtools.memory_warning(r["right_rows"], 4, "This merge")
            if warn:
                msg += "\n\n" + warn
            if QMessageBox.question(self, APP_NAME, msg + "\n\nDo the merge?") != QMessageBox.Yes:
                return
            self._doc_task("Merging files…", lambda: doc.join(*args),
                           lambda n: self.statusBar().showMessage(f"Merged – {n:,} rows now.", 8000))
        self.run_task("Checking the merge…", lambda: bigtools.join_preview(doc, *args[:3], args[3]), previewed,
                      cancellable=True)

    def column_stats(self):
        col = self.current_col()
        s = self.sheet()
        if not col:
            return

        def done(res):
            stats, top = res
            dlg = QDialog(self)
            dlg.setWindowTitle(f"Statistics – {col}")
            dlg.resize(520, 560)
            lay = QVBoxLayout(dlg)
            t = QTextEdit()
            t.setReadOnly(True)
            html = f"<h3>{escape(str(col))}</h3><p>{tr('Type:')} {s.doc.schema[col]}</p><table cellpadding=3>"
            html += "".join(f"<tr><td><b>{tr(k)}</b></td><td align=right>{escape(fmt_value(v))}</td></tr>" for k, v in stats.items())
            html += f"</table><h4>{tr('Most frequent values')}</h4><table cellpadding=3>"
            html += "".join(f"<tr><td>{escape(fmt_value(r[0])) or tr('(empty)')}</td><td align=right>{r[1]:,}</td></tr>"
                            for r in top.iter_rows())
            t.setHtml(html + "</table>")
            lay.addWidget(t)
            dlg.exec()
        self.run_task("Computing statistics…", lambda: s.doc.column_stats(col), done)

    # ---- columns
    def new_formula(self):
        s = self.sheet()
        if not s:
            return
        d = FormulaDialog(self, s.doc)
        if d.exec():
            name, text, ow = d.name.text(), d.formula.text(), d.overwrite.isChecked()
            self._doc_task(f"Calculating {name}…", lambda: s.doc.add_formula_column(name, text, ow))

    def edit_formula(self):
        s = self.sheet()
        col = self.current_col()
        if not s or not col:
            return
        if col not in s.doc.formulas:
            return self.error(f"'{col}' is not a formula column. Use Formulas ▸ New formula column.")
        d = FormulaDialog(self, s.doc, col, s.doc.formulas[col], True)
        if d.exec():
            name, text = d.name.text(), d.formula.text()
            self._doc_task(f"Calculating {name}…", lambda: s.doc.add_formula_column(name, text, True))

    def materialize(self):
        s = self.sheet()
        col = self.current_col()
        if s and col in s.doc.formulas:
            s.doc.materialize(col)
            self.after_change(s)

    def insert_column(self):
        s = self.sheet()
        if not s:
            return
        name, ok = QInputDialog.getText(self, "Insert column", "Name of the new column:")
        if ok and name:
            cols = s.selected_columns()
            at = cols[0] if cols else None
            self._doc_task("Adding column…", lambda: s.doc.add_column(name, at))

    def rename_column(self, section=None):
        if self.read_only_blocked():
            return
        s = self.sheet()
        if not s:
            return
        col = s.doc.columns[section] if isinstance(section, int) and section >= 0 else self.current_col()
        if not col:
            return
        name, ok = QInputDialog.getText(self, "Rename column", f"New name for '{col}':", text=col)
        if ok and name and name != col:
            self._doc_task("Renaming…", lambda: s.doc.rename_column(col, name))

    def change_type(self):
        s = self.sheet()
        col = self.current_col()
        if not col:
            return
        kind, ok = QInputDialog.getItem(self, "Change type", f"'{col}' is now {s.doc.schema[col]}.\nConvert to:",
                                        TYPE_CHOICES, 0, False)
        kind = untr(kind)
        if ok:
            def then(n):
                if n and n > 0:
                    QMessageBox.information(self, APP_NAME, f"{n:,} values could not be converted and are now empty.\n"
                                                            f"Use Undo (Ctrl+Z) if that is not what you wanted.")
            self._doc_task("Converting…", lambda: s.doc.cast_column(col, kind), then)

    def delete_columns(self):
        s = self.sheet()
        if not s:
            return
        cols = [s.doc.columns[c] for c in s.selected_columns()]
        if cols and QMessageBox.question(self, APP_NAME, "Delete column(s): " + ", ".join(cols) + "?") == QMessageBox.Yes:
            self._doc_task("Deleting columns…", lambda: s.doc.delete_columns(cols))

    def move_column(self, step):
        """Ctrl+Shift+Left / Right: move the selected column(s) one place."""
        s = self.sheet()
        if not s or not s.doc.n_cols:
            return
        _, c0, _, c1 = s.block()
        gap = c0 - 1 if step < 0 else c1 + 2
        if 0 <= gap <= s.doc.n_cols:
            self.move_columns(s, c0, c1, gap)

    def move_columns(self, s, c0, c1, gap):
        """Move columns c0..c1 to the gap before column index `gap` (0 = first, n_cols = last).
        Formulas follow the cells they refer to, like Excel."""
        if self.read_only_blocked():
            return
        doc = s.doc
        names = doc.columns[c0:c1 + 1]
        new_index = gap if gap < c0 else gap - len(names)
        g = s.grid
        mode, row = g.mode, g.active[0]

        def done(_):
            n0 = doc.columns.index(names[0])
            g.set_selection((row, n0), (row, n0 + len(names) - 1), mode=mode if mode == "cols" else "cells",
                            ensure=True)
        self._doc_task("Moving columns…", lambda: doc.move_columns(names, new_index), done)

    # ---- rows
    def insert_row(self):
        s = self.sheet()
        if not s:
            return
        cur = s.current_abs()
        r0, _c0, r1, _c1 = s.block()
        pos = r0 if cur else s.doc.n_rows
        count = max(1, r1 - r0 + 1) if cur else 1            # like Excel: as many rows as are selected

        def then(at):
            if s.doc.view_idx is None:
                s.goto(at, cur[1] if cur else 0)
            else:
                self.statusBar().showMessage("Row added at the end (sorting/filter is active).", 6000)
        self._doc_task("Inserting row…" if count == 1 else f"Inserting {count:,} rows…",
                       lambda: s.doc.insert_rows(pos, count), then)

    def delete_rows(self):
        s = self.sheet()
        if not s:
            return
        rows = list(s.selected_rows())
        if not rows:
            return
        if s.grid.mode in ("cols", "all") and len(rows) == s.doc.n_rows and len(rows) > 1:
            if QMessageBox.question(self, APP_NAME, tr(f"Delete ALL {len(rows):,} rows of this view?")) != QMessageBox.Yes:
                return
        if QMessageBox.question(self, APP_NAME, f"Delete {len(rows):,} row(s)?") == QMessageBox.Yes:
            self._doc_task("Deleting rows…", lambda: s.doc.delete_rows(rows))

    # ---- misc
    def show_find(self, replace):
        if not self.find_dlg:
            self.find_dlg = FindDialog(self)
        self.find_dlg.show()
        self.find_dlg.raise_()
        self.find_dlg.find.setFocus()

    def show_help(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Formula reference")
        dlg.resize(760, 640)
        lay = QVBoxLayout(dlg)
        t = QPlainTextEdit(FUNCTION_HELP + """
WORKING LIKE EXCEL
  • Type in any cell; a formula starts with =. While typing a formula, click cells (or use the
    arrow keys) to insert references; drag to insert a range. F4 cycles A1 → $A$1 → A$1 → $A1.
  • Function names autocomplete as you type; Tab or Enter picks one and a tip shows the arguments.
  • Fill handle: drag the small square at the corner of the selection to copy formulas (references
    move with each row) or continue series (1, 2 → 3, 4 · dates · Jan, Feb · Item 1, Item 2).
    Double-click it to fill down to the last row – even millions of rows take a moment.
  • Ctrl+D fills down, Ctrl+R fills right, Ctrl+Enter puts the entry in every selected cell.
  • Copy / paste formulas: references are adjusted like in Excel. Paste ▸ Paste values only.
  • AutoSum (Alt+=) adds the selected numbers below them.
  • A formula filled down to the last row becomes a live formula column (ƒ in the header).
  • Formula columns (Formulas ▸ New formula column) are the fast way: one formula for all rows,
    computed on every core, recalculated automatically when you edit data.
  • Scroll with the mouse, PageUp/PageDown, Ctrl+Home / Ctrl+End, Ctrl+arrows. Ctrl+wheel zooms.
    Type C1500 or A1:C20 in the name box at top-left to jump to a cell or select a range.
  • Select a whole column (click its header): the status bar shows Sum/Average/Min/Max of the column.
  • Sort and filter never copy your data; Save writes all rows in the current sort order,
    'Export filtered rows' writes only what the filter shows.
  • Parquet files load and save many times faster than CSV and are much smaller.
""")
        dlg.setWindowTitle(tr("Formula reference"))
        t.setReadOnly(True)
        t.setFont(QFont("Consolas", 10))
        lay.addWidget(t)
        dlg.exec()

    def about(self):
        QMessageBox.about(self, APP_NAME,
                          f"<b>{APP_NAME} {VERSION}</b><br>{tr('Spreadsheet for huge CSV files.')}<br><br>"
                          f"{tr('Free and open source.')}<br><br>"
                          f"{tr('Engine')}: Polars {pl.__version__} ({pl.thread_pool_size()} {tr('threads')})<br>"
                          f"{tr('CPU threads available')}: {os.cpu_count()}<br><br>"
                          f"<a href='{WEBSITE}'>{WEBSITE}</a><br>"
                          f"{tr('Your data never leaves this computer.')}")

    # ---- queries (like Power Query)
    def toggle_steps(self, on):
        self.steps_dock.setVisible(bool(on))
        if on:
            self.steps_panel.load_sheet()

    def toggle_quality(self, on):
        self.quality_on = bool(on)
        self.settings.setValue("quality_bars", "true" if on else "false")
        for i in range(self.tabs.count()):
            g = self.tabs.widget(i).grid
            g._q = g._q_key = None
            g.viewport().update()

    def edit_params(self):
        import query
        from steps_ui import ParamsDialog
        d = ParamsDialog(self, query.PARAMS)
        if not d.exec():
            return
        query.PARAMS.clear()
        query.PARAMS.update(d.params())
        self.settings.setValue("query_params", json.dumps(query.PARAMS))
        used = [self.tabs.widget(i) for i in range(self.tabs.count())
                if query.params_used(query.spec_of(self.tabs.widget(i).doc) or {})]
        self.auto_refresh.update()
        if used and QMessageBox.question(self, APP_NAME, tr(f"{len(used)} sheet(s) use parameters. "
                                                            "Refresh them now?")) == QMessageBox.Yes:
            self._refresh_chain(used)

    def refresh_all(self):
        import query
        sheets = [self.tabs.widget(i) for i in range(self.tabs.count())]
        sheets = [sh for sh in sheets if query.spec_of(sh.doc)]
        if not sheets:
            return self.error("No sheet here has a source to refresh.")
        self._refresh_chain(sheets)

    def _refresh_chain(self, sheets):
        """Refresh sheets one after another; a sheet that reads other sheets comes after them."""
        import query
        by_doc = {id(sh.doc): sh for sh in sheets}
        order = [by_doc[id(d)] for d in query.refresh_order([sh.doc for sh in sheets]) if id(d) in by_doc]
        pwds = {}
        for sh in order:                          # passwords first, so the chain can run unattended
            ok, pwd = self.getdata.ask_password(query.spec_of(sh.doc), "Refresh all")
            if not ok:
                return
            pwds[id(sh)] = pwd
        t0 = time.time()

        def step(i):
            if i >= len(order):
                return self.statusBar().showMessage(tr(f"Refreshed {len(order)} sheet(s) in {time.time() - t0:.1f} s"),
                                                    10000)
            sh = order[i]
            if self.tabs.indexOf(sh) < 0:
                return step(i + 1)
            self.getdata.rebuild(sh, [dict(x) for x in getattr(sh.doc, "recipe", []) or []], pwd=pwds[id(sh)],
                                 then=lambda _doc: QTimer.singleShot(0, lambda: step(i + 1)), quiet=True)
        step(0)

    def reference_sheet(self):
        s = self.sheet()
        if not s:
            return
        self._query_sheet({"kind": "sheet", "sheet": s.doc.title}, self._unique_title(f"{s.doc.title} (2)"))

    def append_sheets(self):
        from steps_ui import PickSheetsDialog
        titles = [self.tabs.widget(i).doc.title for i in range(self.tabs.count())]
        if len(titles) < 2:
            return self.error("Open the sheets to append first (each in its own tab).")
        d = PickSheetsDialog(self, titles, self.sheet().doc.title if self.sheet() else None)
        if not d.exec() or len(d.chosen()) < 2:
            return
        self._query_sheet({"kind": "append", "sheets": d.chosen()}, self._unique_title(tr("Appended")))

    def _query_sheet(self, spec, title):
        import query

        def done(doc):
            doc.dirty = True
            self.add_doc(doc)
        self.run_task(f"Building {title}…", lambda: query.load_source(spec, title=title), done, cancellable=True)

    def merge_with_sheet(self):
        from steps_ui import MergeSheetDialog
        s = self.sheet()
        others = [self.tabs.widget(i).doc for i in range(self.tabs.count()) if self.tabs.widget(i) is not s]
        if not s or not others:
            return self.error("Open the other sheet first (each sheet in its own tab).")
        d = MergeSheetDialog(self, s.doc, others)
        if not d.exec():
            return
        other, lk, rk, how = d.values()
        self._doc_task("Merging sheets…", lambda: s.doc.join_sheet(other, lk, rk, how),
                       lambda n: self.statusBar().showMessage(tr(f"Merged with “{other}” – {s.doc.n_rows:,} rows."),
                                                              8000))

    def show_conversion_errors(self):
        s = self.sheet()
        errs = getattr(s.doc, "error_rows", None) if s else None
        if not errs:
            return self.statusBar().showMessage(tr("No conversion errors in this sheet."), 5000)
        for e in errs[-5:]:
            self._new_sheet_from(e["rows"], tr(f"Errors – {e['col']}"))
        self.statusBar().showMessage(tr(f"{sum(e['count'] for e in errs):,} values could not be converted "
                                        "(up to 100,000 rows of each are listed)."), 10000)

    def recipe_dialog(self):
        s = self.sheet()
        if s:
            RecipeDialog(self, s.doc).exec()

    def apply_recipe(self):
        s = self.sheet()
        if not s:
            return
        import recipes
        path, _ = QFileDialog.getOpenFileName(self, tr("Apply recipe"), "", tr("Recipe (*.tgrecipe);;All files (*)"))
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                steps = recipes.from_json(f.read())
        except Exception as e:  # noqa: BLE001
            return self.error(f"Cannot read the recipe:\n{e}")
        listing = "\n".join(f"{i}. {tr(recipes.describe(st))}" for i, st in enumerate(steps, 1))
        if QMessageBox.question(self, APP_NAME, f"Apply these {len(steps)} steps to '{s.doc.title}'?\n\n{listing}") \
                != QMessageBox.Yes:
            return
        self._doc_task("Applying recipe…", lambda: recipes.apply(s.doc, steps),
                       lambda n: self.statusBar().showMessage(f"Recipe applied: {n} steps.", 8000))

    def recalculate(self):
        s = self.sheet()
        if s:
            self._doc_task("Recalculating formulas…", s.doc.commit)

    def chart_dialog(self):
        s = self.sheet()
        if s:
            from charts import ChartDialog
            ChartDialog(self, s.doc, self.current_col()).exec()

    def check_updates(self, manual=False):
        if not UPDATE_URL:
            if manual:
                QMessageBox.information(self, APP_NAME, f"You have version {VERSION}.\nVisit {WEBSITE} for news.")
            return
        today = _dt.date.today().isoformat()
        if not manual and (self.settings.value("update_checked") == today
                           or self.settings.value("check_updates", "true") == "false"):
            return
        self.settings.setValue("update_checked", today)
        job = _UpdateJob()
        self._jobs.add(job)

        def found(info):
            self._jobs.discard(job)
            r = QMessageBox.question(self, APP_NAME, f"Version {info.get('version')} is available "
                                     f"(you have {VERSION}).\n\n{info.get('notes', '')}\n\nOpen the download page?")
            if r == QMessageBox.Yes:
                QDesktopServices.openUrl(QUrl(info.get("url") or WEBSITE))
        job.sig.found.connect(found)
        self.pool.start(job)
        if manual:
            self.statusBar().showMessage("Checking for updates…", 5000)

    def show_notices(self):
        path = os.path.join(HERE, "THIRD_PARTY_NOTICES.txt")
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            text = "THIRD_PARTY_NOTICES.txt is missing."
        dlg = QDialog(self)
        dlg.setWindowTitle("Third-party licences")
        dlg.resize(700, 600)
        lay = QVBoxLayout(dlg)
        t = QPlainTextEdit(text)
        t.setReadOnly(True)
        lay.addWidget(t)
        dlg.exec()


def _selftest(app):
    """Used by CI on the packaged exe: core features work without user interaction."""
    import tempfile
    try:
        import recipes
        from largefile import DiskDocument
        doc = Document.sample(100_000)
        doc.add_formula_column("Total", "=[Qty]*[UnitPrice]")
        doc.set_sort([("Total", True)])
        doc.set_filter('=[City]="Madrid"')
        assert doc.n_rows > 0
        doc.group_by(["Product"], [("Total", "Sum")])
        with tempfile.TemporaryDirectory() as tmp:
            csv = os.path.join(tmp, "s.csv")
            doc.save(csv)
            doc.save(os.path.join(tmp, "s.xlsx"), view_only=True)
            os.environ["GR_CACHE_DIR"] = os.path.join(tmp, "cache")
            big = DiskDocument.open(csv)
            recipes.apply(big, [{"op": "add_formula_column", "args": ["Dbl", "=[Qty]*2"], "kwargs": {}}])
            big.set_sort([("Dbl", False)])
            assert big.n_rows == doc.total_rows and big.get_block(0, 5)[0]
            big.close()
        w = MainWindow()
        s = w.add_doc(doc)
        s.grid.set_selection((0, 0))
        doc.clear_view()
        blank = w.add_doc(Document.blank(20, 4))
        blank.grid.set_selection((0, 0))
        w.commit_entry("1")
        w.do_fill((0, 0, 0, 0), (0, 0, 9, 0))                  # a single number is copied down, like Excel
        blank.grid.set_selection((0, 1))
        w.commit_entry("=A1*2")
        w.do_fill((0, 1, 0, 1), (0, 1, 9, 1))
        assert blank.doc.formula_at(9, "B") == "=A10*2", blank.doc.formula_at(9, "B")
        from charts import ChartDialog
        ChartDialog(w, doc, "City")
        print("selftest ok", VERSION, pl.__version__)
        return 0
    except Exception:  # noqa: BLE001
        log.exception("selftest failed")
        import traceback
        traceback.print_exc()
        return 1


def main(app=None, splash=None):
    import crash
    crash.setup_logging()
    crash.install_excepthook()
    if app is None:
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
        app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    st = settings()
    apply_theme(app, st.value("theme", "light"))
    if "--selftest" in sys.argv:
        os.environ["GR_NO_RECOVERY"] = "1"
        sys.exit(_selftest(app))
    from largefile import prune_cache
    prune_cache()
    w = MainWindow()
    if st.value("maximized", "true") != "false":
        w.showMaximized()
    else:
        w.show()
    if splash is not None:
        splash.finish(w)
    if st.value("tour_done", "") != "true" and not os.environ.get("GR_NO_TOUR"):
        QTimer.singleShot(600, w.show_tour)
    files = [a for a in sys.argv[1:] if not a.startswith("-") and os.path.isfile(a)]
    if files:
        w.open_file(files[0])
    else:
        QTimer.singleShot(200, w.restore_session)
    sys.exit(app.exec())
