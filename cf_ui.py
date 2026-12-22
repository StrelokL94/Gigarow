"""Dialogs for conditional formatting: one rule, and the rules manager."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

import condfmt as C
from i18n import tr


def _swatch(style=None, colors=None):
    pm = QPixmap(36, 16)
    pm.fill(QColor(style.get("bg", "#ffffff")) if style else QColor("#ffffff"))
    if colors:
        from PySide6.QtGui import QLinearGradient, QPainter
        p = QPainter(pm)
        g = QLinearGradient(0, 0, 36, 0)
        for i, c in enumerate(colors):
            g.setColorAt(i / max(1, len(colors) - 1), QColor(c))
        p.fillRect(0, 0, 36, 16, g)
        p.end()
    elif style and style.get("fg"):
        from PySide6.QtGui import QPainter
        p = QPainter(pm)
        p.setPen(QColor(style["fg"]))
        p.drawText(pm.rect(), Qt.AlignCenter, "Abc")
        p.end()
    return QIcon(pm)


class RuleDialog(QDialog):
    def __init__(self, parent, doc, col, rule_type="gt", rule=None):
        super().__init__(parent)
        self.doc, self.col = doc, col
        self.setWindowTitle(tr("Conditional formatting"))
        self.resize(520, 260)
        f = QFormLayout(self)
        f.addRow(QLabel(tr("Column:") + f"  <b>{escape(str(col))}</b>"))
        self.type = QComboBox()
        for t, (label, *_r) in C.TYPES.items():
            self.type.addItem(tr(label), t)
        self.a, self.b = QLineEdit(), QLineEdit()
        self.and_lbl = QLabel(tr("and"))
        self.style = QComboBox()
        for label, st in C.PRESETS:
            self.style.addItem(_swatch(st), tr(label), st)
        self.scale = QComboBox()
        for label, cols in C.SCALES:
            self.scale.addItem(_swatch(colors=cols), tr(label), cols)
        self.bar = QComboBox()
        for label, c in C.BAR_COLORS:
            self.bar.addItem(_swatch({"bg": c}), tr(label), c)
        f.addRow(tr("Format cells where:"), self.type)
        h = QHBoxLayout()
        h.addWidget(self.a)
        h.addWidget(self.and_lbl)
        h.addWidget(self.b)
        self.val_row = QLabel(tr("Value:"))
        f.addRow(self.val_row, h)
        self.style_lbl, self.scale_lbl, self.bar_lbl = QLabel(tr("Format with:")), QLabel(tr("Colours:")), QLabel(tr("Bar colour:"))
        f.addRow(self.style_lbl, self.style)
        f.addRow(self.scale_lbl, self.scale)
        f.addRow(self.bar_lbl, self.bar)
        self.hint = QLabel()
        self.hint.setObjectName("FilterInfo")
        self.hint.setWordWrap(True)
        f.addRow(self.hint)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.type.currentIndexChanged.connect(self._sync)
        if rule:
            rule_type = rule["type"]
            self.a.setText(str(rule.get("a") or ""))
            self.b.setText(str(rule.get("b") or ""))
            for i in range(self.style.count()):
                if self.style.itemData(i) == rule.get("style"):
                    self.style.setCurrentIndex(i)
            for i in range(self.scale.count()):
                if self.scale.itemData(i) == rule.get("colors"):
                    self.scale.setCurrentIndex(i)
        self.type.setCurrentIndex(max(0, self.type.findData(rule_type)))
        if rule_type in ("top", "bottom") and not self.a.text():
            self.a.setText("10")
        if rule_type in ("toppct", "bottompct") and not self.a.text():
            self.a.setText("10")
        self._sync()

    def _sync(self, *_):
        t = self.type.currentData()
        _, na, nb, kind = C.TYPES[t]
        for w in (self.a, self.val_row):
            w.setVisible(na)
        self.b.setVisible(nb)
        self.and_lbl.setVisible(nb)
        for w in (self.style, self.style_lbl):
            w.setVisible(kind == "bool")
        for w in (self.scale, self.scale_lbl):
            w.setVisible(kind == "scale")
        for w in (self.bar, self.bar_lbl):
            w.setVisible(kind == "bar")
        self.hint.setText(tr({"formula": "A formula that is TRUE for the rows to format, e.g. =[Price]>AVERAGE([Price]) "
                                         "or =AND([Qty]>10, [City]=\"Madrid\").",
                              "top": "How many items, e.g. 10.", "toppct": "Percent of the rows, e.g. 10.",
                              "bottom": "How many items, e.g. 10.", "bottompct": "Percent of the rows, e.g. 10."}
                             .get(t, "")))
        self.hint.setVisible(bool(self.hint.text()))

    def rule(self) -> dict:
        t = self.type.currentData()
        kind = C.TYPES[t][3]
        r = {"col": self.col, "type": t, "a": self.a.text().strip() or None, "b": self.b.text().strip() or None}
        if kind == "bool":
            r["style"] = self.style.currentData()
        elif kind == "scale":
            r["colors"] = self.scale.currentData()
        else:
            r["colors"] = [self.bar.currentData()]
        return r


class ManagerDialog(QDialog):
    """All rules of the sheet: add, edit, delete, change priority (the first rule wins)."""

    def __init__(self, parent, doc, current_col=None):
        super().__init__(parent)
        self.doc = doc
        self.rules = [dict(r) for r in (getattr(doc, "cond_formats", None) or [])]
        self.current_col = current_col
        self.setWindowTitle(tr("Conditional formatting rules"))
        self.resize(600, 380)
        v = QVBoxLayout(self)
        self.list = QListWidget()
        v.addWidget(self.list, 1)
        h = QHBoxLayout()
        for text, fn in (("New rule…", self.new), ("Edit…", self.edit), ("Delete", self.delete), ("Move up", self.up),
                         ("Move down", self.down)):
            b = QPushButton(tr(text))
            b.clicked.connect(lambda _=False, fn=fn: fn())
            h.addWidget(b)
        h.addStretch(1)
        v.addLayout(h)
        note = QLabel(tr("When several rules format the same cell, the one higher in the list wins."))
        note.setObjectName("FilterInfo")
        v.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit())
        self.fill()

    def fill(self):
        self.list.clear()
        for r in self.rules:
            it = QListWidgetItem(_swatch(r.get("style"), r.get("colors") if C.TYPES[r["type"]][3] != "bool" else None),
                                 f"{r['col']}:  {tr(C.describe(r))}")
            self.list.addItem(it)

    def new(self):
        col = self.current_col or (self.doc.columns[0] if self.doc.columns else None)
        if col is None:
            return
        d = RuleDialog(self, self.doc, col)
        if d.exec():
            self.rules.append(d.rule())
            self.fill()

    def edit(self):
        i = self.list.currentRow()
        if i < 0:
            return
        d = RuleDialog(self, self.doc, self.rules[i]["col"], rule=self.rules[i])
        if d.exec():
            self.rules[i] = d.rule()
            self.fill()
            self.list.setCurrentRow(i)

    def delete(self):
        i = self.list.currentRow()
        if i >= 0:
            del self.rules[i]
            self.fill()

    def up(self):
        i = self.list.currentRow()
        if i > 0:
            self.rules[i - 1], self.rules[i] = self.rules[i], self.rules[i - 1]
            self.fill()
            self.list.setCurrentRow(i - 1)

    def down(self):
        i = self.list.currentRow()
        if 0 <= i < len(self.rules) - 1:
            self.rules[i + 1], self.rules[i] = self.rules[i], self.rules[i + 1]
            self.fill()
            self.list.setCurrentRow(i + 1)
