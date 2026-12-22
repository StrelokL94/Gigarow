"""Tools for big tables: split a file, preview a join, group by date, clean / match company names.

Everything here works on a Document or a DiskDocument and reads the data as a stream, so it also works on
files that are far bigger than memory.
"""
from __future__ import annotations

import math
import os
import re

import polars as pl

from engine import RID, agg_exprs, as_text_expr, as_text_series, cast_expr, fit_sums, is_text


# ------------------------------------------------------------------ the data of a sheet as a lazy table
def lazy_source(doc, view_only=False) -> pl.LazyFrame:
    """The rows of the sheet (in the order shown; only the filtered rows when view_only) as a lazy frame."""
    if getattr(doc, "large", False):
        return doc._export_lf(view_only)
    cols, total, chunk = doc._export_source(view_only)
    return chunk(0, max(total, 1)).lazy() if total else pl.DataFrame({c: [] for c in cols}).lazy()


def _count(lf) -> int:
    return int(lf.select(pl.len()).collect().item())


_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_DEVICES = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)         # names Windows keeps for itself


def safe_name(text, fallback="part") -> str:
    s = _BAD.sub("_", "" if text is None else str(text)).strip(" .")[:80].strip(" .") or fallback
    return "_" + s if _DEVICES.fullmatch(s) else s


# ------------------------------------------------------------------ split a file
def _write(lf, path, fmt, sep=","):
    tmp = path + ".part"
    if fmt == "parquet":
        lf.sink_parquet(tmp)
    else:
        lf.sink_csv(tmp, separator=sep)
    os.replace(tmp, path)


def split_rows(doc, folder, rows=1_000_000, fmt="csv", view_only=False, base=None, sep=",", progress=None):
    """Write the sheet as files of `rows` rows each (name_001.csv, name_002.csv ...). Returns the paths."""
    if rows < 1:
        raise ValueError("Rows per file must be at least 1")
    os.makedirs(folder, exist_ok=True)
    lf = lazy_source(doc, view_only)
    total = _count(lf)
    parts = max(1, math.ceil(total / rows))
    base = safe_name(base or os.path.splitext(doc.title)[0], "data")
    ext = "parquet" if fmt == "parquet" else "csv"
    width = max(3, len(str(parts)))
    out = []
    for i in range(parts):
        p = os.path.join(folder, f"{base}_{i + 1:0{width}d}.{ext}")
        _write(lf.slice(i * rows, rows), p, fmt, sep)
        out.append(p)
        if progress:
            progress(i + 1, parts)
    return out


def split_by_column(doc, folder, column, fmt="csv", view_only=False, sep=",", max_parts=500, progress=None):
    """One file per distinct value of `column` (file name = the value). Returns the paths."""
    if column not in doc.columns:
        raise ValueError(f"No column called {column}")
    os.makedirs(folder, exist_ok=True)
    lf = lazy_source(doc, view_only)
    x = pl.col(column)
    blank = x.is_null() | (x.cast(pl.String) == "") if is_text(lf.collect_schema()[column]) else x.is_null()
    vals = lf.select(pl.when(~blank).then(x).alias(column)).unique().collect().get_column(column)
    text = as_text_series(vals).to_list()
    vals = vals.to_list()
    if len(vals) > max_parts:
        raise ValueError(f"“{column}” has {len(vals):,} different values – that would make too many files "
                         f"(the limit is {max_parts}). Pick a column with fewer values.")
    text = dict(zip(vals, text))
    vals.sort(key=lambda v: (v is None, str(v).lower(), str(v)))
    ext = "parquet" if fmt == "parquet" else "csv"
    used, out = set(), []
    for k, v in enumerate(vals):
        base = name = safe_name("(blank)" if v is None else text[v], "value")
        n = 1
        while name.lower() in used:                            # case-insensitive file systems
            n += 1
            name = f"{base}_{n}"
        used.add(name.lower())
        cond = blank if v is None else (x == v)
        p = os.path.join(folder, f"{name}.{ext}")
        _write(lf.filter(cond), p, fmt, sep)
        out.append(p)
        if progress:
            progress(k + 1, len(vals))
    return out


