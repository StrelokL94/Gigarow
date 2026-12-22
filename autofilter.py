"""Excel-style AutoFilter: a ▾ button on every column header opens a menu with sorting, value check boxes,
search, and Text / Number / Date filters. Column filters combine with AND, like Excel.

The state lives in doc.col_filters  {column: spec}; the document's filter formula is built from it, so it
works the same for in-memory and large-file documents and is recorded in recipes.

spec = {"kind": "values", "mode": "include"|"exclude", "values": [text keys], "blanks": bool}
     | {"kind": "custom", "cond": "<formula without =>", "label": "…"}
"""
from __future__ import annotations

import datetime as _dt
import itertools
import re
from html import escape

import polars as pl
from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPushButton,
                               QRadioButton, QSizePolicy, QSpinBox, QToolButton, QVBoxLayout)

from engine import fmt_value, is_numeric
from formula import column_ref, to_float
from i18n import tr

HIDDEN = "__hidden_rows__"     # rows hidden with Ctrl+9
EXTRA = "__other__"          # a filter that did not come from the column menus (Advanced filter, recipe)
LIMIT = 10_000


# ------------------------------------------------------------------ formulas
def q(text) -> str:
    return '"' + str(text).replace('"', '""') + '"'


def ref(col) -> str:
    return column_ref(col)


def kind_of(dtype) -> str:
    s = str(dtype)
    if is_numeric(dtype):
        return "number"
    if s.startswith(("Date", "Datetime")):
        return "date"
    return "text"


def condition_for(col, spec) -> str | None:
    if spec.get("kind") == "custom":
        return spec["cond"]
    vals = spec.get("values", [])
    r = ref(col)
    inl = f"INLIST({r}, {', '.join(q(v) for v in vals)})" if vals else None
    if spec.get("mode", "include") == "include":
        parts = [p for p in (inl, f"ISBLANK({r})" if spec.get("blanks") else None) if p]
        if not parts:
            return "FALSE"
        return parts[0] if len(parts) == 1 else f"OR({', '.join(parts)})"
    # exclude listed values; blanks True = blanks are shown
    if spec.get("blanks", True):
        return f"OR(ISBLANK({r}), NOT({inl}))" if inl else None
    return f"AND(NOT(ISBLANK({r})), NOT({inl}))" if inl else f"NOT(ISBLANK({r}))"


def compose(col_filters: dict, columns) -> str:
    parts = []
    for c, spec in col_filters.items():
        if c in (EXTRA, HIDDEN):
            parts.append(spec["cond"])
        elif c in columns:
            cond = condition_for(c, spec)
            if cond:
                parts.append(cond)
    if not parts:
        return ""
    return "=" + (parts[0] if len(parts) == 1 else f"AND({', '.join(parts)})")


def filters_of(doc) -> dict:
    """The document's column filters; a filter set some other way is kept as an extra condition."""
    cf = getattr(doc, "col_filters", None)
    if cf is None:
        cf = {}
    cf = {c: s for c, s in cf.items() if c in (EXTRA, HIDDEN) or c in doc.columns}
    current = (doc.filter_text or "").strip()
    if current and compose(cf, doc.columns) != current:
        cf = {EXTRA: {"kind": "custom", "cond": current.lstrip("="), "label": "Advanced"}}
    if not current:
        cf = {}
    doc.hidden_rows = hidden_ids(cf[HIDDEN]["cond"]) if HIDDEN in cf else set()     # (also after opening a project)
    doc.col_filters = cf
    return cf


def hidden_ids(cond: str) -> set:
    """The row ids a hidden_condition() hides."""
    out = set()
    for one, lo, hi in re.findall(r"ROW\(\)=(\d+)|ROW\(\)>=(\d+), ROW\(\)<=(\d+)", cond or ""):
        out.update([int(one) - 1] if one else range(int(lo) - 1, int(hi)))
    return out


