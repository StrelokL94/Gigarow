"""Formulas on OTHER sheets follow when rows or columns of a sheet are inserted, deleted, moved or renamed, or when the
sheet itself gets another name, like in Excel: Data!B5 becomes Data!B6 after a row was inserted above it.

Every sheet notes the changes of its layout (record) next to its undo steps. The window then passes them on to the
other open sheets (follow) when nothing is being calculated: their formulas, filters, recorded steps and the formulas in
their undo steps. Undoing the change puts the formulas back exactly as they were, also those that had become #REF!.
"""
from __future__ import annotations

import re
import weakref

import polars as pl

import formula
from cellrefs import (RowMap, parts_of, remap_columns, remap_rows, rename_column_refs, rename_sheet_refs, row_offsets,
                      shared_key, shift_formula)
from formula import FormulaError, is_spill_formula

OPEN = None              # set by the window: () -> the documents of all open sheets
MAX_PIECES = 200         # a filled formula is split into at most this many pieces


class Move:
    """One change of a sheet's layout: rows=RowMap, cols=(old names, new names) or name=(old, new)."""

    def __init__(self, rows=None, cols=None, name=None):
        self.rows, self.cols, self.name = rows, cols, name
        self.v = 0                                          # the undo step it belongs to
        self.back = weakref.WeakKeyDictionary()             # other sheet -> {formula now: formula before}

    def undone(self):
        if self.rows is not None:
            return Move(rows=self.rows.inverse())
        return Move(cols=self.cols[::-1]) if self.cols else Move(name=self.name[::-1])


# ---------------------------------------------------------------- the notes a sheet keeps (called by the engine)
def _is_open(doc):
    return OPEN is not None and any(d is doc for d in OPEN())


def record(doc, **change):
    doc._moves_new = [*doc._moves_new, Move(**change)]


def step_done(doc):
    """A change of doc is complete and has its undo step."""
    new, doc._moves_new = list(doc._moves_new), ()
    for m in new:
        m.v = doc.version
    first = doc.version - len(doc.undo_stack)               # older steps cannot be undone any more
    doc.moves = [m for m in doc.moves if m.v > first] + new
    doc.moves_redo = ()
    if new and _is_open(doc):
        doc.moves_todo = [*doc.moves_todo, *((m, False) for m in new)]


def undone(doc):
    gone = [m for m in doc.moves if m.v > doc.version]
    if gone:
        doc.moves = [m for m in doc.moves if m.v <= doc.version]
        doc.moves_redo = [*gone, *doc.moves_redo]
        if _is_open(doc):
            doc.moves_todo = [*doc.moves_todo, *((m, True) for m in reversed(gone))]


def redone(doc):
    again = [m for m in doc.moves_redo if m.v == doc.version]
    if again:
        doc.moves_redo = [m for m in doc.moves_redo if m.v != doc.version]
        doc.moves = [*doc.moves, *again]
        if _is_open(doc):
            doc.moves_todo = [*doc.moves_todo, *((m, False) for m in again)]


def take(doc):
    todo, doc.moves_todo = doc.moves_todo, ()
    return todo


def _texts(h):
    return [*h.formulas.values(), *(r["text"] for r in h.regions), h.filter_text or ""]


def sheet_names(doc) -> set:
    """The names of sheets (or tables) used in a sheet's formulas."""
    texts = [*list(doc.formulas.values()), *(r["text"] for r in list(doc.regions)), doc.filter_text or ""]
    return {s for t in texts if t for _a, _b, _k, s in parts_of(t) if s is not None}


def watched(doc) -> bool:
    """Do formulas on other open sheets read single rows of doc (Data!B5)?"""
    if not _is_open(doc):
        return False
    about = About(doc)
    for other in OPEN():
        if other is not doc:
            for h in _holders(other):
                for t in _texts(h):
                    if t and any(k == "ref" and about(s) and re.search(r"\d", t[a:b]) for a, b, k, s in parts_of(t)):
                        return True
    return False


# ---------------------------------------------------------------- passing a change on to another sheet
class About:
    """about(name): is this the name of sheet src?"""

    def __init__(self, src):
        self.src, self.seen = src, {}

    def __call__(self, name):
        if name is None:
            return False
        if name not in self.seen:
            try:
                self.seen[name] = formula.SHEET_LOOKUP is not None and formula.SHEET_LOOKUP(name) is self.src
            except FormulaError:
                self.seen[name] = False
        return self.seen[name]


