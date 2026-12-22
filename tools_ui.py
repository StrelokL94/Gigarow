"""Dialogs and panels for the data tools: column profile, cleaning, similar spellings, compare, SQL, pivot."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QRectF, QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QSplitter, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import analysis as A
from autofilter import _Run
from engine import fmt_value
from getdata import _preview_table, fill_preview
from i18n import tr
from ui_kit import THEME


def _safe(cb):
    """A result can arrive after its window was closed: ignore it instead of crashing."""
    def run(*a):
        try:
            cb(*a)
        except RuntimeError as e:
            if "already deleted" not in str(e):
                raise
    return run


def _bg(fn, done, fail=None):
    job = _Run(fn)
    job.sig.done.connect(_safe(done))
    if fail:
        job.sig.fail.connect(_safe(fail))
    _bg.jobs = getattr(_bg, "jobs", set())
    _bg.jobs.add(job)
    job.sig.done.connect(lambda *_: _bg.jobs.discard(job))
    job.sig.fail.connect(lambda *_: _bg.jobs.discard(job))
    QThreadPool.globalInstance().start(job)


# ================================================================== column profile panel
class _Bars(QWidget):
    """Top values as horizontal bars, or a histogram."""

    def __init__(self):
        super().__init__()
        self.items, self.hist = [], None
        self.setMinimumHeight(40)

    def set_top(self, items):
        self.items, self.hist = items, None
        self.setMinimumHeight(22 * len(items) + 4)
        self.update()

    def set_hist(self, hist):
        self.items, self.hist = [], hist
        self.setMinimumHeight(110)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        t = THEME
        w = self.width()
        acc = QColor(t["accent"])
        soft = QColor(t["accent"])
        soft.setAlpha(60)
        if self.hist:
            counts = self.hist["counts"]
            m = max(counts) or 1
            bw = (w - 8) / len(counts)
            h = self.height() - 22
            for i, n in enumerate(counts):
                bh = h * n / m
                p.fillRect(QRectF(4 + i * bw + 1, 4 + h - bh, bw - 2, bh), acc)
            p.setPen(QColor(t["text_muted"]))
            p.drawText(QRectF(4, h + 6, w / 2, 16), Qt.AlignLeft, fmt_value(round(self.hist["lo"], 4)))
            p.drawText(QRectF(w / 2, h + 6, w / 2 - 4, 16), Qt.AlignRight, fmt_value(round(self.hist["hi"], 4)))
            return
        if not self.items:
            return
        m = max(n for _, n in self.items) or 1
        for i, (v, n) in enumerate(self.items):
            y = 2 + i * 22
            p.fillRect(QRectF(0, y, (w - 2) * n / m, 19), soft)
            p.setPen(QColor(t["text"]))
            fm = p.fontMetrics()
            p.drawText(QRectF(6, y, w - 80, 19), Qt.AlignVCenter | Qt.AlignLeft, fm.elidedText(v or "(blank)", Qt.ElideRight, w - 90))
            p.setPen(QColor(t["text_muted"]))
            p.drawText(QRectF(w - 78, y, 72, 19), Qt.AlignVCenter | Qt.AlignRight, f"{n:,}")


class ProfilePanel(QScrollArea):
    """Right-hand panel: what is in the selected column (blanks, distinct values, statistics, top values)."""

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setWidgetResizable(True)
        self.setObjectName("ProfilePanel")
        body = QWidget()
        self.v = QVBoxLayout(body)
        self.v.setContentsMargins(10, 10, 10, 10)
        self.title = QLabel()
        self.title.setObjectName("ProfileTitle")
        self.title.setWordWrap(True)
        self.v.addWidget(self.title)
        self.grid = QGridLayout()
        self.v.addLayout(self.grid)
        self.top_lbl = QLabel()
        self.top_lbl.setObjectName("SectionTitle")
        self.v.addWidget(self.top_lbl)
        self.bars = _Bars()
        self.v.addWidget(self.bars)
        self.hist_lbl = QLabel()
        self.hist_lbl.setObjectName("SectionTitle")
        self.v.addWidget(self.hist_lbl)
        self.hist = _Bars()
        self.v.addWidget(self.hist)
        self.v.addStretch(1)
        self.setWidget(body)
        self.setMinimumWidth(260)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self._load)
        self._key = None

    def schedule(self):
        if self.isVisible():
            self._timer.start()

    def _load(self):
        s = self.main.sheet()
        if not s or not s.doc.n_cols or self.main._busy:
            return
        col = s.doc.columns[s.current_abs()[1]] if s.current_abs() else s.doc.columns[0]
        key = (id(s.doc), col, getattr(s.doc, "version", 0), s.doc.total_rows)
        if key == self._key:
            return
        self._key = key
        name = escape(col)
        self.title.setText(f"<b>{name}</b><br><span style='color:{THEME['text_muted']}'>{tr('Calculating…')}</span>")
        doc = s.doc
        _bg(lambda: A.profile(doc, col), self._show, lambda m: self.title.setText(f"<b>{name}</b><br>{escape(m)}"))

    def _show(self, p):
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        rows = max(1, p["rows"])
        self.title.setText(f"<b>{escape(p['column'])}</b><br><span style='color:{THEME['text_muted']}'>{p['type']}</span>")
        lines = [(tr("Rows"), f"{p['rows']:,}"),
                 (tr("Blanks"), f"{p['blanks']:,}  ({p['blanks'] / rows:.1%})"),
                 (tr("Distinct values"), f"{p['distinct']:,}")]
        for k, v in (p.get("stats") or {}).items():
            lines.append((tr(k.capitalize()), fmt_value(round(v, 4) if isinstance(v, float) else v)))
        for i, (k, v) in enumerate(lines):
            a, b = QLabel(k), QLabel(v)
            a.setObjectName("FilterInfo")
            b.setAlignment(Qt.AlignRight)
            b.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.grid.addWidget(a, i, 0)
            self.grid.addWidget(b, i, 1)
        self.top_lbl.setText(tr("MOST FREQUENT VALUES"))
        self.bars.set_top(p.get("top") or [])
        if p.get("hist"):
            self.hist_lbl.setText(tr("DISTRIBUTION"))
            self.hist_lbl.show()
            self.hist.show()
            self.hist.set_hist(p["hist"])
        else:
            self.hist_lbl.hide()
            self.hist.hide()


# ================================================================== cleaning dialogs
SEPARATORS = [("Comma  ,", ","), ("Semicolon  ;", ";"), ("Space", " "), ("Tab", "\t"), ("Pipe  |", "|"),
              ("Dash  -", "-"), ("Slash  /", "/"), ("Custom…", None)]


class SplitDialog(QDialog):
    def __init__(self, parent, col):
        super().__init__(parent)
        self.setWindowTitle(tr("Split column"))
        f = QFormLayout(self)
        f.addRow(QLabel(tr("Split") + f" <b>{escape(col)}</b> " + tr("into new columns after it.")))
        self.sep = QComboBox()
        for label, _ in SEPARATORS:
            self.sep.addItem(tr(label))
        self.custom = QLineEdit()
        self.custom.setEnabled(False)
        self.sep.currentIndexChanged.connect(lambda i: self.custom.setEnabled(SEPARATORS[i][1] is None))
        self.parts = QSpinBox()
        self.parts.setRange(0, 50)
        self.parts.setSpecialValueText(tr("As many as needed"))
        f.addRow(tr("Separator:"), self.sep)
        f.addRow(tr("Custom separator:"), self.custom)
        f.addRow(tr("Number of columns:"), self.parts)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def values(self):
        s = SEPARATORS[self.sep.currentIndex()][1]
        return (s if s is not None else self.custom.text() or ","), self.parts.value()


class MergeDialog(QDialog):
    def __init__(self, parent, cols):
        super().__init__(parent)
        self.setWindowTitle(tr("Merge columns"))
        f = QFormLayout(self)
        f.addRow(QLabel(tr("Columns:") + " <b>" + escape(", ".join(cols)) + "</b>"))
        self.sep = QLineEdit(" ")
        self.name = QLineEdit("_".join(cols))
        f.addRow(tr("Separator:"), self.sep)
        f.addRow(tr("New column name:"), self.name)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)


class SimilarDialog(QDialog):
    """Fix similar spellings: groups of values that look like the same thing, with the spelling to keep."""

    def __init__(self, parent, col, groups):
        super().__init__(parent)
        self.setWindowTitle(tr("Fix similar spellings") + f" – {col}")
        self.resize(640, 520)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Tick the groups to fix. Every value of a group becomes the spelling shown in bold "
                              "(double-click it to type another).")))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Write as"), tr("Rows")])
        self.tree.setColumnWidth(0, 440)
        for g in groups:
            top = QTreeWidgetItem([g["canonical"], f"{sum(n for _, n in g['members']):,}"])
            top.setFlags(top.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEditable)
            top.setCheckState(0, Qt.Checked)
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for val, n in g["members"]:
                ch = QTreeWidgetItem([repr(val)[1:-1] if val != val.strip() else val, f"{n:,}"])
                ch.setData(0, Qt.UserRole, val)
                top.addChild(ch)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        v.addWidget(self.tree, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Fix"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def mapping(self):
        out = {}
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top.checkState(0) != Qt.Checked:
                continue
            target = top.text(0)
            for j in range(top.childCount()):
                val = top.child(j).data(0, Qt.UserRole)
                if val != target:
                    out[val] = target
        return out


# ================================================================== compare
class CompareDialog(QDialog):
    def __init__(self, parent, sheets, current=None):
        super().__init__(parent)
        self.sheets = sheets
        self.setWindowTitle(tr("Compare two sheets"))
        self.resize(560, 460)
        f = QFormLayout(self)
        self.a, self.b = QComboBox(), QComboBox()
        for s in sheets:
            self.a.addItem(s.doc.title)
            self.b.addItem(s.doc.title)
        if current in sheets:
            self.a.setCurrentIndex(sheets.index(current))
        self.b.setCurrentIndex(1 if len(sheets) > 1 and self.a.currentIndex() == 0 else 0)
        self.keys = QListWidget()
        self.keys.setSelectionMode(QAbstractItemView.MultiSelection)
        self.same = QCheckBox(tr("Also list rows that did not change"))
        f.addRow(tr("Old / first sheet:"), self.a)
        f.addRow(tr("New / second sheet:"), self.b)
        f.addRow(QLabel(tr("Key column(s) that identify a row (e.g. an ID):")))
        f.addRow(self.keys)
        f.addRow(self.same)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Compare"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.a.currentIndexChanged.connect(self._fill)
        self.b.currentIndexChanged.connect(self._fill)
        self._fill()

    def _fill(self, *_):
        da, db = self.sheets[self.a.currentIndex()].doc, self.sheets[self.b.currentIndex()].doc
        self.keys.clear()
        common = [c for c in da.columns if c in db.columns]
        for c in common:
            self.keys.addItem(c)
        if common:
            self.keys.item(0).setSelected(True)

    def values(self):
        return (self.sheets[self.a.currentIndex()].doc, self.sheets[self.b.currentIndex()].doc,
                [i.text() for i in self.keys.selectedItems()], self.same.isChecked())


# ================================================================== SQL
class SqlDialog(QDialog):
    def __init__(self, parent, sheets):
        super().__init__(parent)
        self.setWindowTitle(tr("SQL query"))
        self.resize(900, 640)
        used = set()
        self.tables = {A.table_name(s.doc.title, used): s.doc for s in sheets}
        v = QVBoxLayout(self)
        names = "   ".join(f"<b>{escape(A.sql_name(n))}</b> ({escape(d.title)})" for n, d in self.tables.items())
        lab = QLabel(tr("Tables:") + " " + names)
        lab.setWordWrap(True)
        v.addWidget(lab)
        self.edit = QPlainTextEdit()
        self.edit.setFont(QFont("Consolas", 10))
        first = next(iter(self.tables), "sheet")
        self.edit.setPlainText(f"SELECT *\nFROM {A.sql_name(first)}\nLIMIT 100")
        self.edit.setMaximumHeight(160)
        v.addWidget(self.edit)
        h = QHBoxLayout()
        run = QPushButton(tr("Run (Ctrl+Enter)"))
        run.clicked.connect(self.run)
        h.addWidget(run)
        self.status = QLabel()
        self.status.setObjectName("FilterInfo")
        self.status.setWordWrap(True)
        h.addWidget(self.status, 1)
        v.addLayout(h)
        self.table = _preview_table()
        v.addWidget(self.table, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Open result as a new sheet"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        hint = QLabel(tr("Standard SQL: SELECT, WHERE, GROUP BY, ORDER BY, JOIN between sheets, COUNT, SUM, AVG… "
                         "Queries use all rows (filters of the sheets are ignored)."))
        hint.setObjectName("FilterInfo")
        hint.setWordWrap(True)
        v.addWidget(hint)
        from PySide6.QtGui import QKeySequence, QShortcut
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.run)

    def query(self):
        return self.edit.toPlainText().strip().rstrip(";")

    def run(self):
        self.status.setText(tr("Running…"))
        q = self.query()
        _bg(lambda: A.run_sql(q, self.tables, limit=200),
            lambda df: (fill_preview(self.table, df),
                        self.status.setText(tr(f"Preview: {df.height:,} rows · {df.width} columns"))),
            lambda m: self.status.setText(m))


# ================================================================== pivot designer
class _Zone(QListWidget):
    def __init__(self, accept_dups=False):
        super().__init__()
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setMinimumHeight(90)
        self.accept_dups = accept_dups

    def names(self):
        return [self.item(i).data(Qt.UserRole) or self.item(i).text() for i in range(self.count())]


class PivotDialog(QDialog):
    """Drag fields into Rows, Columns and Values, like Excel's PivotTable Fields pane."""

    def __init__(self, parent, doc):
        super().__init__(parent)
        self.doc = doc
        self.setWindowTitle(tr("PivotTable"))
        self.resize(1040, 660)
        root = QHBoxLayout(self)
        split = QSplitter()
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.addWidget(QLabel(tr("FIELDS – drag them into the boxes below, or double-click")))
        self.fields = QListWidget()
        self.fields.setDragDropMode(QAbstractItemView.DragOnly)
        self.fields.setDefaultDropAction(Qt.CopyAction)
        for c in doc.columns:
            it = QListWidgetItem(c)
            it.setData(Qt.UserRole, c)
            self.fields.addItem(it)
        lv.addWidget(self.fields, 1)
        g = QGridLayout()
        self.rows, self.cols, self.vals = _Zone(), _Zone(), _Zone(True)
        for i, (label, z) in enumerate(((tr("Rows"), self.rows), (tr("Columns"), self.cols), (tr("Values"), self.vals))):
            g.addWidget(QLabel(f"<b>{label}</b>"), 0 if i < 2 else 2, i % 2)
            g.addWidget(z, 1 if i < 2 else 3, i % 2)
        self.totals = QCheckBox(tr("Grand total row"))
        self.totals.setChecked(True)
        g.addWidget(self.totals, 3, 1, Qt.AlignTop)
        lv.addLayout(g)
        hint = QLabel(tr("Right-click a value to choose Sum, Count, Average, Min, Max…"))
        hint.setObjectName("FilterInfo")
        lv.addWidget(hint)
        split.addWidget(left)
        right = QWidget()
        rv = QVBoxLayout(right)
        self.status = QLabel()
        self.status.setObjectName("FilterInfo")
        self.status.setWordWrap(True)
        rv.addWidget(self.status)
        self.table = _preview_table()
        rv.addWidget(self.table, 1)
        self.chart = QCheckBox(tr("Also make a chart"))
        rv.addWidget(self.chart)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Create on a new sheet"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        rv.addWidget(bb)
        split.addWidget(right)
        split.setSizes([420, 620])
        root.addWidget(split)
        self.fields.itemDoubleClicked.connect(self._quick_add)
        for z in (self.rows, self.cols, self.vals):
            z.model().rowsInserted.connect(lambda *_: QTimer.singleShot(0, self._changed))
            z.model().rowsRemoved.connect(lambda *_: QTimer.singleShot(0, self._changed))
        self.vals.setContextMenuPolicy(Qt.CustomContextMenu)
        self.vals.customContextMenuRequested.connect(self._agg_menu)
        for z in (self.rows, self.cols, self.vals):
            z.itemDoubleClicked.connect(lambda it, z=z: z.takeItem(z.row(it)))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self._preview)

    def _quick_add(self, it):
        from engine import is_numeric
        c = it.data(Qt.UserRole)
        if is_numeric(self.doc.schema[c]):
            self._add_value(c, "Sum")
        else:
            n = QListWidgetItem(c)
            n.setData(Qt.UserRole, c)
            self.rows.addItem(n)

    def _add_value(self, c, how):
        n = QListWidgetItem(f"{tr(how)} – {c}")
        n.setData(Qt.UserRole, c)
        n.setData(Qt.UserRole + 1, how)
        self.vals.addItem(n)

    def _agg_menu(self, pos):
        it = self.vals.itemAt(pos)
        if not it:
            return
        m = QMenu(self)
        for how in A.AGGS:
            m.addAction(tr(how), lambda how=how: (it.setData(Qt.UserRole + 1, how),
                                                   it.setText(f"{tr(how)} – {it.data(Qt.UserRole)}"), self._changed()))
        m.exec(self.vals.mapToGlobal(pos))

    def _changed(self):
        from engine import is_numeric
        for i in range(self.vals.count()):           # dropped fields: choose a sensible aggregation
            it = self.vals.item(i)
            if not it.data(Qt.UserRole + 1):
                c = it.data(Qt.UserRole) or it.text()
                how = "Sum" if is_numeric(self.doc.schema.get(c, None)) else "Count"
                it.setData(Qt.UserRole, c)
                it.setData(Qt.UserRole + 1, how)
                it.setText(f"{tr(how)} – {c}")
        self._timer.start()

    def spec(self):
        vals = [(self.vals.item(i).data(Qt.UserRole), self.vals.item(i).data(Qt.UserRole + 1) or "Sum")
                for i in range(self.vals.count())]
        return self.rows.names(), self.cols.names(), vals, self.totals.isChecked()

    def _preview(self):
        rows, cols, vals, tot = self.spec()
        if not (rows or cols or vals):
            fill_preview(self.table, None)
            self.status.setText("")
            return
        self.status.setText(tr("Calculating…"))
        doc = self.doc
        _bg(lambda: A.pivot(doc, rows, cols, vals, tot),
            lambda df: (fill_preview(self.table, df), self.status.setText(tr(f"{df.height:,} rows · {df.width} columns"))),
            lambda m: self.status.setText(m))

    def sizeHint(self):
        return QSize(1040, 660)