def move_hidden(doc, rm):
    """Rows were inserted or deleted (rm: cellrefs.RowMap): the hidden rows stay the same rows."""
    cf = getattr(doc, "col_filters", None) or {}
    if HIDDEN not in cf or compose(cf, doc.columns) != (doc.filter_text or "").strip():
        return
    ids = {n for n in map(rm.new, hidden_ids(cf[HIDDEN]["cond"])) if n is not None}
    try:
        cond = hidden_condition(ids)
    except ValueError:                   # (too many separate ranges: more than could be hidden by hand)
        return
    cf = dict(cf)
    if cond:
        cf[HIDDEN] = dict(cf[HIDDEN], cond=cond)
    else:
        del cf[HIDDEN]
    doc.col_filters, doc.hidden_rows = cf, ids
    doc.filter_text = compose(cf, doc.columns) or None


def hidden_condition(rids) -> str | None:
    """A filter condition that hides the rows with these ids (ROW() is id + 1); consecutive ids become one range."""
    ids = sorted(set(int(r) for r in rids))
    if not ids:
        return None
    runs, a, b = [], ids[0], ids[0]
    for x in ids[1:]:
        if x == b + 1:
            b = x
        else:
            runs.append((a, b))
            a = b = x
    runs.append((a, b))
    if len(runs) > 3000:
        raise ValueError("Too many separate hidden rows. Hide fewer scattered rows, or use a filter instead.")
    parts = [f"ROW()={x + 1}" if x == y else f"AND(ROW()>={x + 1}, ROW()<={y + 1})" for x, y in runs]
    return "NOT(" + (parts[0] if len(parts) == 1 else f"OR({', '.join(parts)})") + ")"


# ------------------------------------------------------------------ data
def _base_lazy(doc):
    if getattr(doc, "large", False):
        return doc._plan(overlay=True)
    doc.commit()
    return doc.base.lazy()


def _collect(doc, lf):
    fn = getattr(doc, "_collect", None)
    return fn(lf) if fn else lf.collect()


_VALUES_CACHE: dict = {}          # (document state, column, filters, search) -> answer; opened again = instant


_TOKENS = itertools.count()


def _state_key(doc):
    if getattr(doc, "_filter_token", None) is None:          # (id() is used again after a sheet is closed)
        doc._filter_token = next(_TOKENS)
    return (doc._filter_token, getattr(doc, "version", 0), getattr(doc, "cache", None), len(getattr(doc, "overlay", ()) or ()),
            len(getattr(doc, "steps", ()) or ()), getattr(doc, "stale_formulas", False),
            getattr(getattr(doc, "base", None), "height", None))


def column_values(doc, col, where: str = "", search: str = "", limit: int = LIMIT) -> dict:
    """Distinct values of col among the rows that pass `where` (the other columns' filters).
    The answer is remembered until the data changes, so opening the same drop-down again is instant."""
    key = (_state_key(doc), col, where, search, limit)
    hit = _VALUES_CACHE.get(key)
    if hit is not None:
        _VALUES_CACHE[key] = _VALUES_CACHE.pop(key)          # most recently used goes last
        return {"values": list(hit["values"]), "blanks": hit["blanks"], "truncated": hit["truncated"]}
    out = _column_values(doc, col, where, search, limit)
    _VALUES_CACHE[key] = out
    while len(_VALUES_CACHE) > 48:
        _VALUES_CACHE.pop(next(iter(_VALUES_CACHE)))
    return out


def _column_values(doc, col, where, search, limit) -> dict:
    lf = _base_lazy(doc)
    if where:
        expr, _ = doc.compile(where)
        lf = lf.filter(expr.fill_null(False))
    key = pl.col(col)
    s = key.cast(pl.String)
    blank = key.is_null() | (s == "")
    blanks = int(_collect(doc, lf.select(blank.sum())).item() or 0) if not search else 0
    vals = lf.filter(~blank)
    if search:
        vals = vals.filter(s.str.to_lowercase().str.contains(search.lower(), literal=True))
    g = vals.group_by(col).agg(pl.len().alias("\x00n")).sort(col).head(limit + 1)
    df = _collect(doc, g.with_columns(pl.col(col).cast(pl.String).alias("\x00k")))
    truncated = df.height > limit
    df = df.head(limit)
    out = [(k, fmt_value(v), int(n)) for v, n, k in zip(df.get_column(col).to_list(),
                                                          df.get_column("\x00n").to_list(),
                                                          df.get_column("\x00k").to_list())]
    return {"values": out, "blanks": blanks, "truncated": truncated}


