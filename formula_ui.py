"""Formula editing helpers shared by the formula bar and the in-cell editor:
function-name autocomplete, a syntax tip that follows the cursor, and the Insert Function dialog."""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QObject, QPoint, QStringListModel, Qt, QTimer
from PySide6.QtWidgets import (QCompleter, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QVBoxLayout)

import functions as F
from formula import column_ref
from i18n import tr

_TOKEN = re.compile(r"([A-Za-zÁÉÍÓÚÑáéíóúñ][A-Za-z0-9_.ÁÉÍÓÚÑáéíóúñ]*)$")
_OPENERS = set("=(+-*/^&,;<>:")


_NUMBER = re.compile(r"^[+-]?\s*(\d[\d.,\s]*|[.,]\d+)(e[+-]?\d+)?\s*%?$", re.I)


def formula_start(text: str) -> bool:
    """Typing mode: like Excel, an entry starting with =, + or - is a formula being written."""
    return bool(text) and text[0] in "=+-"


def close_parens(text: str) -> str:
    """Like Excel: a formula entered with open brackets gets the missing ')' added (=SUM(A1:A5 -> =SUM(A1:A5))."""
    if not isinstance(text, str) or not formula_start(text):
        return text
    depth, q, br = 0, False, 0
    for ch in text:
        if ch == '"':
            q = not q
        elif q:
            continue
        elif ch == "[":
            br += 1
        elif ch == "]":
            br = max(0, br - 1)
        elif not br and ch == "(":
            depth += 1
        elif not br and ch == ")":
            depth = max(0, depth - 1)
    return text + ")" * depth if depth and not q else text


def as_entry(text: str) -> str:
    """What is stored for a typed entry: '+A1*2' or '-B3' become '=+A1*2' / '=-B3' (Excel does the same);
    plain numbers like '-5' or '+34' stay numbers."""
    if isinstance(text, str):
        t = text.strip()
        if len(t) > 1 and t[0] in "+-" and not _NUMBER.match(t):
            return "=" + t
    return text


def formula_context(text: str, pos: int):
    """(function_name, argument_index) of the innermost unclosed call before pos, or None."""
    if not formula_start(text):
        return None
    stack = []
    i, s = 0, text[:pos]
    in_str = False
    while i < len(s):
        ch = s[i]
        if ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                m = _TOKEN.search(s[:i])
                stack.append([m.group(1).upper() if m else "", 0])
            elif ch == ")":
                if stack:
                    stack.pop()
            elif ch in ",;" and stack:
                stack[-1][1] += 1
        i += 1
    while stack:
        name, arg = stack.pop()
        if name:
            return name, arg
    return None


def can_insert_reference(text: str, pos: int) -> bool:
    """Excel 'point mode': a click on the sheet inserts a reference when the caret follows an operator."""
    if not formula_start(text):
        return False
    before = text[:pos].rstrip()
    return bool(before) and before[-1] in _OPENERS


def _split_args(syntax: str):
    m = re.match(r"([^(]*)\((.*)\)$", syntax)
    if not m:
        return syntax, []
    inner = m.group(2)
    sep = "; " if "; " in inner else ", "
    return m.group(1), inner.split(sep) if inner else []


def syntax_html(entry, arg_index: int) -> str:
    syn = F.syntax(entry)
    name, args = _split_args(syn)
    sep = ", "
    parts = []
    for i, a in enumerate(args):
        cur = i == arg_index or (i == len(args) - 1 and arg_index >= len(args) and "…" in a)
        parts.append(f"<b>{a}</b>" if cur else a)
    return f"<b>{name}</b>(" + sep.join(parts) + ")"


class _Tip(QLabel):
    def __init__(self):
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setObjectName("FormulaTip")
        self.setTextFormat(Qt.RichText)
        self.setMargin(6)


def _rank(names, prefix, contains=True, limit=40):
    """Names that start with the typed text first, then (optionally) those that contain it."""
    p = prefix.lower()
    starts = [n for n in names if n.lower().startswith(p)]
    inside = [n for n in names if contains and p and p in n.lower() and not n.lower().startswith(p)]
    return (starts + inside)[:limit]


_SHEET_PREFIX = re.compile(r"(?:'((?:[^']|'')+)'|([A-Za-z_À-ɏ][A-Za-z0-9_.À-ɏ]*))!$")


