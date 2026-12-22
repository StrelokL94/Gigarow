"""The Applied steps panel (like Power Query's): the source and every recorded step of the current sheet.

Click a step to see the data at that point (a preview of the first rows), move, edit, rename or delete steps,
change the source, then Apply: the sheet is rebuilt from its source in the background, in one pass.
Also: query parameters, automatic refresh, and the generic field editor these use.
"""
from __future__ import annotations

import inspect
import json
import os
import time

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QSplitter, QTableWidget, QTableWidgetItem, QToolButton,
                               QVBoxLayout, QWidget)

import query
import recipes
from getdata import _preview_table, fill_preview
from i18n import tr
from tools_ui import _bg

PREVIEW_ROWS = 300


# ------------------------------------------------------------------ generic field editor
def _plain_list(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def _to_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list) and all(isinstance(x, str) for x in v) and _plain_list(", ".join(v)) == v:
        return ", ".join(v)
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    return "" if v is None else str(v)


def _from_text(text, like):
    t = text.strip()
    if isinstance(like, bool):
        return t.lower() in ("true", "yes", "1", "y")
    if isinstance(like, int) and not isinstance(like, bool):
        try:
            return int(t)                     # (exact for long numbers too)
        except ValueError:
            return int(float(t))
    if isinstance(like, float):
        return float(t)
    if isinstance(like, list) and all(isinstance(x, str) for x in like):
        if t.startswith("["):                 # names with a comma are shown as ["Last, First", "Age"]
            try:
                names = json.loads(t)
                if isinstance(names, list) and all(isinstance(x, str) for x in names):
                    return names
            except ValueError:
                pass
        return _plain_list(t)
    if isinstance(like, (list, dict)):
        return json.loads(t)
    if like is None:
        return None if t == "" else text
    return text


class FieldsDialog(QDialog):
    """Edit a few named values (the settings of a step, or of a source)."""

    def __init__(self, parent, title, fields, note=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(560, 120 + 34 * len(fields))
        f = QFormLayout(self)
        self.edits = []
        for label, value in fields:
            e = QLineEdit(_to_text(value))
            e.setMinimumWidth(380)
            f.addRow(tr(label) + ":", e)
            self.edits.append((e, value))
        if note:
            n = QLabel(note)
            n.setWordWrap(True)
            n.setObjectName("FilterInfo")
            f.addRow(n)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def values(self):
        return [_from_text(e.text(), like) for e, like in self.edits]


def step_fields(step):
    """[(label, value)] for the arguments of a recorded step, named after the method's parameters."""
    from engine import Document
    fn = getattr(Document, step["op"], None)
    names = []
    if fn is not None:
        try:
            names = [p for p in inspect.signature(inspect.unwrap(fn)).parameters if p != "self"]
        except (TypeError, ValueError):
            names = []
    args = list(step.get("args", []))
    out = [((names[i] if i < len(names) else f"value {i + 1}").replace("_", " ").capitalize(), a)
           for i, a in enumerate(args)]
    out += [(k.replace("_", " ").capitalize(), v) for k, v in (step.get("kwargs") or {}).items()]
    return out


def with_fields(step, values):
    n = len(step.get("args", []))
    new = dict(step)
    new["args"] = list(values[:n])
    new["kwargs"] = dict(zip((step.get("kwargs") or {}).keys(), values[n:]))
    return new


SOURCE_FIELDS = {"path": "File", "folder": "Folder", "url": "Address", "host": "Server", "port": "Port",
                 "database": "Database", "user": "User name", "query": "SQL query", "sheet": "Sheet",
                 "sheets": "Sheets", "conn": "Connection", "ftype": "File type", "table": "Table",
                 "incremental": "Only new rows (column)"}


def source_fields(spec):
    return [(SOURCE_FIELDS.get(k, k), k, v) for k, v in spec.items() if k in SOURCE_FIELDS]


# ------------------------------------------------------------------ parameters
class ParamsDialog(QDialog):
    """Query parameters: names you can use in sources as {Name} (a folder, a year, a server …)."""

    def __init__(self, parent, params):
        super().__init__(parent)
        self.setWindowTitle(tr("Query parameters"))
        self.resize(520, 360)
        v = QVBoxLayout(self)
        lab = QLabel(tr("Use a parameter in a source by writing its name in braces, e.g. a file "
                        "{Folder}\\sales_{Year}.csv. Change the value here and refresh: every query follows."))
        lab.setWordWrap(True)
        v.addWidget(lab)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("Name"), tr("Value")])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        for k, val in params.items():
            self._add(k, val)
        v.addWidget(self.table, 1)
        h = QHBoxLayout()
        add = QPushButton(tr("Add"))
        add.clicked.connect(lambda: self._add("", ""))
        rm = QPushButton(tr("Remove"))
        rm.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()) if self.table.currentRow() >= 0
                           else None)
        h.addWidget(add)
        h.addWidget(rm)
        h.addStretch(1)
        v.addLayout(h)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def _add(self, k, val):
        r = self.table.rowCount()
        self.table.insertRow(r)
        self.table.setItem(r, 0, QTableWidgetItem(str(k)))
        self.table.setItem(r, 1, QTableWidgetItem(str(val)))

    def params(self):
        out = {}
        for r in range(self.table.rowCount()):
            k = (self.table.item(r, 0).text() if self.table.item(r, 0) else "").strip()
            if k:
                out[k] = self.table.item(r, 1).text() if self.table.item(r, 1) else ""
        return out