# ------------------------------------------------------------------ preview of a join
def join_preview(doc, other_path, left_key, right_key, how, opts=None, sample=15):
    """What a merge would do, without doing it: how many rows find a partner, duplicates, the size of the result
    and the first rows of it."""
    from largefile import convert_to_cache
    _R = RID
    cache, _ = convert_to_cache(other_path, opts)
    right = pl.scan_parquet(cache, glob=False).drop(_R)
    left = lazy_source(doc, False)
    ldt, rdt = left.collect_schema()[left_key], right.collect_schema()[right_key]
    if ldt != rdt:
        left = left.with_columns(as_text_expr(pl.col(left_key), ldt).alias(left_key))
        right = right.with_columns(as_text_expr(pl.col(right_key), rdt).alias(right_key))
    lk, rk = pl.col(left_key), pl.col(right_key)
    n_left, n_right = _count(left), _count(right)
    rcount = right.filter(rk.is_not_null()).group_by(right_key).agg(pl.len().alias("\x00n")) \
        .rename({right_key: "\x00k"})
    j = left.select(lk.alias("\x00k")).join(rcount, on="\x00k", how="left")
    st = j.select(pl.col("\x00n").is_not_null().sum().alias("matched"),
                  pl.col("\x00n").fill_null(0).cast(pl.Int64).sum().alias("pairs")).collect().row(0, named=True)
    matched, pairs = int(st["matched"]), int(st["pairs"])
    dup_keys = int(rcount.filter(pl.col("\x00n") > 1).select(pl.len()).collect().item())
    right_only = int(right.select(rk.alias("\x00k")).filter(pl.col("\x00k").is_not_null()).unique()
                     .join(left.select(lk.alias("\x00k")).unique(), on="\x00k", how="anti")
                     .select(pl.len()).collect().item())
    unmatched = n_left - matched
    if how == "inner":
        result = pairs
    elif how in ("left",):
        result = pairs + unmatched
    elif how in ("full", "outer"):
        result = pairs + unmatched + right_only
    elif how == "semi":
        result = matched
    elif how == "anti":
        result = unmatched
    else:
        result = pairs + unmatched
    head = left.join(right, left_on=left_key, right_on=right_key, how=how, suffix=" (2)", coalesce=True,
                     maintain_order="left_right" if how == "full" else "left") \
        .head(sample).collect() if how not in ("semi", "anti") else \
        left.join(right, left_on=left_key, right_on=right_key, how=how, maintain_order="left").head(sample).collect()
    return {"left_rows": n_left, "right_rows": n_right, "matched": matched, "unmatched": unmatched,
            "right_only_keys": right_only, "duplicate_keys_in_other": dup_keys, "result_rows": result,
            "sample": head}


# ------------------------------------------------------------------ group by a date
PERIODS = {"Day": "1d", "Week": "1w", "Month": "1mo", "Quarter": "1q", "Year": "1y"}
AGGS = ("sum", "mean", "count", "min", "max")


def _as_date(col, dtype):
    c = pl.col(col)
    if dtype == pl.Date:
        return c
    if dtype == pl.Datetime or isinstance(dtype, pl.Datetime):
        return c.dt.date()
    return cast_expr(col, "Date", dtype)


