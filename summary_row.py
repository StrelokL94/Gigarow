"""Summary row under the column headers: Sum, Average, Min, Max, Count… of the rows that are shown
(filtered rows only, like Excel's SUBTOTAL). Computed in the background, so it also works on huge files."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from engine import agg_exprs, fit_sums, fmt_value, is_numeric

# key, label, needs a numeric column
FUNCS = [
    ("sum", "Sum", True),
    ("avg", "Average", True),
    ("min", "Min", False),
    ("max", "Max", False),
    ("count", "Count (non-empty)", False),
    ("distinct", "Distinct values", False),
    ("median", "Median", True),
]
LABEL = {k: v for k, v, _ in FUNCS}
SHORT = {"sum": "Sum", "avg": "Avg", "min": "Min", "max": "Max", "count": "Count", "distinct": "Distinct",
         "median": "Median"}


def available(dtype) -> list[tuple[str, str]]:
    num = is_numeric(dtype)
    return [(k, lab) for k, lab, needs in FUNCS if num or not needs]


_NAMES = {"sum": "Sum", "avg": "Average", "min": "Min", "max": "Max", "count": "Count", "distinct": "Count distinct",
          "median": "Median"}


def _exprs(funcs, schema) -> list:
    return [e for c, f in funcs.items() if c in schema for e in agg_exprs(_NAMES[f], c, schema[c], c)]


def compute(doc, funcs: dict[str, str]) -> dict[str, object]:
    """{column: value} for {column: function key}; one pass over the (filtered) data."""
    schema = doc.schema
    exprs = _exprs(funcs, schema)
    if not exprs:
        return {}
    lf = doc._filtered_lazy()
    return fit_sums(doc._collect(lf.select(exprs))).row(0, named=True)


def show(value, fn: str, fmt_cell=None) -> str:
    if value is None:
        return ""
    if fn in ("count", "distinct"):
        return f"{int(value):,}"
    if isinstance(value, float) and not float(value).is_integer():
        value = round(value, 4)
    txt = fmt_value(value)
    return fmt_cell(txt) if fmt_cell else txt


class Worker(QObject):
    done = Signal(int, object)

    def run(self, gen: int, doc, lf, funcs, schema):
        exprs = _exprs(funcs, schema)

        def work():
            try:
                res = fit_sums(doc._collect(lf.select(exprs))).row(0, named=True) if exprs else {}
            except Exception:  # noqa: BLE001
                res = None
            try:
                self.done.emit(gen, res)
            except RuntimeError:     # the window was closed meanwhile
                pass
        threading.Thread(target=work, daemon=True, name="gigarow-summary").start()