def others_where(doc, col) -> str:
    cf = filters_of(doc)
    return compose({c: s for c, s in cf.items() if c != col}, doc.columns)


# ------------------------------------------------------------------ background loading
class _Sig(QObject):
    done = Signal(object)
    fail = Signal(str)


class _Run(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn, self.sig = fn, _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn())
        except Exception as e:  # noqa: BLE001
            self.sig.fail.emit(str(e).split("\n\nThis error occurred")[0][:400])


# ------------------------------------------------------------------ the dropdown
class FilterPopup(QFrame):
    """The menu that opens from a column header's ▾ button."""

    def __init__(self, main, sheet, col_index):
        super().__init__(main, Qt.Popup)
        self.setObjectName("FilterPopup")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.main, self.sheet = main, sheet
        self.doc = sheet.doc
        self.col = self.doc.columns[col_index]
        self.kind = kind_of(self.doc.schema[self.col])
        self.cf = filters_of(self.doc)
        self.spec = self.cf.get(self.col)
        self._jobs = set()
        self.data = None
        self.setMinimumWidth(310)
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(2)
        from ui_kit import icon
        asc, desc = {"number": ("Sort Smallest to Largest", "Sort Largest to Smallest"),
                     "date": ("Sort Oldest to Newest", "Sort Newest to Oldest")}.get(
            self.kind, ("Sort A to Z", "Sort Z to A"))
        for text, ic, d in ((asc, "arrow-up-a-z", False), (desc, "arrow-down-z-a", True)):
            b = self._row(tr(text), icon(ic, 16))
            b.clicked.connect(lambda _=False, d=d: self._sort(d))
            v.addWidget(b)
        v.addWidget(self._sep())
        self.clear_btn = self._row(tr("Clear filter from") + f" “{self.col}”", icon("funnel-x", 16))
        self.clear_btn.setEnabled(self.spec is not None)
        self.clear_btn.clicked.connect(self._clear)
        v.addWidget(self.clear_btn)
        label = {"number": "Number filters", "date": "Date filters"}.get(self.kind, "Text filters")
        self.list_btn = self._row(tr("Filter by a list of values…"), icon("list-filter", 16))
        self.list_btn.clicked.connect(self._by_list)
        if self.spec and self.spec.get("kind") == "custom" and self.spec.get("label", "").startswith("List"):
            self.list_btn.setText(tr("Filter by a list of values…") + "  ✓")
        v.addWidget(self.list_btn)
        self.cond_btn = self._row(tr(label), icon("funnel", 16))
        self.cond_btn.setMenu(self._cond_menu())
        if self.spec and self.spec.get("kind") == "custom":
            self.cond_btn.setText(tr(label) + "  ✓")
        v.addWidget(self.cond_btn)
        v.addWidget(self._sep())
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search"))
        self.search.setClearButtonEnabled(True)
        v.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("FilterList")
        self.list.setMinimumHeight(230)
        self.list.setUniformItemSizes(True)
        v.addWidget(self.list, 1)
        self.info = QLabel(tr("Loading values…"))
        self.info.setObjectName("FilterInfo")
        self.info.setWordWrap(True)
        v.addWidget(self.info)
        bb = QHBoxLayout()
        bb.addStretch(1)
        self.ok = QPushButton(tr("OK"))
        self.ok.setDefault(True)
        self.ok.setEnabled(False)
        cancel = QPushButton(tr("Cancel"))
        bb.addWidget(self.ok)
        bb.addWidget(cancel)
        v.addLayout(bb)
        self.ok.clicked.connect(self._apply)
        cancel.clicked.connect(self.close)
        self.list.itemChanged.connect(self._item_changed)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._search_now)
        self.search.textChanged.connect(lambda *_: self._timer.start())
        self._updating = False
        self.searched = ""
        self._before = None
        self.blank_item = None
        self._load()

    # ---- widgets
    def _row(self, text, ic):
        b = QToolButton()
        b.setText(text)
        b.setIcon(ic)
        b.setIconSize(QSize(16, 16))
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setAutoRaise(True)
        b.setPopupMode(QToolButton.InstantPopup)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        b.setObjectName("FilterRow")
        return b

    def _sep(self):
        f = QFrame()
        f.setFrameShape(QFrame.HLine)
        f.setObjectName("FilterSep")
        return f

    def _cond_menu(self):
        m = QMenu(self)
        if self.kind == "number":
            ops = ["equals", "does not equal", "is greater than", "is greater than or equal to", "is less than",
                   "is less than or equal to", "between"]
        elif self.kind == "date":
            ops = ["equals", "is before", "is after", "between"]
        else:
            ops = ["equals", "does not equal", "begins with", "ends with", "contains", "does not contain"]
        for op in ops:
            m.addAction(tr(op.capitalize() + "…"), lambda op=op: self._custom(op))
        m.addSeparator()
        if self.kind == "number":
            m.addAction(tr("Top 10…"), self._top10)
            m.addAction(tr("Above average"), lambda: self._set_custom(f"{ref(self.col)}>AVERAGE({ref(self.col)})",
                                                                      "Above average"))
            m.addAction(tr("Below average"), lambda: self._set_custom(f"{ref(self.col)}<AVERAGE({ref(self.col)})",
                                                                      "Below average"))
        elif self.kind == "date":
            r = ref(self.col)
            today = _dt.date.today()
            for label, cond in date_presets(r, today):
                m.addAction(tr(label), lambda c=cond, lb=label: self._set_custom(c, lb))
        m.addSeparator()
        m.addAction(tr("Custom filter…"), lambda: self._custom(None))
        return m

    # ---- loading values
    def _load(self, search=""):
        doc, col = self.doc, self.col
        where_others = others_where(doc, col)
        own = condition_for(col, self.spec) if self.spec else None
        where_all = compose({c: s for c, s in self.cf.items()}, doc.columns) if own else ""

        def work():
            res = column_values(doc, col, where_others, search)
            if own:
                vis = column_values(doc, col, where_all, search)
                res["visible"] = {k for k, _, _ in vis["values"]}
                res["visible_blanks"] = vis["blanks"] > 0
            return res
        job = _Run(work)
        self._jobs.add(job)
        def done(r):
            self._jobs.discard(job)
            if self._alive():                # the menu may have been closed while the values were loading
                self._fill(r, search)

        def failed(m):
            self._jobs.discard(job)
            if self._alive():
                self.info.setText(tr("Could not read the values: ") + m)
        job.sig.done.connect(done)
        job.sig.fail.connect(failed)
        QThreadPool.globalInstance().start(job)

    def _alive(self) -> bool:
        from shiboken6 import isValid
        return isValid(self) and isValid(self.list) and isValid(self.info)

    def _fill(self, res, search):
        self.data = res
        self.searched = search
        self._updating = True
        self.list.clear()
        visible = res.get("visible")
        self.all_item = QListWidgetItem(tr("(Select all)"))
        self.all_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
        self.list.addItem(self.all_item)
        for k, disp, n in res["values"]:
            it = QListWidgetItem(disp if disp != "" else k)
            it.setData(Qt.UserRole, k)
            it.setToolTip(f"{n:,} " + tr("rows"))
            it.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            checked = (k in visible) if visible is not None and not search else True
            it.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.list.addItem(it)
        self.blank_item = None
        if res["blanks"] and not search:
            self.blank_item = QListWidgetItem(tr("(Blanks)"))
            self.blank_item.setData(Qt.UserRole, None)
            self.blank_item.setToolTip(f"{res['blanks']:,} " + tr("rows"))
            self.blank_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            b = res.get("visible_blanks", True) if visible is not None else True
            self.blank_item.setCheckState(Qt.Checked if b else Qt.Unchecked)
            self.list.addItem(self.blank_item)
        self._updating = False
        self._sync_all()
        n = len(res["values"])
        if res["truncated"]:
            self.info.setText(tr(f"Showing the first {n:,} values. Type in Search to find others."))
        elif search:
            self.info.setText(tr(f"{n:,} matching values. OK shows only the ticked ones."))
        else:
            self.info.setText("")
        self.info.setVisible(bool(self.info.text()))
        self.ok.setEnabled(True)

    def _search_now(self):
        t = self.search.text().strip()
        if self.data and not self.data["truncated"] and not self.searched:
            self._updating = True
            low = t.lower()
            if t and self._before is None:                   # the ticks come back when the search is emptied
                self._before = [self.list.item(i).checkState() for i in range(self.list.count())]
            for i in range(1, self.list.count()):
                it = self.list.item(i)
                match = not low or low in it.text().lower()
                it.setHidden(not match)
                if t:
                    it.setCheckState(Qt.Checked if match else Qt.Unchecked)
                elif self._before:
                    it.setCheckState(self._before[i])
            if not t:
                self._before = None
            self._updating = False
            self._sync_all()
            self.search_active = bool(t)
            return
        self.info.setText(tr("Searching…"))
        self.info.show()
        self._load(t)

    # ---- check boxes
    def _item_changed(self, it):
        if self._updating:
            return
        self._updating = True
        if it is self.all_item:
            st = it.checkState()
            for i in range(1, self.list.count()):
                if not self.list.item(i).isHidden():
                    self.list.item(i).setCheckState(Qt.Checked if st == Qt.Checked else Qt.Unchecked)
        self._updating = False
        self._sync_all()

    def _sync_all(self):
        items = [self.list.item(i) for i in range(1, self.list.count()) if not self.list.item(i).isHidden()]
        n = sum(1 for i in items if i.checkState() == Qt.Checked)
        self._updating = True
        self.all_item.setCheckState(Qt.Checked if n == len(items) and items else
                                    Qt.Unchecked if n == 0 else Qt.PartiallyChecked)
        self._updating = False
        self.ok.setEnabled(n > 0 or not items)

    # ---- actions
    def _sort(self, desc):
        self.close()
        self.main.sort_by(self.sheet, self.col, desc)

    def _clear(self):
        self.close()
        cf = dict(self.cf)
        cf.pop(self.col, None)
        self.main.apply_col_filters(self.sheet, cf)

    def _apply(self):
        if not self.data:
            return
        search = bool(self.search.text().strip())
        items = [self.list.item(i) for i in range(1, self.list.count())]
        if self.blank_item is not None:
            items = [i for i in items if i is not self.blank_item]
        if search:
            items = [i for i in items if not i.isHidden()]
        checked = [i.data(Qt.UserRole) for i in items if i.checkState() == Qt.Checked]
        unchecked = [i.data(Qt.UserRole) for i in items if i.checkState() != Qt.Checked]
        blanks_on = self.blank_item is None or self.blank_item.checkState() == Qt.Checked
        cf = dict(self.cf)
        if search:
            spec = {"kind": "values", "mode": "include", "values": checked, "blanks": False}
        elif not unchecked and blanks_on:
            spec = None
        elif self.data["truncated"] or len(unchecked) < len(checked):
            spec = {"kind": "values", "mode": "exclude", "values": unchecked, "blanks": blanks_on}
        else:
            spec = {"kind": "values", "mode": "include", "values": checked, "blanks": blanks_on and self.data["blanks"] > 0}
        if spec is None:
            cf.pop(self.col, None)
        else:
            cf[self.col] = spec
        self.close()
        self.main.apply_col_filters(self.sheet, cf)

    def _by_list(self):
        main, sheet, col = self.main, self.sheet, self.col
        cf = dict(self.cf)
        self.close()
        d = ListFilterDialog(main, col)
        if d.exec():
            vals, blanks = d.values()
            if not vals and not blanks:
                return
            r = ref(col)
            parts = []
            if vals:
                parts.append(f"INLISTI({r}, {', '.join(q(v) for v in vals)})")
            if blanks:
                parts.append(f"ISBLANK({r})")
            cond = parts[0] if len(parts) == 1 else f"OR({', '.join(parts)})"
            cf[col] = {"kind": "custom", "cond": cond, "label": f"List ({len(vals) + (1 if blanks else 0):,} values)"}
            main.apply_col_filters(sheet, cf)

    def _set_custom(self, cond, label):
        cf = dict(self.cf)
        cf[self.col] = {"kind": "custom", "cond": cond, "label": label}
        self.close()
        self.main.apply_col_filters(self.sheet, cf)

    def _custom(self, op):
        main, sheet, col, kind = self.main, self.sheet, self.col, self.kind
        cf = dict(self.cf)
        values = [d for _, d, _ in (self.data or {}).get("values", [])[:500]]
        self.close()
        d = CustomFilterDialog(main, col, kind, op, values)
        if d.exec():
            cond, label = d.condition()
            if cond:
                cf[col] = {"kind": "custom", "cond": cond, "label": label}
                main.apply_col_filters(sheet, cf)

    def _top10(self):
        main, sheet, col = self.main, self.sheet, self.col
        cf = dict(self.cf)
        doc = self.doc
        self.close()
        d = Top10Dialog(main)
        if not d.exec():
            return
        top, n, pct = d.values()
        lf = _base_lazy(doc).select(col).filter(pl.col(col).cast(pl.Float64, strict=False).is_finite())
        total = _collect(doc, lf.select(pl.len())).item()
        k = max(1, int(total * n / 100)) if pct else n
        srt = lf.sort(col, descending=top).head(k)
        edge = _collect(doc, srt.select(pl.col(col).last())).item()
        if edge is None:
            return
        op = ">=" if top else "<="
        label = f"{'Top' if top else 'Bottom'} {n}{'%' if pct else ''}"
        cf[col] = {"kind": "custom", "cond": f"{ref(col)}{op}{fmt_num(edge)}", "label": label}
        main.apply_col_filters(sheet, cf)


