"""Excel-style AutoFill: the fill handle, Ctrl+D, Ctrl+R and Ctrl+Enter.

Formulas are copied with their relative references shifted; values continue as a series where Excel
would (numbers with a trend, dates, 'Item 7', weekday and month names) and are copied otherwise.
Works on view positions (what the user sees) and writes through the document's put_* methods, in one
undo step, for both the in-memory and the large-file document.
"""
from __future__ import annotations

import datetime as _dt
import re

import polars as pl

from cellrefs import shift_formula

_LISTS = [
    ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"],
    ["Q1", "Q2", "Q3", "Q4"],
]
_NUM_SUFFIX = re.compile(r"^(.*?)(\d+)(\D*)$", re.S)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _match_case(word, like):
    if like.isupper():
        return word.upper()
    if like[:1].isupper():
        return word[:1].upper() + word[1:]
    return word.lower()


def _steady(seq, t):
    """Numbers with the same step between them (0.1, 0.2 … and long ids): the values t steps after the last one, exact.
    None when the steps differ."""
    if any(isinstance(v, float) and not (v == v and abs(v) < 1e15) for v in seq):
        return None
    from decimal import Decimal
    d = [Decimal(v) if isinstance(v, int) else Decimal(f"{v:.15g}") for v in seq]
    places = max(0, max(-x.as_tuple().exponent for x in d))
    if places > 15:
        return None
    n = [int(x.scaleb(places)) for x in d]
    step = n[1] - n[0]
    if any(b - a != step for a, b in zip(n, n[1:])):
        return None
    far = abs(n[-1]) + abs(step) * len(t)
    if far >= 2 ** 63 or far >= 2 ** 53 and not all(isinstance(v, int) for v in seq):
        return None
    out = n[-1] + step * t
    if all(isinstance(v, int) for v in seq):
        return out
    return out.cast(pl.Float64) / pl.repeat(float(10 ** places), len(t), eager=True)     # (by a column: divided exactly)


def _by_months(seq):
    """1 Jan, 1 Feb … or 31 Jan, 28 Feb …: (number of months between them, always the last day), else None."""
    clock = {v.time() for v in seq} if isinstance(seq[0], _dt.datetime) else {None}
    months = [v.year * 12 + v.month for v in seq]
    step = months[1] - months[0]
    if not step or len(clock) > 1 or any(b - a != step for a, b in zip(months, months[1:])):
        return None
    last = all((v + _dt.timedelta(days=1)).day == 1 for v in seq)
    return (step, last) if last or len({v.day for v in seq}) == 1 else None


def series(src: list, m: int, backwards: bool = False) -> pl.Series:
    """The m values that come after `src` (or before it when backwards), as Excel's AutoFill does."""
    h = len(src)
    if m <= 0:
        return pl.Series([], dtype=pl.String)
    t = pl.int_range(1, m + 1, eager=True)            # 1..m steps away from the source block
    seq = src[::-1] if backwards else src
    last = seq[-1]
    one = -1 if backwards else 1                       # the step of a single value: upwards it counts down
    vals = [v for v in seq if v is not None]

    if vals and len(vals) == h and all(_is_num(v) for v in seq):
        if h == 1:                                     # one number: Excel copies it
            return pl.select(pl.repeat(last, m)).to_series()
        exact = _steady(seq, t)
        if exact is not None:
            return exact
        n = h
        xs = list(range(n))
        mx, my = sum(xs) / n, sum(seq) / n
        b = sum((x - mx) * (y - my) for x, y in zip(xs, seq)) / sum((x - mx) ** 2 for x in xs)
        a = my - b * mx
        out = a + b * (t + (n - 1))
        if all(isinstance(v, int) for v in seq) and float(b).is_integer() and float(a).is_integer():
            return out.round(0).cast(pl.Int64)
        return out.round_sig_figs(15)

    if vals and len(vals) == h and all(isinstance(v, (_dt.date, _dt.datetime)) for v in seq):
        months = _by_months(seq) if h > 1 else None
        if months:
            e = pl.lit(last).dt.offset_by(pl.lit((t * months[0]).cast(pl.String) + "mo"))
            return pl.select((e.dt.month_end() if months[1] else e).alias("v")).to_series()
        step = _dt.timedelta(days=one) if h == 1 else seq[1] - seq[0]
        if h > 1 and any(seq[i + 1] - seq[i] != step for i in range(h - 1)):
            step = seq[-1] - seq[-2]
        days = step.total_seconds() / 86400
        if isinstance(last, _dt.datetime):
            secs = pl.lit((t * step.total_seconds()).round(0).cast(pl.Int64))
            return pl.select(pl.lit(last) + pl.duration(seconds=secs)).to_series()
        return pl.select(pl.lit(last) + pl.duration(days=pl.lit((t * days).round(0).cast(pl.Int64)))).to_series()

    if vals and len(vals) == h and all(isinstance(v, str) for v in seq):
        for lst in _LISTS:                              # Mon, Tue… / January, February…
            low = [x.lower() for x in lst]
            if all(v.lower() in low for v in seq):
                i0 = low.index(seq[-1].lower())
                step = one if h == 1 else (low.index(seq[1].lower()) - low.index(seq[0].lower())) % len(lst) or 1
                words = [_match_case(lst[(i0 + step * k) % len(lst)], seq[-1]) for k in range(1, min(m, len(lst)) + 1)]
                return pl.Series(words).gather((t - 1) % len(words))
        ms = [_NUM_SUFFIX.match(v) for v in seq]
        if all(ms) and len({(mm.group(1), mm.group(3)) for mm in ms}) == 1:   # Item 7, Item 8 …
            pre, suf = ms[0].group(1), ms[0].group(3)
            nums = [int(mm.group(2)) for mm in ms]
            width = len(ms[-1].group(2)) if ms[-1].group(2).startswith("0") else 0
            step = one if h == 1 else nums[1] - nums[0]
            if max(nums) + abs(step) * m >= 2 ** 63:                     # a longer number than the engine can count with
                body = pl.Series([str(abs(nums[-1] + step * k)) for k in range(1, m + 1)])
            else:
                body = (nums[-1] + step * t).abs().cast(pl.String)
            if width:
                body = body.str.zfill(width)
            return pl.select(pl.lit(pre) + body + pl.lit(suf)).to_series()

    # anything else: repeat the block
    return pl.Series(seq, strict=False).gather((t - 1) % h)


