"""Conditional formatting, like Excel's: highlight rules, top/bottom, above/below average, duplicates,
colour scales, data bars and custom formulas. Rules live in doc.cond_formats (saved in project files).

Every rule is turned into ONE polars expression evaluated over the whole column (so 'top 10' or 'above
average' mean the whole data, like Excel), giving per row either True/False or a 0..1 position for scales
and bars. The grid looks up the visible rows only.

rule = {"col": name, "type": t, "a": value, "b": value2, "style": {"bg": "#rrggbb", "fg": "#rrggbb", "bold": bool},
        "colors": ["#..", "#..", ("#..")]}   (scales / bars)
"""
from __future__ import annotations

import polars as pl

from engine import RID, as_text_expr
from formula import number_to_datetime, read_when, to_float

PRESETS = [  # (label, style) – Excel's standard choices
    ("Light red fill with dark red text", {"bg": "#ffc7ce", "fg": "#9c0006"}),
    ("Yellow fill with dark yellow text", {"bg": "#ffeb9c", "fg": "#9c5700"}),
    ("Green fill with dark green text", {"bg": "#c6efce", "fg": "#006100"}),
    ("Light red fill", {"bg": "#ffc7ce"}),
    ("Red text", {"fg": "#c00000"}),
    ("Bold", {"bold": True}),
    ("Blue fill", {"bg": "#cfe2ff", "fg": "#0b3d91"}),
]
SCALES = [
    ("Green – Yellow – Red", ["#63be7b", "#ffeb84", "#f8696b"]),
    ("Red – Yellow – Green", ["#f8696b", "#ffeb84", "#63be7b"]),
    ("White – Blue", ["#ffffff", "#5a8ac6"]),
    ("White – Red", ["#ffffff", "#f8696b"]),
    ("Green – White", ["#63be7b", "#ffffff"]),
]
BAR_COLORS = [("Blue", "#638ec6"), ("Green", "#63c384"), ("Red", "#ff555a"), ("Orange", "#ffb628"),
              ("Purple", "#d6007b")]

TYPES = {  # type: (label, needs a, needs b, kind)
    "gt": ("Greater than", True, False, "bool"), "lt": ("Less than", True, False, "bool"),
    "between": ("Between", True, True, "bool"), "eq": ("Equal to", True, False, "bool"),
    "neq": ("Not equal to", True, False, "bool"), "contains": ("Text that contains", True, False, "bool"),
    "begins": ("Text that begins with", True, False, "bool"), "ends": ("Text that ends with", True, False, "bool"),
    "blank": ("Blank cells", False, False, "bool"), "notblank": ("Cells that are not blank", False, False, "bool"),
    "top": ("Top N items", True, False, "bool"), "bottom": ("Bottom N items", True, False, "bool"),
    "toppct": ("Top N %", True, False, "bool"), "bottompct": ("Bottom N %", True, False, "bool"),
    "above": ("Above average", False, False, "bool"), "below": ("Below average", False, False, "bool"),
    "dup": ("Duplicate values", False, False, "bool"), "unique": ("Unique values", False, False, "bool"),
    "formula": ("Use a formula (TRUE = format)", True, False, "bool"),
    "scale": ("Colour scale", False, False, "scale"), "bars": ("Data bars", False, False, "bar"),
}


def _num(v):
    try:
        return to_float(v) if not isinstance(v, (int, float)) else float(v)
    except (TypeError, ValueError):
        return None


def _when(v):
    """A date typed in a rule (31/01/2024, or Excel's day number) in microseconds, else None."""
    n = _num(v)
    d = pl.select(number_to_datetime(pl.lit(n))).item() if n is not None else read_when(v) if v not in (None, "") else None
    return None if d is None else float(pl.Series([d], dtype=pl.Datetime("us")).cast(pl.Int64)[0])