class _Holder:
    """The formulas of a sheet as they are now, or as one of its undo steps has them."""

    def __init__(self, doc, state=None, stack=None):
        self.doc, self.state, self.stack = doc, state, stack
        if state is None:
            self.formulas, self.deps, self.anchor = doc.formulas, doc.formula_deps, doc.formula_anchor
            self.regions, self.filter_text, self.rows = doc.regions, doc.filter_text, None
        else:
            f, d, a, r, t = doc.STATE_FORMULAS
            self.formulas, self.deps, self.anchor = state[f], state[d], state[a]
            self.regions, self.filter_text = state[r], state[t]
            self.rows = doc.state_rows(state)

    def total_rows(self):
        return self.doc.total_rows if self.state is None else self.rows

    def store(self):
        d = self.doc
        if self.state is None:
            d.formulas, d.formula_deps, d.formula_anchor = self.formulas, self.deps, self.anchor
            d.regions, d.filter_text = self.regions, self.filter_text
            return
        new = list(self.state)
        for i, v in zip(d.STATE_FORMULAS, (self.formulas, self.deps, self.anchor, self.regions, self.filter_text)):
            new[i] = v
        self.stack[next(i for i, s in enumerate(self.stack) if s is self.state)] = tuple(new)


def _holders(doc):
    """The undo steps first, the present last."""
    return [*(_Holder(doc, s, stack) for stack in (doc.undo_stack, doc.redo_stack) for s in list(stack)), _Holder(doc)]


def _signature(col, rec):
    text, _deps, anchor, regions = rec
    return (col, text, anchor, tuple((r["text"], r["anchor"], r["rids"].len(), r["rids"][0] if r["rids"].len() else None)
                                     for r in regions))


def _pieces(text, anchor, lo, hi, rows, about):
    """A formula filled into rows lo..hi -> [(text, anchor, first row, last row)]: its cells read different rows of the
    other sheet, and those did not all move by the same distance. None: too many different distances."""
    offsets = row_offsets(text, anchor, about)
    cuts = {lo}
    for off, in_range in offsets:
        found = rows.breaks(lo + off, hi + off, MAX_PIECES, in_range)
        if found is None:
            return None
        cuts.update(b - off for b in found)
        if lo + off < 0 <= hi + off:
            cuts.add(-off)
    cuts = sorted(c for c in cuts if lo <= c <= hi)
    if len(cuts) > MAX_PIECES:
        return None
    out = []
    for i, start in enumerate(cuts):
        end = cuts[i + 1] - 1 if i + 1 < len(cuts) else hi
        a = anchor if start <= anchor <= end else start
        t = remap_rows(shift_formula(text, rows=a - anchor), rows, 0, True, about)
        if out and shared_key(t, a, 0) == shared_key(out[-1][0], out[-1][1], 0):
            out[-1] = (*out[-1][:3], end)                    # the same formula as the piece above
        else:
            out.append((t, a, start, end))
    return out


def _moved_text(text, move, about, single=True):
    if not text:
        return text
    if move.rows is not None:
        return remap_rows(text, move.rows, 0, single, about)
    if move.cols:
        return remap_columns(text, *move.cols, about)
    return rename_column_refs(text, *move.name, about)


def _moved_column(h, col, rec, move, about, left_alone):
    """The formulas of one column after a change on the other sheet."""
    text, deps, anchor, regions = rec
    out, first = [], []

    def split(t, a, rids_of, lo, hi):
        got = _pieces(t, a, lo, hi, move.rows, about)
        if got is None:                                      # rows deleted all over the place: keep reading row by row
            left_alone.append(col)
            return [(_moved_text(t, move, about, False), a, rids_of(lo, hi))]
        return [(p, pa, rids_of(s, e)) for p, pa, s, e in got]
    n = h.total_rows()
    if text is not None:
        if move.rows is None or anchor is None or is_spill_formula(text) or not n:
            text = _moved_text(text, move, about)
        else:
            got = split(text, anchor, lambda a, b: (a, b), 0, n - 1)
            if len(got) == 1:
                text, anchor = got[0][:2]
            else:                                            # no longer one formula for the whole column
                first = [{"col": col, "text": t, "anchor": a, "key": None,
                          "rids": pl.int_range(s, e + 1, eager=True, dtype=pl.UInt32)} for t, a, (s, e) in got]
                text, deps, anchor = None, None, None
    for r in regions:
        if move.rows is None or is_spill_formula(r["text"]) or not r["rids"].len():
            out.append(dict(r, text=_moved_text(r["text"], move, about)))
            continue
        ids = r["rids"]

        def cut(a, b, ids=ids):
            i = int(ids.search_sorted(a))
            return ids.slice(i, int(ids.search_sorted(b, side="right")) - i)
        out += [dict(r, text=t, anchor=a, rids=part) for t, a, part in
                split(r["text"], r["anchor"], cut, int(ids[0]), int(ids[-1])) if part.len()]
    return text, deps, anchor, first + out