def period_summary(doc, date_col, period="Month", aggs=(), fill_gaps=False, view_only=False):
    """Totals per day / week / month / quarter / year. aggs: [(column, 'sum'|'mean'|'count'|'min'|'max'), ...]."""
    if period not in PERIODS:
        raise ValueError(f"Period must be one of {', '.join(PERIODS)}")
    lf = lazy_source(doc, view_only)
    sch = lf.collect_schema()
    if date_col not in sch:
        raise ValueError(f"No column called {date_col}")
    d = _as_date(date_col, sch[date_col])
    exprs = [pl.len().alias("Rows")]
    for col, how in aggs:
        if how not in AGGS or col not in sch:
            raise ValueError(f"Unknown summary {how} of {col}")
        fn = {"sum": "Sum", "mean": "Average", "count": "Count", "min": "Min", "max": "Max"}[how]
        if how in ("min", "max") and is_text(sch[col]):           # numbers stored as text
            from formula import _textnum
            x = _textnum(pl.col(col))
            exprs.append((x.min() if how == "min" else x.max()).alias(f"{how.title()} of {col}"))
        else:
            exprs += agg_exprs(fn, col, sch[col], f"{how.title()} of {col}")
    out = fit_sums(lf.with_columns(d.dt.truncate(PERIODS[period]).alias("\x00p")).filter(pl.col("\x00p").is_not_null())
                   .group_by("\x00p").agg(exprs).sort("\x00p").collect()).rename({"\x00p": "Period"})
    bad = _count(lf) - int(out["Rows"].sum()) if out.height else _count(lf)
    if fill_gaps and out.height > 1:
        lo, hi = out["Period"].min(), out["Period"].max()
        full = pl.DataFrame({"Period": pl.date_range(lo, hi, interval=PERIODS[period], eager=True)})
        out = full.join(out, on="Period", how="left").with_columns(
            [pl.col(c).fill_null(0) for c in out.columns if c == "Rows" or c.startswith("Count of ")])
    out.attrs = getattr(out, "attrs", {})
    return out, bad


# ------------------------------------------------------------------ company / person names
_SUFFIXES = ("ltd", "limited", "llc", "inc", "incorporated", "corp", "corporation", "co", "company", "gmbh", "ag",
             "sa", "sl", "slu", "srl", "spa", "bv", "nv", "plc", "ltda", "sarl", "sas", "oy", "ab", "as", "aps",
             "kg", "llp", "lp", "pte", "pty", "bhd", "sdn", "ou", "sp", "zoo", "kft", "sro", "doo", "ood", "ead",
             "eood", "ad", "oyj", "asa", "se", "eg", "ev", "kk", "the")
_SUFFIX_RE = r"(?:^|\s)(?:" + "|".join(_SUFFIXES) + r")$"
_PREFIX_RE = r"^(?:the)\s"


def name_key_expr(expr: pl.Expr) -> pl.Expr:
    """Names written differently get the same key: no accents, case or punctuation, '&' = 'and',
    and the legal form (Ltd, GmbH, S.A. ...) taken off the end."""
    e = (expr.cast(pl.String).str.normalize("NFKD").str.replace_all(r"\p{M}", "").str.to_lowercase()
         .str.replace_all(r"&", " and ").str.replace_all(r"[^\p{L}\p{N}\s]", "")
         .str.replace_all(r"\s+", " ").str.strip_chars())
    for _ in range(3):
        e = e.str.replace(_SUFFIX_RE, "").str.strip_chars()
    return e.str.replace(_PREFIX_RE, "").str.strip_chars()


def name_key(text) -> str:
    return pl.select(name_key_expr(pl.lit(text))).item() or ""


def similar_names(doc, column, view_only=False, limit=100_000):
    """Groups of values that are the same name written differently (Acme Ltd. / ACME LIMITED / Acme, Ltd)."""
    lf = lazy_source(doc, view_only)
    t = lf.select(pl.col(column).cast(pl.String).alias("v")).filter(pl.col("v").is_not_null() & (pl.col("v") != ""))
    t = t.group_by("v").agg(pl.len().alias("n")).with_columns(name_key_expr(pl.col("v")).alias("k"))
    g = t.filter(pl.col("k") != "").group_by("k").agg(
        pl.len().alias("Spellings"), pl.col("n").sum().alias("Rows"),
        pl.col("v").sort_by(["n", "v"], descending=[True, False]).head(4).alias("ex")).filter(pl.col("Spellings") > 1) \
        .sort(["Rows", "k"], descending=[True, False]).head(limit).collect()
    return g.select(pl.col("k").alias("Clean name"), "Spellings", "Rows",
                    pl.col("ex").list.join("  |  ").alias("Written as"))