def expr_for(doc, rule) -> pl.Expr:
    c = rule["col"]
    t = rule["type"]
    x = pl.col(c)
    dtype = doc.schema[c]
    dates = dtype == pl.Date or isinstance(dtype, pl.Datetime)
    if dates:
        xn = x.cast(pl.Datetime("us")).cast(pl.Int64).cast(pl.Float64)
    else:
        xn = x.cast(pl.Float64, strict=False)
        xn = pl.when(xn.is_finite()).then(xn)                    # (an error such as #DIV/0! is no number)
    xs = as_text_expr(x, dtype).str.to_lowercase()
    a, b = rule.get("a"), rule.get("b")
    na, nb = (_when(a), _when(b)) if dates else (_num(a), _num(b))
    if t in ("gt", "lt", "between", "eq", "neq") and na is not None and (t != "between" or nb is not None):
        lo, hi = (min(na, nb), max(na, nb)) if t == "between" else (na, na)
        return {"gt": xn > na, "lt": xn < na, "between": (xn >= lo) & (xn <= hi), "eq": xn == na,
                "neq": (xn != na).fill_null(True) & x.is_not_null()}[t]
    if t in ("gt", "lt", "between") and dtype == pl.String and a not in (None, ""):          # texts in alphabetical order
        lo, hi = sorted((str(a).lower(), str(b if t == "between" else a).lower()))
        return ({"gt": xs > lo, "lt": xs < lo, "between": (xs >= lo) & (xs <= hi)}[t]) & (xs != "")
    if t in ("eq", "neq"):
        e = xs == str(a or "").lower()
        return e if t == "eq" else ~e
    if t == "contains":
        return xs.str.contains(str(a or "").lower(), literal=True)
    if t == "begins":
        return xs.str.starts_with(str(a or "").lower())
    if t == "ends":
        return xs.str.ends_with(str(a or "").lower())
    blank = x.is_null() | (x.cast(pl.String) == "")
    if t == "blank":
        return blank
    if t == "notblank":
        return ~blank
    if t in ("top", "bottom", "toppct", "bottompct"):
        n = max(1.0, na or 10)
        r = xn.rank("min", descending=t.startswith("top"))
        k = (pl.lit(n) if not t.endswith("pct") else (xn.count() * n / 100).ceil())
        return r <= k
    if t == "above":
        return xn > xn.mean()
    if t == "below":
        return xn < xn.mean()
    if t == "dup":
        return x.is_duplicated() & ~blank
    if t == "unique":
        return x.is_unique() & ~blank
    if t == "formula":
        e, _ = doc.compile(str(a or "=FALSE"))
        return e.cast(pl.Boolean, strict=False)
    if t in ("scale", "bars"):
        lo, hi = xn.min(), xn.max()
        return ((xn - lo) / pl.when(hi > lo).then(hi - lo).otherwise(1.0)).clip(0, 1)
    return pl.lit(False)


def evaluate(doc, rules) -> dict:
    """{rule index: Series indexed by row id} for the rules whose column still exists."""
    from autofilter import _base_lazy, _collect
    live = [(i, r) for i, r in enumerate(rules) if r.get("col") in doc.columns]
    if not live:
        return {}
    exprs = []
    for i, r in live:
        try:
            exprs.append(expr_for(doc, r).alias(f"__cf{i}"))
        except Exception:  # noqa: BLE001 - a broken rule just does nothing
            continue
    if not exprs:
        return {}
    lf = _base_lazy(doc)
    try:
        df = _collect(doc, lf.select([pl.col(RID)] + exprs).sort(RID))
    except pl.exceptions.PolarsError:              # one rule cannot be calculated: the others still work
        good = []
        for e in exprs:
            try:
                _collect(doc, lf.head(1000).select(e))
                good.append(e)
            except pl.exceptions.PolarsError:
                pass
        df = _collect(doc, lf.select([pl.col(RID)] + good).sort(RID))
    out = {}
    rid = df.get_column(RID)
    contiguous = rid.len() == 0 or (int(rid[0]) == 0 and int(rid[-1]) == rid.len() - 1)
    for i, _ in live:
        name = f"__cf{i}"
        if name in df.columns:
            s = df.get_column(name)
            out[i] = s if contiguous else pl.DataFrame({"r": rid, "v": s})
    return out


def lookup(res, rids):
    """Values of an evaluated rule for the given row ids (list)."""
    if isinstance(res, pl.DataFrame):
        m = dict(zip(res.get_column("r").to_list(), res.get_column("v").to_list()))
        return [m.get(r) for r in rids]
    n = res.len()
    idx = [r for r in rids if r < n]
    vals = res.gather(idx).to_list() if idx else []
    it = iter(vals)
    return [next(it) if r < n else None for r in rids]


def mix(c1: str, c2: str, t: float) -> str:
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(a[k] + (b[k] - a[k]) * t):02x}" for k in range(3))


def scale_color(colors, t):
    if t is None:
        return None
    if len(colors) == 2:
        return mix(colors[0], colors[1], t)
    return mix(colors[0], colors[1], t * 2) if t <= 0.5 else mix(colors[1], colors[2], (t - 0.5) * 2)


def describe(rule) -> str:
    label = TYPES.get(rule["type"], (rule["type"],))[0]
    a, b = rule.get("a"), rule.get("b")
    if rule["type"] == "between":
        return f"{label} {a} and {b}"
    if rule["type"] in ("top", "bottom", "toppct", "bottompct"):
        return label.replace("N", str(a))
    return f"{label} {a}" if a not in (None, "") else label