def _block_formulas(doc, rids, col):
    return [doc.formula_at(int(r), col) for r in rids]


def fill(doc, src, dst):
    """src, dst: (row0, col0, row1, col1) in view positions / column indexes, inclusive.
    dst contains src and extends it down, up, right or left. One undo step."""
    sr0, sc0, sr1, sc1 = src
    dr0, dc0, dr1, dc1 = dst
    cols = doc.columns
    h, w = sr1 - sr0 + 1, sc1 - sc0 + 1
    if dr1 > sr1:
        mode, t0, t1 = "down", sr1 + 1, dr1
    elif dr0 < sr0:
        mode, t0, t1 = "up", dr0, sr0 - 1
    elif dc1 > sc1:
        mode, t0, t1 = "right", sc1 + 1, dc1
    elif dc0 < sc0:
        mode, t0, t1 = "left", dc0, sc0 - 1
    else:
        return 0

    def run(d):
        n = 0
        if mode in ("down", "up"):
            tgt = d.rids_range(t0, t1)
            m = tgt.len()
            for c in range(sc0, sc1 + 1):
                col = cols[c]
                src_rids = d.rids_range(sr0, sr1)
                forms = _block_formulas(d, src_rids, col)
                if any(forms):
                    k = pl.int_range(0, m, eager=True)
                    for i in range(h):
                        # down: target k copies source row k % h; up: the j-th row above copies row (h - j) % h
                        mask = (k % h == i) if mode == "down" else ((m - k) % h == (h - i) % h)
                        sub = tgt.filter(mask)
                        if not sub.len():
                            continue
                        if forms[i]:
                            d._put_formula(col, forms[i], int(src_rids[i]), sub)
                        else:
                            v = d.values_at(col, src_rids.slice(i, 1))
                            d._release(col, sub)
                            d._scatter_values(col, sub, v)
                else:
                    vals = d.values_at(col, src_rids).to_list()
                    s = series(vals, m, backwards=(mode == "up"))
                    if mode == "up":
                        s = s.reverse()
                    d._release(col, tgt)
                    d._scatter_values(col, tgt, s)
                n += m
        else:
            rows = d.rids_range(sr0, sr1)
            for ct in range(t0, t1 + 1):
                k = ct - sc1 - 1 if mode == "right" else sc0 - 1 - ct
                cs = sc0 + (k % w) if mode == "right" else sc1 - (k % w)
                scol, tcol = cols[cs], cols[ct]
                dcol = ct - cs
                forms = _block_formulas(d, rows, scol)
                groups = {}
                for i, f in enumerate(forms):
                    if f:
                        groups.setdefault(shift_formula(f, rows=-int(rows[i])), []).append(i)
                vals_idx = [i for i, f in enumerate(forms) if not f]
                for _, idxs in groups.items():
                    sub = rows.gather(idxs)
                    f0 = shift_formula(forms[idxs[0]], cols=dcol)
                    d._put_formula(tcol, f0, int(rows[idxs[0]]), sub)
                if vals_idx:
                    sub = rows.gather(vals_idx)
                    d._release(tcol, sub)
                    d._copy_values(scol, tcol, sub)
                n += rows.len()
        return n
    return doc.batch(run)