# ------------------------------------------------------------------ the panel
class StepsPanel(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.sheet = None
        self.steps = []
        self.spec = None
        self.changed = False
        self._gen = 0
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        self.title = QLabel()
        self.title.setStyleSheet("font-weight: 600;")
        v.addWidget(self.title)
        split = QSplitter(Qt.Vertical)
        top = QWidget()
        tv = QVBoxLayout(top)
        tv.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.currentRowChanged.connect(self._selected)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit())
        tv.addWidget(self.list, 1)
        bar = QHBoxLayout()
        self.btns = {}
        for key, text, tip, fn in (("up", "▲", "Move the step up", lambda: self.move(-1)),
                                   ("down", "▼", "Move the step down", lambda: self.move(1)),
                                   ("edit", "✎", "Edit the step (or the source)", self.edit),
                                   ("rename", "Aa", "Give the step a name", self.rename),
                                   ("delete", "✕", "Delete the step", self.delete)):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tr(tip))
            b.clicked.connect(fn)
            bar.addWidget(b)
            self.btns[key] = b
        bar.addStretch(1)
        tv.addLayout(bar)
        h = QHBoxLayout()
        self.apply_btn = QPushButton(tr("Apply changes"))
        self.apply_btn.clicked.connect(self.apply)
        self.undo_btn = QPushButton(tr("Discard"))
        self.undo_btn.clicked.connect(self.load_sheet)
        h.addWidget(self.apply_btn)
        h.addWidget(self.undo_btn)
        tv.addLayout(h)
        self.auto_change = QCheckBox(tr("Refresh when the source changes"))
        self.auto_change.toggled.connect(self._auto)
        ah = QHBoxLayout()
        ah.addWidget(QLabel(tr("Refresh every")))
        self.auto_min = QSpinBox()
        self.auto_min.setRange(0, 1440)
        self.auto_min.setSuffix(tr(" min"))
        self.auto_min.setSpecialValueText(tr("never"))
        self.auto_min.valueChanged.connect(self._auto)
        ah.addWidget(self.auto_min)
        ah.addStretch(1)
        tv.addWidget(self.auto_change)
        tv.addLayout(ah)
        split.addWidget(top)
        bottom = QWidget()
        bv = QVBoxLayout(bottom)
        bv.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("FilterInfo")
        bv.addWidget(self.status)
        self.table = _preview_table()
        bv.addWidget(self.table, 1)
        split.addWidget(bottom)
        split.setSizes([300, 300])
        v.addWidget(split, 1)
        self._update_buttons()

    # ---- following the current sheet
    def load_sheet(self, *_):
        s = self.main.sheet()
        self.sheet = s
        self.changed = False
        self._gen += 1
        if not s:
            self.title.setText(tr("No sheet"))
            self.list.clear()
            self.steps, self.spec = [], None
            self._update_buttons()
            return
        self.steps = [dict(st) for st in getattr(s.doc, "recipe", []) or []]
        self.spec = query.spec_of(s.doc)
        self.title.setText(s.doc.title)
        ar = getattr(s.doc, "auto_refresh", None) or {}
        for w, val in ((self.auto_change, bool(ar.get("on_change"))), (self.auto_min, int(ar.get("minutes") or 0))):
            w.blockSignals(True)
            (w.setChecked if isinstance(w, QCheckBox) else w.setValue)(val)
            w.blockSignals(False)
        self._fill(len(self.steps))
        self.status.setText("" if self.spec else tr("This sheet has no source to rebuild it from (it was typed in, "
                                                    "pasted or opened from a project). The steps can still be "
                                                    "saved as a recipe."))

    def sync(self):
        """After a change in the sheet: show the new steps unless the user is editing them."""
        if not self.isVisible() or self.changed:
            return
        s = self.main.sheet()
        if s is not self.sheet or [dict(x) for x in getattr(s.doc, "recipe", []) or []] != self.steps \
                or query.spec_of(s.doc) != self.spec:
            self.load_sheet()

    def _fill(self, select):
        self.list.blockSignals(True)
        self.list.clear()
        src = QListWidgetItem("⛁  " + tr("Source") + ": " + query.describe_source(self.spec))
        self.list.addItem(src)
        for i, st in enumerate(self.steps, 1):
            label = st.get("label") or tr(recipes.describe(st))
            self.list.addItem(QListWidgetItem(f"{i}. {label}"))
        self.list.blockSignals(False)
        self.list.setCurrentRow(max(0, min(select, len(self.steps))))
        self._update_buttons()

    def _update_buttons(self):
        i = self.list.currentRow()
        has_src = self.spec is not None
        self.btns["up"].setEnabled(has_src and i > 1)
        self.btns["down"].setEnabled(has_src and 1 <= i < len(self.steps))
        self.btns["delete"].setEnabled(has_src and i >= 1)
        self.btns["rename"].setEnabled(i >= 1)
        self.btns["edit"].setEnabled(has_src and i >= 0)
        self.apply_btn.setEnabled(self.changed and has_src)
        self.undo_btn.setEnabled(self.changed)
        for w in (self.auto_change, self.auto_min):
            w.setEnabled(has_src)

    # ---- preview of the data at the selected step
    def _selected(self, row):
        self._update_buttons()
        if row < 0 or not self.spec or not self.isVisible():
            return
        self._gen += 1
        gen, spec, steps = self._gen, self.spec, [dict(x) for x in self.steps[:row]]
        if query.params_used(spec) - set(query.PARAMS):
            self.status.setText(tr("Parameters without a value: ") + ", ".join(sorted(query.params_used(spec) -
                                                                                   set(query.PARAMS))))
            return
        if spec.get("kind") in ("db", "odbc"):
            self.status.setText(tr("Database sources are not previewed here (they would ask for the password). "
                                   "Apply the changes to see the result."))
            fill_preview(self.table, None)
            return
        self.status.setText(tr("Reading a preview…"))
        t0 = time.time()

        def work():
            doc, skipped = query.preview(spec, steps, n=PREVIEW_ROWS)
            from bigtools import lazy_source
            return lazy_source(doc, view_only=True).head(PREVIEW_ROWS).collect(), skipped, doc.total_rows

        def done(res):
            if gen != self._gen:
                return
            df, skipped, n = res
            fill_preview(self.table, df, PREVIEW_ROWS)
            what = tr("the source") if row == 0 else tr(f"step {row}")
            msg = tr(f"Data after {what} – preview of the first {PREVIEW_ROWS} rows of the source "
                     f"({time.time() - t0:.1f} s). The full result comes with Apply / Refresh.")
            if skipped:
                msg += "\n" + tr("Does not fit: ") + "; ".join(f"{k}. {d} – {why}" for k, d, why in skipped)
            self.status.setText(msg)

        def fail(e):
            if gen == self._gen:
                self.status.setText(tr("Cannot preview: ") + str(e).split("\n")[0][:300])
                fill_preview(self.table, None)
        _bg(work, done, fail)

    # ---- editing
    def _mark(self, select):
        self.changed = True
        self._fill(select)

    def move(self, d):
        i = self.list.currentRow()
        j = i + d
        if i < 1 or not 1 <= j <= len(self.steps):
            return
        self.steps[i - 1], self.steps[j - 1] = self.steps[j - 1], self.steps[i - 1]
        self._mark(j)

    def delete(self):
        i = self.list.currentRow()
        if i < 1:
            return
        del self.steps[i - 1]
        self._mark(i - 1)

    def rename(self):
        i = self.list.currentRow()
        if i < 1:
            return
        st = self.steps[i - 1]
        d = FieldsDialog(self, tr("Name of the step"), [("Name", st.get("label") or recipes.describe(st))])
        if d.exec():
            name = str(d.values()[0]).strip()
            st["label"] = name if name and name != recipes.describe(st) else None
            if not st["label"]:
                st.pop("label")
            if self.spec:
                self._mark(i)
            else:                                    # names are kept even without a source
                self.sheet.doc.recipe[i - 1] = dict(st)
                self._fill(i)

    def edit(self):
        i = self.list.currentRow()
        if i < 0 or not self.spec:
            return
        if i == 0:
            return self.edit_source()
        st = self.steps[i - 1]
        fields = step_fields(st)
        if not fields:
            return self.main.statusBar().showMessage(tr("This step has nothing to change."), 4000)
        d = FieldsDialog(self, tr(recipes.describe(st)), fields,
                         tr("Lists of columns are written separated by commas."))
        if not d.exec():
            return
        try:
            self.steps[i - 1] = with_fields(st, d.values())
        except (ValueError, json.JSONDecodeError) as e:
            return self.main.error(f"That value does not fit: {e}")
        self._mark(i)

    def edit_source(self):
        fields = source_fields(self.spec)
        if not fields:
            return self.main.statusBar().showMessage(tr("This source has nothing to change here."), 4000)
        d = FieldsDialog(self, tr("Change source"), [(lab, v) for lab, _k, v in fields],
                         tr("You can use parameters, e.g. {Folder}\\file.csv (Data ▸ Parameters)."))
        if not d.exec():
            return
        spec = dict(self.spec)
        for (_lab, k, _v), val in zip(fields, d.values()):
            spec[k] = val
        self.spec = spec
        self._mark(0)

    def apply(self):
        s = self.sheet
        if not s or not self.spec or s is not self.main.sheet():
            return
        steps, spec = [dict(x) for x in self.steps], dict(self.spec)
        self.changed = False

        def then(doc):
            doc.query = spec if doc.query != spec else doc.query
            self.load_sheet()
        self.main.getdata.rebuild(s, steps, spec=spec, then=then)

    # ---- automatic refresh
    def _auto(self, *_):
        s = self.sheet
        if not s:
            return
        s.doc.auto_refresh = {"on_change": self.auto_change.isChecked(), "minutes": self.auto_min.value()}
        if not any(s.doc.auto_refresh.values()):
            s.doc.auto_refresh = None
        self.main.auto_refresh.update()


