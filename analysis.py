"""Analysis tools (no GUI): column profile, similar spellings, comparing two tables, SQL, pivot tables."""
from __future__ import annotations

import difflib
import re
import unicodedata

import polars as pl

from autofilter import _base_lazy, _collect
from engine import RID, fmt_value, is_numeric, is_text

AGGS = {"Sum": "sum", "Count": "count", "Average": "mean", "Min": "min", "Max": "max", "Distinct count": "n_unique",
        "Median": "median"}


def _lazy(doc):
    return _base_lazy(doc).drop(RID)


# ------------------------------------------------------------------ profile
def profile(doc, col, bins=20) -> dict:
    lf = _base_lazy(doc)
    x = pl.col(col)
    dt = doc.schema[col]
    blank = x.is_null() | (x.cast(pl.String) == "") if is_text(dt) else x.is_null()
    base = _collect(doc, lf.select(pl.len().alias("rows"), blank.sum().alias("blanks"),
                                   x.n_unique().alias("distinct"))).row(0, named=True)
    out = {"column": col, "type": str(dt), **base}
    top = _collect(doc, lf.filter(~blank).group_by(col).agg(pl.len().alias("n"))
                   .sort(["n", col], descending=[True, False]).head(10))
    out["top"] = [(fmt_value(v), int(n)) for v, n in top.iter_rows()]
    if is_numeric(dt):
        st = _collect(doc, lf.select(x.min().alias("min"), x.max().alias("max"), x.mean().alias("mean"),
                                     x.median().alias("median"), x.std().alias("std"), x.sum().alias("sum"))).row(0, named=True)
        out["stats"] = st
        lo, hi = st["min"], st["max"]
        if lo is not None and hi is not None and hi > lo:
            w = (hi - lo) / bins
            b = (((x - lo) / w).floor().clip(0, bins - 1)).cast(pl.Int64).alias("b")
            h = _collect(doc, lf.filter(x.is_not_null()).select(b).group_by("b").agg(pl.len().alias("n")))
            counts = [0] * bins
            for k, n in h.iter_rows():
                counts[int(k)] = int(n)
            out["hist"] = {"lo": lo, "hi": hi, "counts": counts}
    elif str(dt).startswith(("Date", "Datetime")):
        st = _collect(doc, lf.select(x.min().alias("min"), x.max().alias("max"))).row(0, named=True)
        out["stats"] = st
    else:
        ln = x.cast(pl.String).str.len_chars()
        out["stats"] = _collect(doc, lf.select(ln.min().alias("shortest"), ln.max().alias("longest"),
                                               ln.mean().alias("average length"))).row(0, named=True)
    return out


# ------------------------------------------------------------------ similar spellings
def norm_key(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^\w]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def similar_groups(doc, col, cutoff=0.82, limit=20000) -> list[dict]:
    """Groups of values that are probably the same thing written differently
    ('Madrid', 'madrid ', 'MADRID', 'Madird'). Each group: canonical = the most frequent spelling."""
    lf = _base_lazy(doc)
    vc = _collect(doc, lf.select(pl.col(col).cast(pl.String)).drop_nulls().group_by(col)
                  .agg(pl.len().alias("n")).sort("n", descending=True).head(limit))
    vals = [(v, int(n)) for v, n in vc.iter_rows() if v != ""]
    by_key: dict[str, list] = {}
    for v, n in vals:
        by_key.setdefault(norm_key(v), []).append((v, n))
    keys = list(by_key)
    # merge keys that are close (typos), only when the list is small enough to compare
    parent = {k: k for k in keys}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k
    if len(keys) <= 4000:
        weight = {k: sum(n for _, n in by_key[k]) for k in keys}
        order = sorted(keys, key=lambda k: -weight[k])
        for i, k in enumerate(order):
            if len(k) < 4:
                continue
            for m in difflib.get_close_matches(k, order[:i], n=1, cutoff=cutoff):
                parent[find(k)] = find(m)
                break
    groups: dict[str, list] = {}
    for k in keys:
        groups.setdefault(find(k), []).extend(by_key[k])
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: -m[1])
        out.append({"canonical": members[0][0], "members": members})
    out.sort(key=lambda g: -sum(n for _, n in g["members"]))
    return out