def _typed(d, col, vals):
    """Typed text -> a Series for column col (an empty column of a new sheet takes the typed type)."""
    from engine import _coerce, coerce_into
    base = getattr(d, "base", None)
    if base is not None and col in base.columns:
        return coerce_into(base.get_column(col), vals)[0]
    return _coerce(vals, d.schema[col])[0]


def enter_in_block(doc, text, active, block):
    """Ctrl+Enter: put the same entry in every cell of block; formulas shift relative to the active cell."""
    ar, ac = active
    r0, c0, r1, c1 = block
    cols = doc.columns
    rids = doc.rids_range(r0, r1)
    anchor = int(doc.rids_range(ar, ar)[0])
    is_formula = isinstance(text, str) and text.startswith("=") and len(text) > 1

    def run(d):
        for c in range(c0, c1 + 1):
            col = cols[c]
            if is_formula:
                d._put_formula(col, shift_formula(text, cols=c - ac), anchor, rids)
            else:
                v = _typed(d, col, [text])
                d._release(col, rids)
                d._scatter_values(col, rids, v)
        return rids.len() * (c1 - c0 + 1)
    return doc.batch(run)


def clear_block(doc, block):
    r0, c0, r1, c1 = block
    cols = doc.columns
    rids = doc.rids_range(r0, r1)

    def run(d):
        for c in range(c0, c1 + 1):
            col = cols[c]
            d._release(col, rids)
            d._scatter_values(col, rids, pl.Series([None], dtype=d.schema[col]))
        return rids.len()
    return doc.batch(run)


def can_grow(doc) -> bool:
    """Rows and columns can only be added at the end of an unfiltered, unsorted sheet."""
    return not (getattr(doc, "filter_text", "") or getattr(doc, "sort_spec", None))


def ensure_size(doc, rows: int, cols: int):
    """Like Excel, pasting past the end of the sheet makes it bigger: add the missing rows and columns."""
    if not can_grow(doc):
        return
    from formula import col_letter
    if rows > doc.n_rows:
        doc.insert_rows(doc.n_rows, rows - doc.n_rows)
    while cols > doc.n_cols:
        k = doc.n_cols
        name = col_letter(k)
        while name in doc.columns:
            k += 1
            name = col_letter(k) if k < 16384 else f"Column{k + 1}"
        doc.add_column(name)


def paste_plain(doc, rows, top, left):
    """Paste plain text rows (no formulas) at view position (top, left); the sheet grows if needed.
    One undo step. Returns the pasted block."""
    h0 = len(rows)
    w0 = max((len(r) for r in rows), default=0)
    if not h0 or not w0:
        return None
    ensure_size(doc, top + h0, left + w0)
    cols = doc.columns
    h = min(h0, doc.n_rows - top)
    w = min(w0, len(cols) - left)
    if h <= 0 or w <= 0:
        return None
    t_rids = doc.rids_range(top, top + h - 1)

    def run(d):
        for j in range(w):
            col = cols[left + j]
            vals = [(r[j] if j < len(r) else "") for r in rows[:h]]
            d._release(col, t_rids)
            d._scatter_values(col, t_rids, _typed(d, col, vals))
        return h * w
    doc.batch(run)
    return (top, left, top + h - 1, left + w - 1)


def paste_cells(doc, cells, top, left):
    """Paste a copied block at view position (top, left), like Excel: formulas keep their relative
    references (shifted by the distance moved), values are written as typed.

    cells: rows of (text, formula_or_None, source_rid_or_None, source_col_index_or_None).
    Cells that fall outside the sheet are dropped. One undo step. Returns the pasted block."""
    cols = doc.columns
    h = min(len(cells), doc.n_rows - top)
    w = min(max((len(r) for r in cells), default=0), len(cols) - left)
    if h <= 0 or w <= 0:
        return None
    t_rids = doc.rids_range(top, top + h - 1).to_list()

    def run(d):
        for j in range(w):
            col = cols[left + j]
            groups = {}            # normalised formula -> (formula for first rid, first rid, [rids])
            vals_rids, vals = [], []
            for i in range(h):
                row = cells[i]
                if j >= len(row):
                    continue
                text, form, srid, scol = row[j]
                tr_ = t_rids[i]
                if form:
                    f = form
                    if srid is not None:
                        f = shift_formula(form, rows=tr_ - srid, cols=(left + j - scol) if scol is not None else 0)
                    key = shift_formula(f, rows=-tr_)
                    g = groups.setdefault(key, [f, tr_, []])
                    g[2].append(tr_)
                else:
                    vals_rids.append(tr_)
                    vals.append(text)
            for f, anchor, rids in groups.values():
                d._put_formula(col, f, anchor, pl.Series(rids, dtype=pl.UInt32))
            if vals_rids:
                r = pl.Series(vals_rids, dtype=pl.UInt32)
                d._release(col, r)
                d._scatter_values(col, r, _typed(d, col, vals))
        return h * w
    doc.batch(run)
    return (top, left, top + h - 1, left + w - 1)