def fmt_num(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return repr(v) if isinstance(v, float) else str(v)


def date_presets(r, today):
    def dv(d):
        return f'DATEVALUE("{d.isoformat()}")'
    tomorrow = today + _dt.timedelta(days=1)
    yesterday = today - _dt.timedelta(days=1)
    week0 = today - _dt.timedelta(days=today.weekday())
    m0 = today.replace(day=1)
    pm0 = (m0 - _dt.timedelta(days=1)).replace(day=1)
    nm0 = (m0 + _dt.timedelta(days=32)).replace(day=1)
    y0 = today.replace(month=1, day=1)
    return [
        ("Today", f"AND({r}>={dv(today)}, {r}<{dv(tomorrow)})"),
        ("Yesterday", f"AND({r}>={dv(yesterday)}, {r}<{dv(today)})"),
        ("This week", f"AND({r}>={dv(week0)}, {r}<{dv(week0 + _dt.timedelta(days=7))})"),
        ("This month", f"AND({r}>={dv(m0)}, {r}<{dv(nm0)})"),
        ("Last month", f"AND({r}>={dv(pm0)}, {r}<{dv(m0)})"),
        ("This year", f"AND({r}>={dv(y0)}, {r}<{dv(y0.replace(year=y0.year + 1))})"),
        ("Last year", f"AND({r}>={dv(y0.replace(year=y0.year - 1))}, {r}<{dv(y0)})"),
    ]


# ------------------------------------------------------------------ Custom AutoFilter dialog
OPS = {
    "text": ["equals", "does not equal", "begins with", "does not begin with", "ends with", "does not end with",
             "contains", "does not contain"],
    "number": ["equals", "does not equal", "is greater than", "is greater than or equal to", "is less than",
               "is less than or equal to"],
    "date": ["equals", "is before", "is on or before", "is after", "is on or after"],
}


def _parse_date(s):
    from formula import read_when
    d = read_when(s)
    if d is None:
        raise ValueError(s)
    return d.date()


def one_condition(col, kind, op, value) -> str:
    r = ref(col)
    v = (value or "").strip()
    if kind == "number":
        try:
            num = to_float(v.replace(" ", "")) if v.count(",") <= 1 else float(v.replace(" ", "").replace(",", ""))
        except ValueError:
            raise ValueError(tr("Type a number, for example 1500 or 12.5")) from None
        n = fmt_num(num)
        return {"equals": f"{r}={n}", "does not equal": f"{r}<>{n}", "is greater than": f"{r}>{n}",
                "is greater than or equal to": f"{r}>={n}", "is less than": f"{r}<{n}",
                "is less than or equal to": f"{r}<={n}"}[op]
    if kind == "date":
        try:
            d = _parse_date(v)
        except ValueError:
            raise ValueError(tr("Type a date, for example 2024-03-31 or 31/03/2024")) from None
        a, b = f'DATEVALUE("{d.isoformat()}")', f'DATEVALUE("{(d + _dt.timedelta(days=1)).isoformat()}")'
        return {"equals": f"AND({r}>={a}, {r}<{b})", "is before": f"{r}<{a}", "is on or before": f"{r}<{b}",
                "is after": f"{r}>={b}", "is on or after": f"{r}>={a}"}[op]
    low = q(v.lower())
    lr = f"LOWER({r})"
    pos = {"equals": f"{r}={q(v)}", "begins with": f"STARTSWITH({lr}, {low})",
           "ends with": f"ENDSWITH({lr}, {low})", "contains": f"CONTAINS({r}, {q(v)})"}
    neg = {"does not equal": "equals", "does not begin with": "begins with", "does not end with": "ends with",
           "does not contain": "contains"}
    if op in neg:
        return f"OR(ISBLANK({r}), NOT({pos[neg[op]]}))"
    return pos[op]


class CustomFilterDialog(QDialog):
    def __init__(self, parent, col, kind, op=None, values=()):
        super().__init__(parent)
        self.col, self.kind = col, kind
        self.setWindowTitle(tr("Custom AutoFilter"))
        self.resize(560, 220)
        g = QGridLayout(self)
        g.addWidget(QLabel(tr("Show rows where:") + f"  <b>{escape(str(col))}</b>"), 0, 0, 1, 2)
        ops = OPS[kind]
        self.op1, self.op2 = QComboBox(), QComboBox()
        self.v1, self.v2 = QComboBox(), QComboBox()
        for c in (self.op1, self.op2):
            c.addItems([tr(o) for o in ops])
        self.op2.insertItem(0, "")
        self.op2.setCurrentIndex(0)
        for c in (self.v1, self.v2):
            c.setEditable(True)
            c.addItems([""] + list(values))
            c.setMinimumWidth(240)
        between = op == "between"
        if op and op != "between" and op in ops:
            self.op1.setCurrentIndex(ops.index(op))
        if between:
            self.op1.setCurrentIndex(ops.index("is greater than or equal to" if kind == "number" else "is on or after"))
            self.op2.setCurrentIndex(1 + ops.index("is less than or equal to" if kind == "number" else "is on or before"))
        g.addWidget(self.op1, 1, 0)
        g.addWidget(self.v1, 1, 1)
        h = QHBoxLayout()
        self.r_and, self.r_or = QRadioButton(tr("And")), QRadioButton(tr("Or"))
        self.r_and.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.r_and)
        grp.addButton(self.r_or)
        h.addWidget(self.r_and)
        h.addWidget(self.r_or)
        h.addStretch(1)
        g.addLayout(h, 2, 0, 1, 2)
        g.addWidget(self.op2, 3, 0)
        g.addWidget(self.v2, 3, 1)
        hint = {"text": "Text comparisons ignore upper/lower case.",
                "number": "Use a dot or a comma for decimals.",
                "date": "Dates like 2024-03-31 or 31/03/2024."}[kind]
        lab = QLabel(tr(hint))
        lab.setObjectName("FilterInfo")
        g.addWidget(lab, 4, 0, 1, 2)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._check)
        bb.rejected.connect(self.reject)
        g.addWidget(bb, 5, 0, 1, 2)
        self.v1.setFocus()

    def _ops(self):
        ops = OPS[self.kind]
        o1 = ops[self.op1.currentIndex()]
        o2 = ops[self.op2.currentIndex() - 1] if self.op2.currentIndex() > 0 else None
        return o1, o2

    def condition(self):
        o1, o2 = self._ops()
        c1 = one_condition(self.col, self.kind, o1, self.v1.currentText())
        label = f"{o1} {self.v1.currentText()}"
        if o2 and self.v2.currentText().strip():
            c2 = one_condition(self.col, self.kind, o2, self.v2.currentText())
            j = "AND" if self.r_and.isChecked() else "OR"
            return f"{j}({c1}, {c2})", f"{label} {j.lower()} {o2} {self.v2.currentText()}"
        return c1, label

    def _check(self):
        try:
            self.condition()
        except ValueError as e:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.warning(self, tr("Custom AutoFilter"), str(e))
            return
        self.accept()


