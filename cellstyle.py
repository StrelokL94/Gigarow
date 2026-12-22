"""Manual cell formatting (bold, italic, underline, text colour, fill, alignment).

Styles live next to the data, not inside it:
  doc.cell_styles = {row_id: {column_name: style}}   (follow their row when sorting / filtering)
  doc.col_styles  = {column_name: style}             (a whole column, any number of rows)
A style is a small dict: bold / italic / underline (True), fg / bg ("#rrggbb"), align ("left", "center", "right").
Conditional formatting rules always win over manual formatting.
"""
from __future__ import annotations

KEYS = ("bold", "italic", "underline", "fg", "bg", "align")
MAX_CELLS = 400_000
PALETTE = [
    "#000000", "#7f7f7f", "#c00000", "#ff0000", "#ffc000", "#ffff00", "#92d050", "#00b050", "#00b0f0", "#0070c0", "#002060", "#7030a0",
    "#ffffff", "#d9d9d9", "#f4cccc", "#fce5cd", "#fff2cc", "#d9ead3", "#d0e0e3", "#cfe2f3", "#d9d2e9", "#ead1dc", "#e8f1ff", "#c9daf8",
]


def stores(doc):
    cs = doc.__dict__.setdefault("cell_styles", {})
    ks = doc.__dict__.setdefault("col_styles", {})
    return cs, ks


def fork(doc):
    """Give the document its own copy of the style tables. Undo states keep the previous tables as they were,
    so a table is never changed in place once an undo state may be holding it."""
    cs, ks = stores(doc)
    doc.cell_styles = {rid: {c: dict(s) for c, s in d.items()} for rid, d in cs.items()}
    doc.col_styles = {c: dict(s) for c, s in ks.items()}


def snapshot(doc):
    """What an undo state keeps of the formatting: the style tables, the table and the column filters / hidden rows
    behind the filter text (all replaced, never changed in place)."""
    return (getattr(doc, "cell_styles", None), getattr(doc, "col_styles", None), getattr(doc, "table", None),
            getattr(doc, "col_filters", None))


def restore(doc, snap):
    snap = snap if snap and len(snap) == 4 else (None, None, None, None)
    doc.cell_styles, doc.col_styles, doc.table, doc.col_filters = snap
    if doc.cell_styles is None:
        doc.cell_styles = {}
    if doc.col_styles is None:
        doc.col_styles = {}
    if doc.col_filters is None:
        doc.col_filters = {}
    bump(doc)


import contextlib


@contextlib.contextmanager
def undoable(doc, styles=True):
    """One undo step (Ctrl+Z) for everything formatted inside the block."""
    st = doc._state()
    if styles:
        fork(doc)
    try:
        yield
    except Exception:
        restore(doc, st[-1])
        raise
    doc._remember(st)
    bump(doc)


def bump(doc):
    doc.style_ver = getattr(doc, "style_ver", 0) + 1


def has_styles(doc) -> bool:
    return bool(getattr(doc, "cell_styles", None) or getattr(doc, "col_styles", None))


def effective(doc, rid, col):
    st = dict((getattr(doc, "col_styles", None) or {}).get(col) or {})
    st.update(((getattr(doc, "cell_styles", None) or {}).get(rid) or {}).get(col) or {})
    return st


def _merge(old, changes):
    new = dict(old or {})
    for k, v in changes.items():
        if v is None or v is False:
            new.pop(k, None)
        else:
            new[k] = v
    return new


def apply(doc, block, mode, changes):
    """Apply `changes` ({key: value or None to remove}) to a selection block (r0, c0, r1, c1) of the view.
    mode: 'cells' | 'rows' | 'cols' | 'all'. Returns the number of cells / columns touched."""
    cs, ks = stores(doc)
    r0, c0, r1, c1 = block
    cols = doc.columns
    if mode in ("cols", "all"):
        names = cols if mode == "all" else cols[c0:c1 + 1]
        for name in names:
            new = _merge(ks.get(name), changes)
            if new:
                ks[name] = new
            else:
                ks.pop(name, None)
            for rid in list(cs):                         # a whole-column format replaces the cell ones
                d = cs[rid]
                if name in d:
                    d[name] = {k: v for k, v in d[name].items() if k not in changes}
                    if not d[name]:
                        del d[name]
                    if not d:
                        del cs[rid]
        bump(doc)
        return len(names)
    if mode == "rows":
        c0, c1 = 0, len(cols) - 1
    n = (r1 - r0 + 1) * (c1 - c0 + 1)
    if n > MAX_CELLS:
        raise ValueError(f"Too many cells ({n:,}) for cell formatting. Select whole columns instead (click the column "
                         "letters), or fewer than 400,000 cells.")
    names = cols[c0:c1 + 1]
    for rid in doc.rids_range(r0, r1).to_list():
        d = cs.setdefault(rid, {})
        for name in names:
            new = _merge(d.get(name), changes)
            if new:
                d[name] = new
            else:
                d.pop(name, None)
        if not d:
            del cs[rid]
    bump(doc)
    return n


def clear(doc, block, mode):
    cs, ks = stores(doc)
    r0, c0, r1, c1 = block
    cols = doc.columns
    if mode == "all":
        cs.clear()
        ks.clear()
    elif mode == "cols":
        for name in cols[c0:c1 + 1]:
            ks.pop(name, None)
        for rid in list(cs):
            for name in cols[c0:c1 + 1]:
                cs[rid].pop(name, None)
            if not cs[rid]:
                del cs[rid]
    else:
        if mode == "rows":
            c0, c1 = 0, len(cols) - 1
        for rid in doc.rids_range(r0, r1).to_list():
            if rid in cs:
                for name in cols[c0:c1 + 1]:
                    cs[rid].pop(name, None)
                if not cs[rid]:
                    del cs[rid]
    bump(doc)


def page_styles(doc, rids):
    """{(row index in the page, column index): style} for the rows of a page."""
    cs = getattr(doc, "cell_styles", None) or {}
    ks = getattr(doc, "col_styles", None) or {}
    if not cs and not ks:
        return {}
    cols = doc.columns
    index = {c: i for i, c in enumerate(cols)}
    out = {}
    for name, st in ks.items():
        ci = index.get(name)
        if ci is not None:
            for j in range(len(rids)):
                out[(j, ci)] = dict(st)
    if cs:
        for j, rid in enumerate(rids):
            d = cs.get(rid)
            if d:
                for name, st in d.items():
                    ci = index.get(name)
                    if ci is not None:
                        out[(j, ci)] = {**out.get((j, ci), {}), **st}
    return out


# ---- project file
def to_state(doc):
    cs = getattr(doc, "cell_styles", None) or {}
    return {"cell": [[rid, col, st] for rid, d in cs.items() for col, st in d.items()],
            "col": dict(getattr(doc, "col_styles", None) or {})}


def from_state(doc, state):
    fork(doc)
    cs, ks = stores(doc)
    cs.clear()
    ks.clear()
    for rid, col, st in (state or {}).get("cell", []):
        cs.setdefault(int(rid), {})[col] = dict(st)
    ks.update((state or {}).get("col", {}))
    bump(doc)


def rename_column(doc, old, new):
    fork(doc)
    t = getattr(doc, "table", None)
    if t and t.get("range") and old in t["range"]["cols"]:
        doc.table = dict(t, range=dict(t["range"], cols=[new if x == old else x for x in t["range"]["cols"]]))
    ks = getattr(doc, "col_styles", None)
    if ks and old in ks:
        ks[new] = ks.pop(old)
    for d in (getattr(doc, "cell_styles", None) or {}).values():
        if old in d:
            d[new] = d.pop(old)