class FormulaAssist(QObject):
    """Attach to a QLineEdit: autocomplete of function names, column names and sheet names, and a live
    syntax tip. Type [ or the first letters of a column to see the column suggestions."""
    _tip = None
    # set once by the main window (so the cell editor, the formula bar and the Formula column window all share them)
    columns_fn = None        # () -> column names of the current sheet
    sheets_fn = None         # () -> names of the other open sheets
    sheet_cols_fn = None     # (sheet name) -> its column names

    def __init__(self, edit: QLineEdit):
        super().__init__(edit)
        self.edit = edit
        self.model = QStringListModel([])
        self._items: dict[str, tuple[str, str]] = {}      # shown text -> (text to insert, kind)
        self._start = 0
        self._bracket = False
        self.comp = QCompleter(self.model, edit)
        self.comp.setCaseSensitivity(Qt.CaseInsensitive)
        self.comp.setCompletionMode(QCompleter.PopupCompletion)
        self.comp.setMaxVisibleItems(10)
        self.comp.setWidget(edit)
        self.comp.activated.connect(self._insert)
        self.comp.popup().setObjectName("FunctionPopup")
        self.comp.popup().installEventFilter(self)
        edit.textEdited.connect(self._edited)
        edit.cursorPositionChanged.connect(lambda *_: QTimer.singleShot(0, self.update_tip))
        edit.editingFinished.connect(self.hide_tip)

    def eventFilter(self, obj, ev):
        """Tab accepts the highlighted suggestion (like Enter)."""
        if ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Tab and obj is self.comp.popup():
            idx = obj.currentIndex()
            if idx.isValid():
                shown = idx.data()
                obj.hide()
                self._insert(shown)
                return True
        return False

    @classmethod
    def tip(cls):
        if cls._tip is None:
            cls._tip = _Tip()
        return cls._tip

    def _columns(self):
        try:
            return list(self.columns_fn()) if self.columns_fn else []
        except Exception:  # noqa: BLE001
            return []

    def _candidates(self, s: str):
        """(start index in the text, bracket mode, [(shown, insert, kind)]) for the text before the cursor."""
        if s.count('"') % 2:
            return None
        ob, cb = s.rfind("["), s.rfind("]")
        if ob > cb:                                              # inside [ … ]: column names
            prefix = s[ob + 1:]
            cols = self._columns()
            m = _SHEET_PREFIX.search(s[:ob])
            if m and self.sheet_cols_fn:
                cols = list(self.sheet_cols_fn((m.group(1) or m.group(2)).replace("''", "'")) or [])
            return ob, True, [(column_ref(c), column_ref(c), "col") for c in _rank(cols, prefix)]
        m = _TOKEN.search(s)
        if not m:
            return None
        before = s[:m.start()]
        if not (len(s) == len(m.group(1)) + 1 or before[-1:] in _OPENERS or before[-1:] == " "):
            return None
        prefix = m.group(1)
        out = []
        pl_ = prefix.lower()
        for n in self.model_functions():
            if n.lower().startswith(pl_):
                out.append((n, n, "func"))
        for c in _rank(self._columns(), prefix, contains=len(prefix) >= 2, limit=14):
            out.append((column_ref(c), column_ref(c), "col"))
        try:
            sheets = list(self.sheets_fn()) if self.sheets_fn else []
        except Exception:  # noqa: BLE001
            sheets = []
        for n in _rank(sheets, prefix, contains=False, limit=4):
            q = n if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n) else "'" + n.replace("'", "''") + "'"
            out.append((q + "!", q + "!", "sheet"))
        return m.start(), False, out

    def model_functions(self):
        if not hasattr(self, "_funcs"):
            self._funcs = F.completion_names()
        return self._funcs

    def _edited(self, text):
        pos = self.edit.cursorPosition()
        if not formula_start(text):
            self.comp.popup().hide()
            self.hide_tip()
            return
        cand = self._candidates(text[:pos])
        items = cand[2] if cand else []
        only_exact = (len(items) == 1 and items[0][2] == "func" and cand
                      and items[0][0].upper() == text[cand[0]:pos].upper())
        if items and not only_exact:
            self._start, self._bracket = cand[0], cand[1]
            self._items = {shown: (ins, kind) for shown, ins, kind in items}
            self.model.setStringList([i[0] for i in items])
            self.comp.setCompletionPrefix("")
            r = self.edit.cursorRect()
            r.setWidth(280)
            r.translate(0, 4)
            self.comp.complete(r)
            self.comp.popup().setCurrentIndex(self.comp.completionModel().index(0, 0))
        else:
            self.comp.popup().hide()
        self.update_tip()

    def _insert(self, shown):
        ins, kind = self._items.get(shown, (shown, "func"))
        t, pos = self.edit.text(), self.edit.cursorPosition()
        start = self._start
        rest = t[pos:]
        if kind == "func":
            add = ins + ("" if rest.startswith("(") else "(")
        elif kind == "sheet":
            add = ins + ("" if rest.startswith("[") else "[")
        else:
            add = ins
            if self._bracket and rest.startswith("]"):
                rest = rest[1:]
        self.edit.setText(t[:start] + add + rest)
        self.edit.setCursorPosition(start + len(add))
        if kind == "sheet":
            self.edit.textEdited.emit(self.edit.text())       # go on with that sheet's columns
        else:
            self.comp.popup().hide()
        QTimer.singleShot(0, self.update_tip)

    def update_tip(self):
        if not self.edit.hasFocus() or not self.edit.isVisible():
            self.hide_tip()
            return
        ctx = formula_context(self.edit.text(), self.edit.cursorPosition())
        entry = F.describe(ctx[0]) if ctx else None
        if not entry:
            self.hide_tip()
            return
        tip = self.tip()
        tip.setText(syntax_html(entry, ctx[1]))
        tip.adjustSize()
        p = self.edit.mapToGlobal(QPoint(0, self.edit.height() + 2))
        if self.comp.popup().isVisible():
            p = self.edit.mapToGlobal(QPoint(0, -tip.height() - 2))
        tip.move(p)
        tip.show()
        tip.raise_()

    def hide_tip(self):
        if FormulaAssist._tip is not None:
            FormulaAssist._tip.hide()


