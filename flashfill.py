"""Flash Fill (Ctrl+E): type the wanted result in one or two cells, press Ctrl+E, and the rest of the
column is filled with the same pattern, like Excel. Works on the cells to the left of the column.

A pattern is  prefix + piece [+ middle + piece] + suffix  where a piece is a word or part of another
cell of the same row (split at a space, comma, dash, slash, @ . _ ; : |), optionally in UPPER, lower
or Title case, or the first / last N characters.  The first pattern that gives every example is used.
"""
from __future__ import annotations

import re

DELIMS = [" ", ",", "-", "/", "@", ".", "_", ";", ":", "|"]
MAX_ROWS = 1_000_000


def _case(s, how):
    return {"": s, "up": s.upper(), "low": s.lower(), "title": s.title()}[how]


def _pieces(row):
    """Candidate pieces of one row: {(key): text}. key = (col, kind, arg, case)."""
    out = {}
    for ci, cell in enumerate(row):
        if cell is None or cell == "":
            continue
        base = {(ci, "all", 0): cell.strip()}
        for d in DELIMS:
            if d in cell:
                parts = [p.strip() for p in cell.split(d)]
                for i, p in enumerate(parts[:5]):
                    base[(ci, "tok", (d, i))] = p
                for j in (1, 2):
                    if len(parts) >= j:
                        base[(ci, "tok", (d, -j))] = parts[-j]
        for n in (1, 2, 3, 4, 5):
            if len(cell) > n:
                base[(ci, "first", n)] = cell[:n]
                base[(ci, "last", n)] = cell[-n:]
        for k, v in base.items():
            if not v:
                continue
            for how in ("", "up", "low", "title"):
                out[k + (how,)] = _case(v, how)
    return out


def _value(row, key):
    ci, kind, arg, how = key
    if ci >= len(row) or row[ci] in (None, ""):
        return None
    cell = row[ci]
    if kind == "all":
        v = cell.strip()
    elif kind == "tok":
        d, i = arg
        parts = [p.strip() for p in cell.split(d)]
        try:
            v = parts[i]
        except IndexError:
            return None
    elif kind == "first":
        v = cell[:arg]
    else:
        v = cell[-arg:]
    return _case(v, how)


def infer(examples):
    """examples: [(row, wanted_text)]. Returns a function row -> text (or None), or None if no pattern fits."""
    if not examples:
        return None
    row0, out0 = examples[0]
    pcs = _pieces(row0)
    # one-piece patterns, then two-piece patterns
    cands = []
    for k, v in pcs.items():
        for m in re.finditer(re.escape(v), out0):
            cands.append(((k,), out0[:m.start()], (), out0[m.end():]))
    if len(cands) < 4000:
        items = list(pcs.items())
        for k1, v1 in items:
            for m1 in re.finditer(re.escape(v1), out0):
                rest = out0[m1.end():]
                for k2, v2 in items:
                    if k2 == k1:
                        continue
                    i = rest.find(v2)
                    while i >= 0 and i <= 6:
                        cands.append(((k1, k2), out0[:m1.start()], rest[:i], rest[i + len(v2):]))
                        i = rest.find(v2, i + 1)
    # shorter, simpler patterns first; prefer "all"/tokens over character slices
    rank = {"all": 0, "tok": 1, "first": 2, "last": 2}
    cands.sort(key=lambda c: (len(c[1]) + len(c[3]) + (len(c[2]) if len(c[2]) > 2 else 0), len(c[0]), len(c[2]),
                              sum(rank[k[1]] + (1 if k[3] else 0) for k in c[0])))

    def build(c):
        keys, pre, mid, suf = c

        def f(row):
            vs = [_value(row, k) for k in keys]
            if any(v is None for v in vs):
                return None
            return pre + (vs[0] if len(vs) == 1 else vs[0] + mid + vs[1]) + suf
        return f
    for c in cands:
        f = build(c)
        if all(f(r) == o for r, o in examples):
            return f
    if len(examples) >= 2 and len({o for _, o in examples}) == 1:          # same text in every example: a constant
        const = examples[0][1]
        return lambda row: const
    return None


def run(doc, col, row):
    """Fill column index `col` from view row `row` downwards using the filled cells just above as examples.
    Returns the number of cells written, or raises ValueError with a message for the user."""
    if row < 1:
        raise ValueError("Type the wanted result in the first cell(s) of the column, then press Ctrl+E on the next cell.")
    take = min(row, 8)
    rows, _, _ = doc.get_block(row - take, take + 1)
    ex_rows = rows[:take]
    examples = []
    for r in reversed(ex_rows):                     # contiguous filled cells right above
        out = r[col]
        if out in (None, ""):
            break
        examples.append((r, out))
    examples.reverse()
    if not examples:
        raise ValueError("Type the wanted result in the cell above first (and a second one if the pattern is unclear), "
                         "then press Ctrl+E.")
    # use cells to the left and right as sources, not the target column itself
    def src(r):
        s = list(r)
        s[col] = ""
        return s
    f = infer([(src(r), o) for r, o in examples])
    if f is None:
        raise ValueError("Flash Fill could not find a pattern. Type one or two more examples above and try again.")
    items, pos = [], row
    while pos < min(doc.n_rows, row + MAX_ROWS):
        n = min(5000, doc.n_rows - pos)
        blk, _, _ = doc.get_block(pos, n)
        if not blk:
            break
        stop = False
        for i, r in enumerate(blk):
            s = src(r)
            if not any(x not in (None, "") for x in s):
                stop = True
                break
            v = f(s)
            if v is not None and r[col] in (None, ""):
                items.append((pos + i, doc.columns[col], v))
        if stop:
            break
        pos += n
    if not items:
        raise ValueError("Nothing to fill below.")
    doc.set_cells(items)
    return len(items)