def _apply(h, move, undo, back, about, left_alone):
    """One change for one set of formulas. Returns whether something is different now."""
    cols = [*h.formulas, *dict.fromkeys(r["col"] for r in h.regions if r["col"] not in h.formulas)]
    changed = False
    for col in cols:
        mine = [r for r in h.regions if r["col"] == col]
        rec = (h.formulas.get(col), h.deps.get(col), h.anchor.get(col), mine)
        if not any(about(s) for t in (rec[0], *(r["text"] for r in mine)) if t for _a, _b, _k, s in parts_of(t)):
            continue
        sig = _signature(col, rec)
        new = back.get(sig) if undo else None
        if new is None:
            new = _moved_column(h, col, rec, move, about, left_alone)
        if _signature(col, new) == sig:
            continue
        changed = True
        if not undo:
            back[_signature(col, new)] = rec
        i = h.doc.columns.index(col) if col in h.doc.columns else None
        regs = [dict(r, key=None if i is None else shared_key(r["text"], r["anchor"], i)) for r in new[3]]
        at = next((k for k, r in enumerate(h.regions) if r["col"] == col), 0)
        rest = [r for r in h.regions if r["col"] != col]
        h.regions = rest[:at] + regs + rest[at:]
        h.formulas, h.deps, h.anchor = dict(h.formulas), dict(h.deps), dict(h.anchor)
        if new[0] is None:
            for d in (h.formulas, h.deps, h.anchor):
                d.pop(col, None)
        else:
            h.formulas[col], h.deps[col], h.anchor[col] = new[0], new[1] or set(), new[2]
    f = _plain(h.filter_text, move, undo, back, about)
    if f != h.filter_text:
        h.filter_text, changed = f, True
    return changed


def _plain(text, move, undo, back, about):
    """A formula outside the cells: a filter, a recorded step."""
    if not isinstance(text, str) or not text.startswith("=") or not any(about(s) for *_x, s in parts_of(text)):
        return text
    if undo and ("text", text) in back:
        return back[("text", text)]
    new = _moved_text(text, move, about)
    if new != text and not undo:
        back[("text", new)] = text
    return new


def follow(doc, src, todo):
    """Let the formulas of doc follow the changes `todo` of sheet src. Returns (changed?, columns whose filled formulas
    keep reading row by row because rows were deleted in too many places)."""
    about, changed, left_alone = About(src), False, []
    if not any(about(s) for h in _holders(doc) for t in _texts(h) if t for *_x, s in parts_of(t)) \
            and not any(about(s) for st in doc.recipe for t in st["args"] if isinstance(t, str) and t.startswith("=")
                        for *_x, s in parts_of(t)):
        return False, []
    for move, undo in todo:
        back = move.back.pop(doc, {}) if undo else {}
        now = move.undone() if undo else move
        for h in _holders(doc):
            alone = [] if h.state is not None else left_alone
            if _apply(h, now, undo, back, about, alone):
                h.store()
                changed = changed or h.state is None
        for name in ("recipe", "recipe_redo"):
            setattr(doc, name, [dict(st, args=[_plain(a, now, undo, back, about) for a in st["args"]])
                                for st in getattr(doc, name)])
        if not undo:
            move.back[doc] = back
    return changed, left_alone


def rename_sheet(doc, names, new) -> bool:
    """The sheet that formulas of doc call one of `names` is called `new` now."""
    import analysis
    names, changed, table = {n.lower() for n in names}, False, analysis.table_name(new, set())

    def fix(t):
        return rename_sheet_refs(t, names, new, table) if isinstance(t, str) else t
    for h in _holders(doc):
        texts = _texts(h)
        if [fix(t) for t in texts] == texts:
            continue
        h.formulas = {c: fix(t) for c, t in h.formulas.items()}
        h.regions = [dict(r, text=fix(r["text"])) for r in h.regions]
        h.filter_text = fix(h.filter_text)
        h.store()
        changed = changed or h.state is None
    for name in ("recipe", "recipe_redo"):
        setattr(doc, name, [dict(st, args=[fix(a) if isinstance(a, str) and a.startswith("=") else a for a in st["args"]])
                            for st in getattr(doc, name)])
    return changed


__all__ = ["Move", "RowMap", "follow", "record", "redone", "rename_sheet", "sheet_names", "step_done", "take", "undone",
           "watched"]