def fuzzy_lookup(left_doc, left_col, right_doc, right_col, return_cols=(), typo_ratio=0.0, max_distinct=200_000,
                 view_only=False):
    """For every distinct name in `left_col` find its partner in `right_col` of another sheet.
    Exact after cleaning first; with typo_ratio > 0 (e.g. 0.9) the leftovers are matched by similarity."""
    left = lazy_source(left_doc, view_only).select(pl.col(left_col).cast(pl.String).alias("Name")) \
        .filter(pl.col("Name").is_not_null() & (pl.col("Name") != "")).group_by("Name").agg(pl.len().alias("Rows"))
    # the columns that come along keep their names, unless the result has one like that already
    back, taken = {}, {"Name", "Rows", "Match", "Score", "\x00k"}
    for c in dict.fromkeys(return_cols):
        if c != right_col:
            back[c], k = c, 2
            while back[c] in taken:
                back[c], k = f"{c} ({k})", k + 1
            taken.add(back[c])
    right = lazy_source(right_doc, False).select(
        pl.col(right_col).cast(pl.String).alias("Match"), *[pl.col(c).alias(n) for c, n in back.items()],
        name_key_expr(pl.col(right_col)).alias("\x00k")).filter(pl.col("\x00k") != "") \
        .unique(subset="\x00k", keep="first", maintain_order=True)
    ldf = left.with_columns(name_key_expr(pl.col("Name")).alias("\x00k")).collect()
    if ldf.height > max_distinct:
        raise ValueError(f"{ldf.height:,} different names – the limit is {max_distinct:,}. Filter the sheet first.")
    rdf = right.collect()
    out = ldf.join(rdf, on="\x00k", how="left")
    out = out.with_columns(pl.when(pl.col("Match").is_not_null()).then(pl.lit(1.0)).alias("Score"))
    if typo_ratio and typo_ratio > 0:
        out = _typo_pass(out, rdf, typo_ratio)
    return out.select(["Name", "Rows", "Match", "Score", *back.values()]).sort(["Rows", "Name"], descending=[True, False])


def _similarity(a, b):
    try:
        from rapidfuzz import fuzz
        return fuzz.ratio(a, b) / 100.0
    except Exception:  # noqa: BLE001
        import difflib
        return difflib.SequenceMatcher(None, a, b).ratio()


def _typo_pass(out, rdf, ratio, cap=2000):
    """Match what is still unmatched to the most similar clean name that starts with the same two letters."""
    blocks = {}
    for k in rdf.get_column("\x00k").to_list():
        blocks.setdefault(k[:2], []).append(k)
    rindex = {r["\x00k"]: r for r in rdf.to_dicts()}
    keys, rows = out.get_column("\x00k").to_list(), out.to_dicts()
    for i, (k, row) in enumerate(zip(keys, rows)):
        if row.get("Match") is not None or not k:
            continue
        best, best_s = None, ratio
        for cand in blocks.get(k[:2], [])[:cap]:
            if 2 * min(len(cand), len(k)) / (len(cand) + len(k)) < ratio:
                continue
            s = _similarity(k, cand)
            if s >= best_s:
                best, best_s = cand, s
        if best is not None:
            r = rindex[best]
            row.update({c: v for c, v in r.items() if c != "\x00k"}, Score=round(best_s, 3))
            rows[i] = row
    return pl.DataFrame(rows, schema=out.schema, infer_schema_length=None) if rows else out


# ------------------------------------------------------------------ memory / time warning
def memory_warning(rows, cols, what="This", factor=48, free=None):
    """A sentence to show before a heavy action when it probably does not fit in the free memory, else ''."""
    if free is None:
        from largefile import available_ram_bytes
        free = available_ram_bytes()
    need = int(rows) * max(1, int(cols)) * factor
    if need < 0.6 * free:
        return ""
    gb = lambda b: f"{b / 1024 ** 3:.1f} GB"  # noqa: E731
    return (f"{what} may need about {gb(need)} of memory and about {gb(free)} is free. "
            f"It may be slow or fail. Filter the rows or remove columns first to make it lighter.")