class AutoRefresh:
    """Refreshes sheets when their source file or folder changes, or every N minutes."""

    def __init__(self, main):
        self.main = main
        self.watcher = QFileSystemWatcher()
        self.watcher.fileChanged.connect(self._changed)
        self.watcher.directoryChanged.connect(self._changed)
        self.pending = {}                  # path -> time it changed (waiting until the file stops changing)
        self.last = {}                     # id(doc) -> time of the last automatic refresh
        self.timer = QTimer(main)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _sheets(self):
        m = self.main
        return [m.tabs.widget(i) for i in range(m.tabs.count())]

    @staticmethod
    def watch_path(doc):
        spec = query.spec_of(doc)
        if not spec:
            return None
        r = query.resolve(spec)
        p = r.get("folder") or r.get("path")
        return os.path.abspath(p) if p and os.path.exists(p) else None

    def update(self):
        want = set()
        for s in self._sheets():
            ar = getattr(s.doc, "auto_refresh", None) or {}
            if ar.get("on_change"):
                p = self.watch_path(s.doc)
                if p:
                    want.add(p)
        have = set(self.watcher.files()) | set(self.watcher.directories())
        if have - want:
            self.watcher.removePaths(list(have - want))
        if want - have:
            self.watcher.addPaths(list(want - have))

    def _changed(self, path):
        self.pending[os.path.abspath(path)] = time.time()
        if os.path.exists(path) and path not in self.watcher.files() and path not in self.watcher.directories():
            self.watcher.addPath(path)          # some programs replace the file: watch the new one

    def _due(self):
        now = time.time()
        out = []
        for s in self._sheets():
            ar = getattr(s.doc, "auto_refresh", None) or {}
            if not ar:
                continue
            p = self.watch_path(s.doc) if ar.get("on_change") else None
            changed = p is not None and p in self.pending and now - self.pending[p] > 3
            minutes = int(ar.get("minutes") or 0)
            timed = minutes > 0 and now - self.last.get(id(s.doc), now) >= minutes * 60
            self.last.setdefault(id(s.doc), now)
            if changed or timed:
                out.append((s, p))
        return out

    def _tick(self):
        m = self.main
        if m._busy:
            return
        for s, p in self._due():
            if p:
                self.pending.pop(p, None)
            if getattr(s.doc, "untracked", False):
                m.statusBar().showMessage(tr(f"The source of “{s.doc.title}” changed. It has cells changed by hand, "
                                             "so it was not refreshed automatically – use Data ▸ Refresh."), 10000)
                continue
            spec = query.spec_of(s.doc)
            if spec and spec.get("kind") in ("db", "odbc"):
                continue                       # would ask for the password: never on its own
            self.last[id(s.doc)] = time.time()

            def after(doc, old=s.doc):
                self.last[id(doc)] = time.time()
                self.update()
            m.getdata.refresh(s, then=after, quiet=True)
            return                             # one at a time


