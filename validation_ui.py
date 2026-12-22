from __future__ import annotations

import polars as pl
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QVBoxLayout)

from i18n import tr

KINDS = [("any", "Any value"), ("list", "List (drop-down)"), ("whole", "Whole number"), ("decimal", "Number"),
         ("length", "Text length")]


class ValidationDialog(QDialog):
    def __init__(self, parent, doc, cols):
        super().__init__(parent)
        self.setWindowTitle(tr("Data validation"))
        self.doc, self.cols = doc, cols
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(tr("Columns: ") + ", ".join(cols)))
        form = QFormLayout()
        self.kind = QComboBox()
        for k, label in KINDS:
            self.kind.addItem(tr(label), k)
        form.addRow(tr("Allow:"), self.kind)
        self.items = QPlainTextEdit()
        self.items.setPlaceholderText(tr("One item per line (or separated by commas)"))
        self.items.setFixedHeight(110)
        form.addRow(tr("List items:"), self.items)
        self.fill_btn = QPushButton(tr("Use the distinct values of the first column"))
        self.fill_btn.clicked.connect(self.load_distinct)
        form.addRow("", self.fill_btn)
        self.lo = QLineEdit()
        self.hi = QLineEdit()
        form.addRow(tr("Minimum:"), self.lo)
        form.addRow(tr("Maximum / length:"), self.hi)
        lay.addLayout(form)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        rule = (getattr(doc, "validations", None) or {}).get(cols[0])
        if rule:
            self.kind.setCurrentIndex(max(0, self.kind.findData(rule["type"])))
            self.items.setPlainText("\n".join(rule.get("items", [])))
            self.lo.setText("" if rule.get("min") is None else f"{rule['min']:g}")
            self.hi.setText("" if rule.get("max") is None else f"{rule['max']:g}")
        self.kind.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self):
        k = self.kind.currentData()
        self.items.setEnabled(k == "list")
        self.fill_btn.setEnabled(k == "list")
        self.lo.setEnabled(k in ("whole", "decimal"))
        self.hi.setEnabled(k in ("whole", "decimal", "length"))

    def load_distinct(self):
        col = self.cols[0]
        try:
            lf = self.doc._source(overlay=False) if hasattr(self.doc, "_source") else self.doc.base.lazy()
            vals = lf.select(pl.col(col).cast(pl.String).drop_nulls().unique().sort().head(2001)).collect().to_series().to_list()
        except Exception:  # noqa: BLE001
            vals = []
        self.items.setPlainText("\n".join(v for v in vals[:2000] if v != ""))

    def rule(self):
        k = self.kind.currentData()
        if k == "any":
            return None
        if k == "list":
            raw = self.items.toPlainText().replace(",", "\n").splitlines()
            items = []
            for i in raw:
                i = i.strip()
                if i and i not in items:
                    items.append(i)
            if not items:
                raise ValueError(tr("Type at least one list item."))
            return {"type": "list", "items": items}

        def num(t):
            from formula import to_float
            return to_float(t) if t.strip() else None
        try:
            lo, hi = num(self.lo.text()), num(self.hi.text())
        except ValueError:
            raise ValueError(tr("Minimum and maximum must be numbers.")) from None
        if k == "length":
            if hi is None:
                raise ValueError(tr("Type the maximum length."))
            return {"type": "length", "max": int(hi)}
        return {"type": k, "min": lo, "max": hi}
