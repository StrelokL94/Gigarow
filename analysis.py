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


# ------------------------------------------------------------------ data quality report
_BATCH = 12          # columns per pass: keeps memory flat on files with hundreds of columns


def quality(doc, progress=None) -> pl.DataFrame:
    """One row per column: empty cells, distinct values (approximate), odd spacing, numbers stored as text,
    min / max and notes about what looks wrong. Streams over the data in small batches of columns."""
    lf = _base_lazy(doc)
    cols = list(doc.columns)
    total = int(_collect(doc, lf.select(pl.len())).item())
    rows = []
    for k in range(0, len(cols), _BATCH):
        part = cols[k:k + _BATCH]
        exprs = []
        for i, c in enumerate(part):
            x, dt = pl.col(c), doc.schema[c]
            txt = is_text(dt)
            blank = (x.is_null() | (x.str.strip_chars() == "")) if txt else x.is_null()
            exprs += [blank.sum().alias(f"{i}_blank"),
                      (x.n_unique() if total <= 2_000_000 else x.approx_n_unique()).alias(f"{i}_distinct")]
            if txt:
                s_ = x.str.strip_chars()
                exprs += [(x.is_not_null() & (x != s_)).sum().alias(f"{i}_spaces"),
                          ((~blank) & s_.cast(pl.Float64, strict=False).is_not_null()).sum().alias(f"{i}_numtext"),
                          x.str.len_chars().min().alias(f"{i}_minlen"), x.str.len_chars().max().alias(f"{i}_maxlen"),
                          x.min().alias(f"{i}_min"), x.max().alias(f"{i}_max")]
            elif is_numeric(dt):
                exprs += [x.min().alias(f"{i}_min"), x.max().alias(f"{i}_max"), x.mean().alias(f"{i}_mean"),
                          (x < 0).sum().alias(f"{i}_neg")]
            else:
                exprs += [x.min().alias(f"{i}_min"), x.max().alias(f"{i}_max")]
        r = _collect(doc, lf.select(exprs)).row(0, named=True)
        for i, c in enumerate(part):
            dt = doc.schema[c]
            blank, dist = int(r[f"{i}_blank"] or 0), int(r[f"{i}_distinct"] or 0)
            filled = total - blank
            notes = []
            if total and blank == total:
                notes.append("empty column")
            elif filled and dist <= 1:
                notes.append("same value in every row")
            if total and blank / total > 0.5 and blank < total:
                notes.append(f"{blank / total:.0%} empty")
            if is_text(dt):
                sp, nt = int(r[f"{i}_spaces"] or 0), int(r[f"{i}_numtext"] or 0)
                if sp:
                    notes.append(f"{sp:,} with extra spaces")
                if filled and nt == filled:
                    notes.append("numbers stored as text")
                elif nt:
                    notes.append(f"{nt:,} numbers mixed with text")
            elif is_numeric(dt) and int(r.get(f"{i}_neg") or 0):
                notes.append(f"{int(r[f'{i}_neg']):,} negative")
            rows.append({"Column": c, "Type": str(dt), "Rows": total, "Empty": blank,
                         "Empty %": round(100 * blank / total, 1) if total else 0.0,
                         "Distinct": dist, "Lowest": None if r[f"{i}_min"] is None else fmt_value(r[f"{i}_min"]),
                         "Highest": None if r[f"{i}_max"] is None else fmt_value(r[f"{i}_max"]),
                         "Notes": "; ".join(notes)})
        if progress:
            progress(min(k + _BATCH, len(cols)), len(cols))
    out = pl.DataFrame(rows, schema={"Column": pl.String, "Type": pl.String, "Rows": pl.Int64, "Empty": pl.Int64,
                                     "Empty %": pl.Float64, "Distinct": pl.Int64, "Lowest": pl.String,
                                     "Highest": pl.String, "Notes": pl.String})
    return out


def duplicate_rows(doc) -> int:
    """Number of rows that repeat an earlier row exactly (compared through a hash of all columns)."""
    lf = _base_lazy(doc).drop(RID)
    h = _collect(doc, lf.select(pl.struct(pl.all()).hash().alias("h")).select(
        pl.len().alias("n"), pl.col("h").n_unique().alias("u"))).row(0)
    return int(h[0] - h[1])


# ------------------------------------------------------------------ random sample
def sample(doc, n=100_000, seed=1) -> pl.DataFrame:
    """About n rows picked at random (the same rows for the same seed), read in one streaming pass."""
    lf = _base_lazy(doc)
    total = int(_collect(doc, lf.select(pl.len())).item())
    if total <= n:
        return _collect(doc, lf.drop(RID))
    p = min(1.0, n / total * 1.15 + 5 * (n ** 0.5) / total)
    limit = int(p * 2 ** 64) - 1
    out = _collect(doc, lf.filter(pl.col(RID).hash(seed=seed) <= limit).drop(RID).head(n))
    return out


def column_quality(doc, n=10_000):
    """Like Power Query's column quality: per column the share of valid, empty and "error" values among the first
    n rows shown. An error is a value that does not fit the column: text in a column whose other values are numbers
    or dates."""
    from bigtools import lazy_source
    df = lazy_source(doc, view_only=True).head(n).collect()
    out = {}
    h = df.height
    if not h:
        return out
    for c in df.columns:
        s = df.get_column(c)
        if s.dtype == pl.String:
            t = s.str.strip_chars()
            empty = int((s.is_null() | (t == "")).sum())
            filled = h - empty
            num = t.str.replace_all(r"[\s,]", "").cast(pl.Float64, strict=False).is_not_null()
            date = t.str.to_date(strict=False).is_not_null() | t.str.to_date("%d/%m/%Y", strict=False).is_not_null()
            fits = int((num | date).sum())
            bad = filled - fits if filled and fits >= 0.8 * filled else 0
        else:
            empty = int(s.is_null().sum())
            bad = int(s.is_infinite().sum()) if s.dtype.is_float() else 0
        out[c] = ((h - empty - bad) / h, empty / h, bad / h)
    return out