class PickSheetsDialog(QDialog):
    """Pick the open sheets to append (in the order they are ticked)."""

    def __init__(self, parent, titles, current=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Append sheets"))
        self.resize(420, 360)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Tick the sheets to stack, one below the other. Columns with the same name are "
                              "matched; the result can be refreshed when the sheets change.")))
        self.list = QListWidget()
        self._order = []
        for t in titles:
            it = QListWidgetItem(t)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if t == current else Qt.Unchecked)
            if t == current:
                self._order.append(t)
            self.list.addItem(it)
        self.list.itemChanged.connect(self._ticked)
        v.addWidget(self.list, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Append"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def _ticked(self, it):
        t = it.text()
        if it.checkState() == Qt.Checked and t not in self._order:
            self._order.append(t)
        elif it.checkState() != Qt.Checked and t in self._order:
            self._order.remove(t)

    def chosen(self):
        return list(self._order)


class MergeSheetDialog(QDialog):
    """Merge Queries: bring the columns of another open sheet, matched by a key column."""

    def __init__(self, parent, doc, others):
        from engine import JOIN_HOWS
        super().__init__(parent)
        self.others = others
        self.hows = JOIN_HOWS
        self.setWindowTitle(tr("Merge with another sheet"))
        self.resize(560, 220)
        f = QFormLayout(self)
        self.other = QComboBox()
        self.other.addItems([d.title for d in others])
        self.lkey = QComboBox()
        self.lkey.addItems(doc.columns)
        self.rkey = QComboBox()
        self.how = QComboBox()
        self.how.addItems([tr(k) for k in JOIN_HOWS])
        f.addRow(tr("Other sheet:"), self.other)
        f.addRow(tr("Key column in this sheet:"), self.lkey)
        f.addRow(tr("Key column in the other sheet:"), self.rkey)
        f.addRow(tr("Type:"), self.how)
        note = QLabel(tr("Saved as a step: Refresh and Refresh all merge again with the other sheet's current rows."))
        note.setWordWrap(True)
        note.setObjectName("FilterInfo")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Merge"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.other.currentIndexChanged.connect(self._keys)
        self._keys()

    def _keys(self, *_):
        cols = self.others[self.other.currentIndex()].columns
        self.rkey.clear()
        self.rkey.addItems(cols)
        if self.lkey.currentText() in cols:
            self.rkey.setCurrentText(self.lkey.currentText())

    def values(self):
        return (self.other.currentText(), self.lkey.currentText(), self.rkey.currentText(),
                list(self.hows.values())[self.how.currentIndex()])
