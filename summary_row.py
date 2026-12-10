"""Summary row under the column headers: Sum, Average, Min, Max, Count… of the rows that are shown
(filtered rows only, like Excel's SUBTOTAL). Computed in the background, so it also works on huge files."""
from __future__ import annotations

import threading

import polars as pl
from PySide6.QtCore import QObject, Signal

from engine import fmt_value, is_numeric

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


def expr_for(col: str, fn: str, dtype):
    e = pl.col(col)
    if fn == "sum":
        return e.sum()
    if fn == "avg":
        return e.mean()
    if fn == "median":
        return e.median()
    if fn == "min":
        return e.min()
    if fn == "max":
        return e.max()
    if fn == "count":
        return e.cast(pl.String).filter(e.cast(pl.String) != "").count() if not is_numeric(dtype) else e.count()
    if fn == "distinct":
        return e.n_unique()
    raise ValueError(fn)


def compute(doc, funcs: dict[str, str]) -> dict[str, object]:
    """{column: value} for {column: function key}; one pass over the (filtered) data."""
    schema = doc.schema
    exprs = []
    for col, fn in funcs.items():
        if col in schema:
            exprs.append(expr_for(col, fn, schema[col]).alias(col))
    if not exprs:
        return {}
    lf = doc._filtered_lazy()
    return doc._collect(lf.select(exprs)).row(0, named=True)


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
        exprs = [expr_for(c, f, schema[c]).alias(c) for c, f in funcs.items() if c in schema]

        def work():
            try:
                res = doc._collect(lf.select(exprs)).row(0, named=True) if exprs else {}
            except Exception:  # noqa: BLE001
                res = None
            try:
                self.done.emit(gen, res)
            except RuntimeError:     # the window was closed meanwhile
                pass
        threading.Thread(target=work, daemon=True, name="gigarow-summary").start()