# ------------------------------------------------------------------ compare two tables
def compare(doc_a, doc_b, keys, cols=None, show_same=False) -> pl.DataFrame:
    """Rows of A and B matched by the key columns. Status: Added (only in B), Removed (only in A),
    Changed (some compared column differs), Same."""
    a, b = _lazy(doc_a), _lazy(doc_b)
    common = [c for c in doc_a.columns if c in doc_b.columns and c not in keys]
    cols = [c for c in (cols or common) if c in common]
    a = a.select(keys + cols).with_columns(pl.lit(True).alias("__in_a"))
    b = b.select(keys + cols).with_columns(pl.lit(True).alias("__in_b"))
    cast = [pl.col(k).cast(pl.String) for k in keys]
    j = a.with_columns(cast).join(b.with_columns(cast), on=keys, how="full", coalesce=True, suffix=" (B)")
    diffs = [(pl.col(c).cast(pl.String).fill_null("\0") != pl.col(f"{c} (B)").cast(pl.String).fill_null("\0"))
             for c in cols]
    changed_list = pl.concat_str([pl.when(d).then(pl.lit(c + ", ")).otherwise(pl.lit("")) for d, c in zip(diffs, cols)]) \
        if cols else pl.lit("")
    status = (pl.when(pl.col("__in_a").is_null()).then(pl.lit("Added"))
              .when(pl.col("__in_b").is_null()).then(pl.lit("Removed"))
              .when(pl.any_horizontal(diffs) if cols else pl.lit(False)).then(pl.lit("Changed"))
              .otherwise(pl.lit("Same")))
    out = j.with_columns(status.alias("Status"),
                         changed_list.str.strip_chars_end(", ").alias("Changed columns"))
    order = ["Status"] + keys + ["Changed columns"]
    for c in cols:
        order += [c, f"{c} (B)"]
    out = out.select(order)
    if not show_same:
        out = out.filter(pl.col("Status") != "Same")
    rank = pl.col("Status").replace_strict({"Changed": 0, "Added": 1, "Removed": 2, "Same": 3}, return_dtype=pl.Int8)
    return _collect(doc_a, out.with_columns(rank.alias("__r")).sort(["__r"] + keys).drop("__r"))


def compare_summary(df: pl.DataFrame) -> dict:
    if not df.height:
        return {}
    return dict(df.group_by("Status").agg(pl.len()).iter_rows())


# ------------------------------------------------------------------ SQL
def table_name(title: str, used: set) -> str:
    base = re.sub(r"\W+", "_", norm_key(title.rsplit(".", 1)[0]) or "sheet").strip("_") or "sheet"
    if base[0].isdigit():
        base = "t_" + base
    name, k = base, 1
    while name in used:
        k += 1
        name = f"{base}_{k}"
    used.add(name)
    return name


def run_sql(query: str, tables: dict, limit: int | None = None) -> pl.DataFrame:
    """tables: {name: document}. Standard SQL (SELECT … FROM … JOIN … WHERE … GROUP BY … ORDER BY)."""
    ctx = pl.SQLContext()
    for name, doc in tables.items():
        ctx.register(name, _lazy(doc))
    lf = ctx.execute(query, eager=False)
    if limit:
        lf = lf.head(limit)
    return lf.collect()


# ------------------------------------------------------------------ pivot
def pivot(doc, rows, columns, values, totals=True, limit_cols=500) -> pl.DataFrame:
    """rows / columns: column names; values: [(column, aggregation label)]."""
    if not values:
        values = [(rows[0] if rows else doc.columns[0], "Count")]
    lf = _lazy(doc)
    aggs, names = [], []
    for c, how in values:
        fn = AGGS.get(how, "sum")
        nm = f"{how} of {c}"
        e = pl.col(c)
        e = e.count() if fn == "count" else getattr(e, fn)()
        aggs.append(e.alias(nm))
        names.append(nm)
    keys = list(rows) + list(columns)
    if not keys:
        return _collect(doc, lf.select(aggs))
    g = _collect(doc, lf.group_by(keys).agg(aggs))
    if columns:
        n_cols = g.select(pl.struct(columns).n_unique()).item()
        if n_cols > limit_cols:
            raise ValueError(f"The column field has {n_cols:,} different values – too many columns "
                             f"(maximum {limit_cols}). Put it in Rows instead.")
        g = g.sort(columns, nulls_last=True)       # column order of the pivot = sorted values
        g = g.with_columns([pl.col(c).cast(pl.String).fill_null("(blank)") for c in columns])
        if len(columns) > 1:
            g = g.with_columns(pl.concat_str([pl.col(c) for c in columns], separator=" | ").alias("__colkey"))
            on = "__colkey"
        else:
            on = columns[0]
        g = g.pivot(on=on, index=rows or None, values=names, aggregate_function="first") if rows else \
            g.select([on] + names).pivot(on=on, values=names, aggregate_function="first")
    if rows:
        g = g.sort(rows, nulls_last=True)
    if totals and rows:
        num = [c for c, t in zip(g.columns, g.dtypes) if c not in rows and t.is_numeric()]
        if num:
            total = {c: None for c in g.columns}
            for c in num:
                total[c] = g.get_column(c).sum()
            total[rows[0]] = "Grand total"
            g = pl.concat([g.with_columns(pl.col(rows[0]).cast(pl.String)),
                           pl.DataFrame([total], schema={c: (pl.String if c == rows[0] else t) for c, t in
                                                         zip(g.columns, g.with_columns(pl.col(rows[0]).cast(pl.String)).dtypes)})],
                          how="vertical_relaxed")
    return g
