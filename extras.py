"""Smaller windows: scheduled recipes, PDF / print, keyboard shortcuts, first-run tour, feedback."""
from __future__ import annotations

import json
import os
import platform
import re

from PySide6.QtCore import QMarginsF, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QKeySequence, QPageLayout, QPageSize, QPainter
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QKeySequenceEdit, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QTimeEdit, QVBoxLayout, QWidget)

from i18n import tr
from version import APP_NAME, VERSION, WEBSITE


# ================================================================== scheduled recipes
class ScheduleDialog(QDialog):
    DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]

    def __init__(self, main, sheet):
        super().__init__(main)
        self.main, self.sheet = main, sheet
        self.setWindowTitle(tr("Schedule a recipe"))
        self.resize(640, 420)
        f = QFormLayout(self)
        intro = QLabel(tr("Gigarow runs the recipe by itself – even when it is closed – on new data, and saves the "
                          "result. Windows Task Scheduler starts it at the time you choose."))
        intro.setWordWrap(True)
        f.addRow(intro)
        self.use_sheet = QRadioButton(tr("The steps recorded on this sheet"))
        self.use_file = QRadioButton(tr("A saved recipe file:"))
        steps = getattr(sheet.doc, "recipe", []) if sheet else []
        self.use_sheet.setEnabled(bool(steps))
        (self.use_sheet if steps else self.use_file).setChecked(True)
        self.recipe = QLineEdit()
        f.addRow(tr("Recipe:"), self.use_sheet)
        f.addRow("", self._browse_row(self.use_file, self.recipe, lambda: QFileDialog.getOpenFileName(
            self, tr("Recipe"), "", tr("Recipes (*.json)"))[0]))
        self.input = QLineEdit(getattr(sheet.doc, "source", None) or sheet.doc.path or "" if sheet else "")
        f.addRow(tr("Input file or folder:"), self._browse_row(None, self.input, self._pick_input))
        self.output = QLineEdit(os.path.join(os.path.expanduser("~"), "Documents", "result_{date}.csv"))
        f.addRow(tr("Save the result as:"), self._browse_row(None, self.output, lambda: QFileDialog.getSaveFileName(
            self, tr("Result"), self.output.text(), tr("CSV (*.csv);;Excel (*.xlsx);;Parquet (*.parquet)"))[0]))
        hint = QLabel(tr("{date} in the name is replaced by the date of the run, so earlier results are kept."))
        hint.setObjectName("FilterInfo")
        f.addRow("", hint)
        h = QHBoxLayout()
        self.when = QComboBox()
        self.when.addItems([tr("Every day"), tr("Every week on"), tr("Every month on day")])
        self.day = QComboBox()
        self.day.addItems([tr(d) for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")])
        self.mday = QSpinBox()
        self.mday.setRange(1, 28)
        self.time = QTimeEdit()
        self.time.setDisplayFormat("HH:mm")
        from PySide6.QtCore import QTime
        self.time.setTime(QTime(7, 30))
        for w in (self.when, self.day, self.mday, QLabel(tr("at")), self.time):
            h.addWidget(w)
        h.addStretch(1)
        f.addRow(tr("When:"), h)
        self.name = QLineEdit(re.sub(r"[^\w\- ]", "", (sheet.doc.title if sheet else "Recipe"))[:40] or "Recipe")
        f.addRow(tr("Task name:"), self.name)
        bb = QDialogButtonBox()
        self.run_now = bb.addButton(tr("Run once now"), QDialogButtonBox.ActionRole)
        create = bb.addButton(tr("Create scheduled task"), QDialogButtonBox.AcceptRole)
        create.setDefault(True)
        bb.addButton(QDialogButtonBox.Cancel)
        bb.rejected.connect(self.reject)
        create.clicked.connect(self.create)
        self.run_now.clicked.connect(self.run_once)
        f.addRow(bb)
        self.when.currentIndexChanged.connect(self._sync)
        self._sync()

    def _browse_row(self, lead, edit, pick):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        if lead is not None:
            h.addWidget(lead)
        h.addWidget(edit, 1)
        b = QPushButton("…")
        b.setFixedWidth(32)
        b.clicked.connect(lambda: (lambda p: p and edit.setText(p))(pick()))
        h.addWidget(b)
        return w

    def _pick_input(self):
        box = QMessageBox(self)
        box.setText(tr("Use one file or a whole folder (all its files combined)?"))
        bf = box.addButton(tr("One file"), QMessageBox.AcceptRole)
        box.addButton(tr("A folder"), QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is bf:
            return QFileDialog.getOpenFileName(self, tr("Input file"))[0]
        return QFileDialog.getExistingDirectory(self, tr("Input folder"))

    def _sync(self, *_):
        i = self.when.currentIndex()
        self.day.setVisible(i == 1)
        self.mday.setVisible(i == 2)

    def _recipe_path(self):
        if self.use_file.isChecked():
            return self.recipe.text().strip()
        import recipes
        from crash import config_dir
        d = os.path.join(config_dir(), "recipes")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, re.sub(r"[^\w\-]+", "_", self.name.text().strip() or "recipe") + ".json")
        with open(p, "w", encoding="utf-8") as f:
            f.write(recipes.to_json(self.sheet.doc.recipe))
        return p

    def _check(self):
        if not self.input.text().strip() or not os.path.exists(self.input.text().strip()):
            QMessageBox.warning(self, APP_NAME, tr("Choose an input file or folder that exists."))
            return None
        rp = self._recipe_path()
        if not rp or not os.path.exists(rp):
            QMessageBox.warning(self, APP_NAME, tr("Choose a recipe file."))
            return None
        return rp

    def run_once(self):
        import batch
        rp = self._check()
        if not rp:
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            code = batch.run(rp, self.input.text().strip(), self.output.text().strip())
        except Exception as e:  # noqa: BLE001
            code, msg = 1, str(e)
        else:
            msg = ""
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(self, APP_NAME, tr("Done. The result was saved.") if code == 0 else
                                tr("The run failed: ") + (msg or tr("see the log file (Help ▸ Open log folder).")))

    def create(self):
        import batch
        rp = self._check()
        if not rp:
            return
        when = ["DAILY", "WEEKLY", "MONTHLY"][self.when.currentIndex()]
        day = self.DAYS[self.day.currentIndex()] if when == "WEEKLY" else self.mday.value()
        ok, msg = batch.create_task(self.name.text().strip() or "Recipe", rp, self.input.text().strip(),
                                    self.output.text().strip(), when, day, self.time.time().toString("HH:mm"))
        if ok:
            QMessageBox.information(self, APP_NAME, tr("Scheduled. You can see or delete it in Windows Task "
                                                       "Scheduler, folder “Gigarow”."))
            self.accept()
        else:
            QMessageBox.warning(self, APP_NAME, tr("The task could not be created:") + "\n\n" + msg)


# ================================================================== PDF / print
def paint_table(printer_or_writer, doc, grid, rows_limit=5000, title=None, landscape=True):
    """Draw the visible columns of a sheet over pages (header repeated, page numbers)."""
    from engine import is_numeric
    p = QPainter(printer_or_writer)
    page = printer_or_writer.pageLayout().paintRectPixels(printer_or_writer.resolution())
    W, H = page.width(), page.height()
    dpi = printer_or_writer.resolution()
    font = QFont("Segoe UI" if os.name == "nt" else "DejaVu Sans", 8)
    bold = QFont(font)
    bold.setBold(True)
    p.setFont(font)
    fm = QFontMetrics(font, printer_or_writer)
    rh = int(fm.height() * 1.45)
    cols = [c for c in doc.columns if c not in getattr(grid, "hidden", set())]
    n = min(doc.n_rows, rows_limit)
    rows, _, _ = doc.get_block(0, n)
    idx = [doc.columns.index(c) for c in cols]
    scale = dpi / 96
    widths = [min(max(int(grid.colw.get(c, 100) * scale * 0.9), int(40 * scale)), W) for c in cols]
    groups, cur, x = [], [], 0          # columns that fit across one page
    for i, w in enumerate(widths):
        if cur and x + w > W:
            groups.append(cur)
            cur, x = [], 0
        cur.append(i)
        x += w
    if cur:
        groups.append(cur)
    per_page = max(1, (H - rh * 3) // rh)
    pages = [(g, start) for g in groups for start in range(0, max(1, n), per_page)]
    for k, (g, start) in enumerate(pages):
        if k:
            printer_or_writer.newPage()
        y = 0
        p.setFont(bold)
        p.drawText(QRectF(0, y, W, rh), Qt.AlignLeft | Qt.AlignVCenter, title or doc.title)
        p.setFont(font)
        p.drawText(QRectF(0, y, W, rh), Qt.AlignRight | Qt.AlignVCenter, f"{k + 1} / {len(pages)}")
        y += rh * 1.3
        x = 0
        p.setFont(bold)
        p.fillRect(QRectF(0, y, sum(widths[i] for i in g), rh), QColor("#e8eef9"))
        for i in g:
            p.drawText(QRectF(x + 4, y, widths[i] - 8, rh), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(cols[i], Qt.ElideRight, widths[i] - 8))
            x += widths[i]
        p.setFont(font)
        y += rh
        for r in range(start, min(n, start + per_page)):
            x = 0
            if (r - start) % 2:
                p.fillRect(QRectF(0, y, sum(widths[i] for i in g), rh), QColor("#f6f7f9"))
            for i in g:
                txt = " ".join(rows[r][idx[i]].split("\n"))
                right = is_numeric(doc.schema[cols[i]])
                fmt = grid.formats.get(cols[i])
                if fmt:
                    from grid import format_number
                    txt = format_number(txt, fmt)
                p.drawText(QRectF(x + 4, y, widths[i] - 8, rh),
                           Qt.AlignVCenter | (Qt.AlignRight if right else Qt.AlignLeft),
                           fm.elidedText(txt, Qt.ElideRight, widths[i] - 8))
                x += widths[i]
            y += rh
    p.end()
    return len(pages)


def export_pdf(path, doc, grid, rows_limit=5000, landscape=True):
    from PySide6.QtGui import QPdfWriter
    w = QPdfWriter(path)
    w.setResolution(150)
    w.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape if landscape else QPageLayout.Portrait,
                                QMarginsF(12, 12, 12, 12), QPageLayout.Millimeter))
    w.setTitle(doc.title)
    w.setCreator(f"{APP_NAME} {VERSION}")
    return paint_table(w, doc, grid, rows_limit, landscape=landscape)


class PdfDialog(QDialog):
    def __init__(self, parent, doc):
        super().__init__(parent)
        self.setWindowTitle(tr("Export to PDF / Print"))
        f = QFormLayout(self)
        self.rows = QSpinBox()
        self.rows.setRange(1, 200_000)
        self.rows.setValue(min(doc.n_rows, 2000) or 1)
        self.landscape = QComboBox()
        self.landscape.addItems([tr("Landscape"), tr("Portrait")])
        f.addRow(tr("Rows (from the top of the current view):"), self.rows)
        f.addRow(tr("Orientation:"), self.landscape)
        note = QLabel(tr("Uses the current sort, filter, number formats and column widths. Columns that do not "
                         "fit go on extra pages."))
        note.setWordWrap(True)
        note.setObjectName("FilterInfo")
        f.addRow(note)
        bb = QDialogButtonBox()
        self.pdf = bb.addButton(tr("Save PDF…"), QDialogButtonBox.AcceptRole)
        self.prn = bb.addButton(tr("Print…"), QDialogButtonBox.AcceptRole)
        bb.addButton(QDialogButtonBox.Cancel)
        self.choice = None
        self.pdf.clicked.connect(lambda: self._done("pdf"))
        self.prn.clicked.connect(lambda: self._done("print"))
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _done(self, c):
        self.choice = c
        self.accept()


def print_sheet(parent, doc, grid, rows_limit, landscape):
    from PySide6.QtPrintSupport import QPrintDialog, QPrinter
    pr = QPrinter(QPrinter.HighResolution)
    pr.setPageOrientation(QPageLayout.Landscape if landscape else QPageLayout.Portrait)
    if QPrintDialog(pr, parent).exec():
        return paint_table(pr, doc, grid, rows_limit, landscape=landscape)
    return 0


# ================================================================== keyboard shortcuts
GRID_KEYS = [
    ("Arrows / Shift+arrows", "Move / extend the selection"), ("Ctrl+arrows", "Jump to the edge of the data (like Excel)"), ("Ctrl+Shift+arrows", "Select up to the edge of the data"),
    ("Ctrl+Home / Ctrl+End", "First / last cell"), ("PageUp / PageDown", "One screen up / down"),
    ("Enter / Tab", "Confirm and move down / right"), ("F2", "Edit the cell"), ("F4", "Toggle $ in a reference"),
    ("Ctrl+Enter", "Put the entry in every selected cell"), ("Esc", "Cancel the entry"),
    ("Delete", "Clear the selected cells"), ("Ctrl+Space / Shift+Space", "Select the column / row"),
    ("Ctrl+A", "Select all"), ("Ctrl+wheel", "Zoom"), ("Shift+wheel", "Scroll sideways"),
    ("Drag the fill handle", "Fill formulas or a series"), ("Double-click the fill handle", "Fill to the last row"),
    ("Drag a selected header", "Move columns"),
    ("F5 / Ctrl+G", "Go to a cell, range, row or column"), ("F12", "Save as"), ("Ctrl+PgUp / Ctrl+PgDn", "Previous / next sheet"),
    ("Shift+F11", "New sheet"), ("Ctrl+;", "Insert today's date"), ("Ctrl+Shift+:", "Insert the current time"),
    ("Ctrl+0 / Ctrl+Shift+0", "Hide / unhide columns"), ("Ctrl+9 / Ctrl+Shift+9", "Hide / unhide rows"), ("Ctrl+Shift+Space", "Select all"),
    ("Ctrl+Backspace", "Scroll to the active cell"), ("Ctrl+Alt+V", "Paste values only"),
    ("Ctrl+click / Ctrl+drag", "Select several separate cells or ranges"), ("Ctrl+B / Ctrl+I / Ctrl+U", "Bold / italic / underline"), ("Ctrl+E", "Flash Fill: fill the column from the examples above"), ("Ctrl+T", "Format as table"),
]


class ShortcutsDialog(QDialog):
    """Cheat sheet of every shortcut; the commands' shortcuts can be changed here."""

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle(tr("Keyboard shortcuts"))
        self.resize(720, 640)
        v = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search"))
        self.search.setClearButtonEnabled(True)
        v.addWidget(self.search)
        self.table = QTableWidget()
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels([tr("Command"), tr("Shortcut (click to change)")])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.table.setColumnWidth(1, 240)
        self.table.verticalHeader().hide()
        acts = sorted(((k, a) for k, a in main.actions.items() if a.text()), key=lambda x: x[1].text().replace("&", ""))
        self.edits = {}
        rows = len(acts) + len(GRID_KEYS)
        self.table.setRowCount(rows)
        for r, (k, a) in enumerate(acts):
            it = QTableWidgetItem(a.text().replace("&&", "&"))
            it.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(r, 0, it)
            ed = QKeySequenceEdit(a.shortcut())
            ed.setClearButtonEnabled(True) if hasattr(ed, "setClearButtonEnabled") else None
            self.table.setCellWidget(r, 1, ed)
            self.edits[k] = ed
        for i, (keys, what) in enumerate(GRID_KEYS):
            r = len(acts) + i
            a = QTableWidgetItem(tr(what))
            a.setFlags(Qt.ItemIsEnabled)
            b = QTableWidgetItem(tr(keys))
            b.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(r, 0, a)
            self.table.setItem(r, 1, b)
        v.addWidget(self.table, 1)
        h = QHBoxLayout()
        reset = QPushButton(tr("Restore defaults"))
        reset.clicked.connect(self.reset)
        h.addWidget(reset)
        h.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        h.addWidget(bb)
        v.addLayout(h)
        self.search.textChanged.connect(self._filter)

    def _filter(self, t):
        t = t.lower()
        for r in range(self.table.rowCount()):
            txt = self.table.item(r, 0).text().lower()
            w = self.table.cellWidget(r, 1)
            keys = w.keySequence().toString().lower() if w else self.table.item(r, 1).text().lower()
            self.table.setRowHidden(r, bool(t) and t not in txt and t not in keys)

    def reset(self):
        self.main.settings.remove("shortcuts")
        for k, ed in self.edits.items():
            ed.setKeySequence(QKeySequence(self.main._default_shortcuts.get(k, "")))

    def save(self):
        seen, custom = {}, {}
        for k, ed in self.edits.items():
            seq = ed.keySequence().toString()
            if seq and seq in seen:
                QMessageBox.warning(self, APP_NAME, tr("This shortcut is used twice:") + f" {seq}")
                return
            seen[seq] = k
            if seq != self.main._default_shortcuts.get(k, ""):
                custom[k] = seq
        self.main.settings.setValue("shortcuts", json.dumps(custom))
        self.main.apply_custom_shortcuts()
        self.accept()


# ================================================================== first-run tour
TOUR = [
    ("folder-open", "Open anything", "Open CSV, Excel, Parquet or JSON files of any size – drag them onto the window. "
     "Data ▸ Get data also combines a whole folder, reads databases and web pages."),
    ("square-function", "Formulas like Excel", "Type = in a cell and click other cells to build a formula. Drag the small "
     "square at the corner of the selection to fill it down – or double-click it to fill millions of rows at once."),
    ("funnel", "Filter and sort", "Every column header has a ▾ button: tick values, search, or use Text, Number and Date "
     "filters. Drag a selected header to move the column."),
    ("brush-cleaning", "Clean and check", "Data ▸ Clean fixes spaces, case and blanks, splits and merges columns and fixes "
     "similar spellings. View ▸ Column profile shows what is in a column."),
    ("table-properties", "Summarise", "Insert ▸ PivotTable, charts, conditional formatting, comparing two files and SQL "
     "queries – all on every CPU core."),
    ("wand-sparkles", "Repeat it next month", "Every step is recorded. Save it as a recipe and run it on next month's file, "
     "or schedule it to run by itself (Data ▸ Automation)."),
]


class TourDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        from ui_kit import icon
        self.setWindowTitle(tr("Welcome to") + f" {APP_NAME}")
        self.resize(560, 330)
        v = QVBoxLayout(self)
        self.stack = QStackedWidget()
        for ic, title, text in TOUR:
            w = QWidget()
            h = QHBoxLayout(w)
            lab = QLabel()
            lab.setPixmap(icon(ic, 64).pixmap(64, 64))
            lab.setAlignment(Qt.AlignTop)
            h.addWidget(lab)
            t = QLabel(f"<h2>{tr(title)}</h2><p style='font-size:11pt'>{tr(text)}</p>")
            t.setWordWrap(True)
            t.setAlignment(Qt.AlignTop)
            h.addWidget(t, 1)
            self.stack.addWidget(w)
        v.addWidget(self.stack, 1)
        h = QHBoxLayout()
        self.dots = QLabel()
        h.addWidget(self.dots)
        h.addStretch(1)
        self.back = QPushButton(tr("Back"))
        self.next = QPushButton(tr("Next"))
        self.next.setDefault(True)
        h.addWidget(self.back)
        h.addWidget(self.next)
        v.addLayout(h)
        self.back.clicked.connect(lambda: self.go(-1))
        self.next.clicked.connect(lambda: self.go(1))
        self.go(0)

    def go(self, d):
        i = self.stack.currentIndex() + d
        if i >= self.stack.count():
            return self.accept()
        self.stack.setCurrentIndex(max(0, i))
        i = self.stack.currentIndex()
        self.back.setEnabled(i > 0)
        self.next.setText(tr("Start") if i == self.stack.count() - 1 else tr("Next"))
        self.dots.setText("  ".join("●" if k == i else "○" for k in range(self.stack.count())))


# ================================================================== feedback
def diagnostics() -> str:
    import polars as pl
    try:
        import psutil
        ram = f"{psutil.virtual_memory().total / 1e9:.1f} GB"
    except Exception:  # noqa: BLE001
        ram = "?"
    return (f"{APP_NAME} {VERSION}\nWindows/OS: {platform.platform()}\nPython {platform.python_version()} · "
            f"Polars {pl.__version__}\nCPUs: {os.cpu_count()} · RAM: {ram}")


class FeedbackDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Send feedback"))
        self.resize(560, 420)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("What happened, what did you expect, or what would you like Gigarow to do?")))
        self.text = QPlainTextEdit()
        v.addWidget(self.text, 1)
        self.diag = QCheckBox(tr("Include technical details (version, Windows, memory – no data from your files)"))
        self.diag.setChecked(True)
        v.addWidget(self.diag)
        note = QLabel(tr("Your browser opens a new issue on the project's GitHub page with this text. To help with "
                         "a crash, also attach the newest file from the log folder."))
        note.setWordWrap(True)
        note.setObjectName("FilterInfo")
        v.addWidget(note)
        bb = QDialogButtonBox()
        logs = bb.addButton(tr("Open log folder"), QDialogButtonBox.ActionRole)
        copy = bb.addButton(tr("Copy"), QDialogButtonBox.ActionRole)
        send = bb.addButton(tr("Report on GitHub"), QDialogButtonBox.AcceptRole)
        bb.addButton(QDialogButtonBox.Cancel)
        send.setDefault(True)
        logs.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(__import__("crash").log_dir())))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.body()))
        send.clicked.connect(self.send)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def body(self):
        b = self.text.toPlainText().strip()
        if self.diag.isChecked():
            b += "\n\n---\n" + diagnostics()
        return b

    def send(self):
        from urllib.parse import quote
        url = f"{WEBSITE.rstrip('/')}/issues/new?title={quote(APP_NAME + ' feedback')}&body={quote(self.body()[:1800])}"
        QDesktopServices.openUrl(QUrl(url))
        self.accept()

    def sizeHint(self):
        return QSize(560, 420)