class Top10Dialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("Top 10 AutoFilter"))
        h = QHBoxLayout()
        self.which = QComboBox()
        self.which.addItems([tr("Top"), tr("Bottom")])
        self.n = QSpinBox()
        self.n.setRange(1, 1_000_000)
        self.n.setValue(10)
        self.unit = QComboBox()
        self.unit.addItems([tr("Items"), tr("Percent")])
        for w in (self.which, self.n, self.unit):
            h.addWidget(w)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Show")))
        v.addLayout(h)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)

    def values(self):
        return self.which.currentIndex() == 0, self.n.value(), self.unit.currentIndex() == 1


class ListFilterDialog(QDialog):
    """Paste a list of values (one per line, e.g. copied cells from Excel); rows matching any of them are shown."""

    def __init__(self, parent, col):
        super().__init__(parent)
        self.setWindowTitle(tr("Filter by a list of values"))
        self.resize(420, 420)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Paste the values to keep in") + f" “{col}” " + tr("(one per line). Case and spaces at the ends are ignored.")))
        from PySide6.QtWidgets import QPlainTextEdit, QApplication
        self.box = QPlainTextEdit()
        self.box.setPlaceholderText(tr("Paste here (Ctrl+V)"))
        v.addWidget(self.box, 1)
        clip = QApplication.clipboard().text()
        if clip and len(clip) < 2_000_000:
            self.box.setPlainText(clip.rstrip("\r\n"))
        self.info = QLabel("")
        v.addWidget(self.info)
        bb = QHBoxLayout()
        bb.addStretch(1)
        ok, cancel = QPushButton(tr("OK")), QPushButton(tr("Cancel"))
        ok.setDefault(True)
        bb.addWidget(ok)
        bb.addWidget(cancel)
        v.addLayout(bb)
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.box.textChanged.connect(self._count)
        self._count()

    def _parse(self):
        seen, out, blanks = set(), [], False
        for line in self.box.toPlainText().replace("\r", "").split("\n"):
            for cell in line.split("\t"):
                t = cell.strip().strip('"')
                if not t:
                    continue
                if t.lower() not in seen:
                    seen.add(t.lower())
                    out.append(t)
        return out, blanks

    def _count(self):
        n = len(self._parse()[0])
        self.info.setText(f"{n:,} " + tr("different values"))

    def values(self):
        return self._parse()