class InsertFunctionDialog(QDialog):
    """Pick a function by category or search; shows syntax and a description."""

    def __init__(self, parent, current: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Insert function"))
        self.resize(560, 470)
        v = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search for a function (e.g. average, date, lookup)…"))
        self.search.setClearButtonEnabled(True)
        self.cat = QComboBox()
        self.cat.addItem(F.category_label("Most used"), "Most used")
        self.cat.addItem(F.category_label("All"), "All")
        for c in F.CATEGORIES:
            self.cat.addItem(F.category_label(c), c)
        h = QHBoxLayout()
        h.addWidget(self.search, 2)
        h.addWidget(QLabel(tr("Category:")))
        h.addWidget(self.cat, 1)
        v.addLayout(h)
        self.list = QListWidget()
        self.list.setObjectName("FunctionList")
        v.addWidget(self.list, 1)
        self.syn = QLabel()
        self.syn.setTextFormat(Qt.RichText)
        self.syn.setObjectName("FunctionSyntax")
        self.desc = QLabel()
        self.desc.setWordWrap(True)
        self.desc.setMinimumHeight(44)
        v.addWidget(self.syn)
        v.addWidget(self.desc)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Insert"))
        bb.button(QDialogButtonBox.Cancel).setText(tr("Cancel"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self.search.textChanged.connect(self.refill)
        self.cat.currentIndexChanged.connect(self.refill)
        self.list.currentItemChanged.connect(self.show_current)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        self.refill()
        if current and F.describe(current):
            self.cat.setCurrentIndex(1)
            for i in range(self.list.count()):
                if self.list.item(i).data(Qt.UserRole) == F.describe(current)["name"]:
                    self.list.setCurrentRow(i)
        self.search.setFocus()

    def refill(self):
        q = self.search.text().strip().lower()
        cat = self.cat.currentData()
        if q:
            names = [n for n, e in F.FUNCTIONS.items()
                     if q in n.lower() or q in F.description(e).lower()
                     or q in e["en"].lower()]
        elif cat == "Most used":
            names = F.MOST_USED
        elif cat == "All":
            names = sorted(F.FUNCTIONS, key=lambda n: F.display_name(F.FUNCTIONS[n]))
        else:
            names = sorted((n for n, e in F.FUNCTIONS.items() if e["category"] == cat),
                           key=lambda n: F.display_name(F.FUNCTIONS[n]))
        self.list.clear()
        for n in names:
            it = QListWidgetItem(F.display_name(F.FUNCTIONS[n]))
            it.setData(Qt.UserRole, n)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)
        else:
            self.show_current(None)

    def show_current(self, item, *_):
        if not item:
            self.syn.setText("")
            self.desc.setText(tr("No function matches."))
            return
        e = F.FUNCTIONS[item.data(Qt.UserRole)]
        self.syn.setText(syntax_html(e, -1))
        self.desc.setText(F.description(e))

    def chosen(self) -> str | None:
        it = self.list.currentItem()
        return F.display_name(F.FUNCTIONS[it.data(Qt.UserRole)]) if it else None
