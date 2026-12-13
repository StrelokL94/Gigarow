"""Dialogs for the big-data tools (split a file, group by date, name matching)."""
from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QPushButton, QSpinBox, QAbstractItemView)

import bigtools as B
from i18n import tr


def _bb(dlg, ok):
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(ok)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    return bb


class SplitDialog(QDialog):
    def __init__(self, parent, doc):
        super().__init__(parent)
        self.setWindowTitle(tr("Split into several files"))
        self.resize(520, 260)
        f = QFormLayout(self)
        self.mode = QComboBox()
        self.mode.addItems([tr("Every N rows"), tr("One file per value of a column")])
        self.rows = QSpinBox()
        self.rows.setRange(1, 2_000_000_000)
        self.rows.setValue(1_000_000)
        self.rows.setSingleStep(100_000)
        self.col = QComboBox()
        self.col.addItems(doc.columns)
        self.fmt = QComboBox()
        self.fmt.addItems(["CSV", "Parquet"])
        self.view = QCheckBox(tr("Only the rows that are shown (filtered)"))
        self.folder = QLineEdit()
        br = QPushButton(tr("Browse…"))
        br.clicked.connect(self._browse)
        h = QHBoxLayout()
        h.addWidget(self.folder)
        h.addWidget(br)
        f.addRow(tr("Split:"), self.mode)
        f.addRow(tr("Rows per file:"), self.rows)
        f.addRow(tr("Column:"), self.col)
        f.addRow(tr("File type:"), self.fmt)
        f.addRow(self.view)
        f.addRow(tr("Save in folder:"), h)
        f.addRow(_bb(self, tr("Split")))
        self.mode.currentIndexChanged.connect(self._mode)
        self._mode()

    def _mode(self, *_):
        by_col = self.mode.currentIndex() == 1
        self.rows.setEnabled(not by_col)
        self.col.setEnabled(by_col)

    def _browse(self):
        p = QFileDialog.getExistingDirectory(self, tr("Save in folder:"))
        if p:
            self.folder.setText(p)

    def values(self):
        return {"by_column": self.mode.currentIndex() == 1, "rows": self.rows.value(), "column": self.col.currentText(),
                "fmt": self.fmt.currentText().lower(), "view_only": self.view.isChecked(), "folder": self.folder.text()}


class PeriodDialog(QDialog):
    def __init__(self, parent, doc):
        super().__init__(parent)
        self.setWindowTitle(tr("Group by date (day, week, month…)"))
        self.resize(480, 420)
        f = QFormLayout(self)
        self.date = QComboBox()
        self.date.addItems(doc.columns)
        cur = getattr(parent, "current_col", lambda: None)()
        if cur in doc.columns:
            self.date.setCurrentText(cur)
        self.period = QComboBox()
        self.period.addItems(list(B.PERIODS))
        self.period.setCurrentText("Month")
        self.how = QComboBox()
        self.how.addItems([tr("sum"), tr("mean"), tr("count"), tr("min"), tr("max")])
        self.cols = QListWidget()
        self.cols.setSelectionMode(QAbstractItemView.MultiSelection)
        self.cols.addItems(doc.columns)
        self.fill = QCheckBox(tr("Also show periods that have no rows"))
        self.view = QCheckBox(tr("Only the rows that are shown (filtered)"))
        f.addRow(tr("Date column:"), self.date)
        f.addRow(tr("Group by:"), self.period)
        f.addRow(tr("Calculate:"), self.how)
        f.addRow(QLabel(tr("Of these columns:")))
        f.addRow(self.cols)
        f.addRow(self.fill)
        f.addRow(self.view)
        f.addRow(_bb(self, tr("Group")))

    def values(self):
        how = ("sum", "mean", "count", "min", "max")[self.how.currentIndex()]
        return (self.date.currentText(), self.period.currentText(), [(i.text(), how) for i in self.cols.selectedItems()],
                self.fill.isChecked(), self.view.isChecked())


class MatchDialog(QDialog):
    """Match the names of this sheet to another sheet, ignoring Ltd / GmbH / accents / case; or list look-alikes."""
    def __init__(self, parent, sheets, current):
        super().__init__(parent)
        self.sheets = sheets
        self.setWindowTitle(tr("Match company or person names"))
        self.resize(520, 420)
        f = QFormLayout(self)
        self.a, self.b = QComboBox(), QComboBox()
        for s in sheets:
            self.a.addItem(s.doc.title)
            self.b.addItem(s.doc.title)
        if current in sheets:
            self.a.setCurrentIndex(sheets.index(current))
        self.b.setCurrentIndex(1 if len(sheets) > 1 and self.a.currentIndex() == 0 else self.a.currentIndex())
        self.acol, self.bcol = QComboBox(), QComboBox()
        self.ret = QListWidget()
        self.ret.setSelectionMode(QAbstractItemView.MultiSelection)
        self.typo = QCheckBox(tr("Also match small typos (slower)"))
        self.same = QCheckBox(tr("Only list names written in several ways inside the first sheet"))
        f.addRow(tr("Sheet with the names:"), self.a)
        f.addRow(tr("Name column:"), self.acol)
        f.addRow(tr("Sheet to look them up in:"), self.b)
        f.addRow(tr("Name column there:"), self.bcol)
        f.addRow(QLabel(tr("Columns to bring back from there:")))
        f.addRow(self.ret)
        f.addRow(self.typo)
        f.addRow(self.same)
        f.addRow(_bb(self, tr("Match")))
        self.a.currentIndexChanged.connect(self._fill)
        self.b.currentIndexChanged.connect(self._fill)
        self.same.toggled.connect(lambda on: [w.setEnabled(not on) for w in (self.b, self.bcol, self.ret, self.typo)])
        self._fill()

    def _fill(self, *_):
        da, db = self.sheets[self.a.currentIndex()].doc, self.sheets[self.b.currentIndex()].doc
        self.acol.clear()
        self.acol.addItems(da.columns)
        self.bcol.clear()
        self.bcol.addItems(db.columns)
        self.ret.clear()
        self.ret.addItems(db.columns)

    def values(self):
        return (self.sheets[self.a.currentIndex()].doc, self.acol.currentText(), self.sheets[self.b.currentIndex()].doc,
                self.bcol.currentText(), [i.text() for i in self.ret.selectedItems()], self.typo.isChecked(),
                self.same.isChecked())
