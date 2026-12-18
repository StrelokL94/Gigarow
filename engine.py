"""
Gigarow data engine (no GUI code here).

The whole table lives in a Polars DataFrame ("base") that always stays in
original row order and carries a hidden row-id column.  Sorting and filtering
never copy the data: they only produce an index of row ids (the "view").
Cell edits go into a small overlay dict and are written into the columns in
one vectorised batch.  Every heavy operation (load, save, sort, filter,
formulas, group-by, find, join) is executed by Polars on all CPU cores.
"""
from __future__ import annotations

import codecs
import cellstyle
import lookupindex
import io
import csv
import datetime as _dt
import os
import re
from collections import defaultdict
from dataclasses import dataclass

import polars as pl

from formula import FormulaError, compile_formula, is_spill_formula, shown_formula, spill_owner, spill_part
from recipes import recorded
from cellrefs import has_relative_rows, remap_columns, shared_key, shift_formula

RID = "__rid__"
MAX_UNDO = 30

TRUE_WORDS = {"true", "1", "yes", "y", "x"}
FALSE_WORDS = {"false", "0", "no", "n"}

TYPE_CHOICES = ["Text", "Integer", "Decimal", "Decimal (comma: 1.234,56)", "Date", "Datetime", "Boolean"]

AGG_FUNCS = {
    "Sum": lambda e: e.sum(),
    "Average": lambda e: e.mean(),
    "Count": lambda e: e.count(),
    "Count distinct": lambda e: e.n_unique(),
    "Min": lambda e: e.min(),
    "Max": lambda e: e.max(),
    "Median": lambda e: e.median(),
    "Std dev": lambda e: e.std(),
    "First": lambda e: e.first(),
    "Last": lambda e: e.last(),
}
ROWS_COL = "(number of rows)"

JOIN_HOWS = {
    "Left – keep every row of this sheet": "left",
    "Inner – only rows that match": "inner",
    "Full – all rows from both files": "full",
    "Semi – keep rows that have a match (no new columns)": "semi",
    "Anti – keep rows WITHOUT a match": "anti",
}


# --------------------------------------------------------------------------- formatting
def fmt_value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v in (float("inf"), float("-inf")):
            return "#DIV/0!"
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return f"{v:.10g}"
    if isinstance(v, _dt.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S") if not v.microsecond else v.isoformat(sep=" ")
    if isinstance(v, _dt.date):
        return v.isoformat()
    return str(v)


def as_text_series(ser: pl.Series) -> pl.Series:
    """Values as the sheet shows them: 84 not '84.0', TRUE not 'true', dates as yyyy-mm-dd."""
    t = ser.dtype
    if t == pl.String:
        return ser
    if t.is_float():
        whole = ser.is_finite() & (ser.round(0) == ser) & (ser.abs() < 1e15)
        inf = ser.is_infinite()
        return pl.select(pl.when(whole).then(ser.cast(pl.Int64, strict=False).cast(pl.String))
                         .when(inf).then(pl.lit("#DIV/0!"))
                         .otherwise(ser.cast(pl.String)).alias(ser.name)).to_series()
    if t == pl.Boolean:
        return pl.select(pl.when(ser).then(pl.lit("TRUE")).when(~ser).then(pl.lit("FALSE"))
                         .otherwise(pl.lit(None, pl.String)).alias(ser.name)).to_series()
    return ser.cast(pl.String, strict=False)


def as_text_expr(e: pl.Expr, dtype) -> pl.Expr:
    """Lazy version of as_text_series for a column of a known non-text type."""
    if dtype == pl.String:
        return e
    if dtype == pl.Boolean:
        return pl.when(e).then(pl.lit("TRUE")).when(~e).then(pl.lit("FALSE")).otherwise(pl.lit(None, pl.String))
    t = e.cast(pl.String, strict=False)
    if dtype.is_float():
        t = t.str.replace(r"^(-?\d+)\.0$", "${1}")
    return t


def is_numeric(dtype) -> bool:
    return dtype.is_numeric()


def is_text(dtype) -> bool:
    return dtype == pl.String or dtype == pl.Categorical


# --------------------------------------------------------------------------- loading
@dataclass
class LoadOptions:
    separator: str | None = None      # None = auto-detect
    has_header: bool = True
    all_text: bool = False
    encoding: str | None = None       # None = auto (utf8 / windows-1252)
    decimal_comma: bool = False
    parse_dates: bool = True


def _sample(path, n=1 << 20) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


def detect_encoding(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf8-lossy"
    try:
        raw.decode("utf-8")
        return "utf8-lossy"
    except UnicodeDecodeError as e:
        if e.start >= len(raw) - 4:      # cut in the middle of a character
            return "utf8-lossy"
        return "windows-1252"


def sniff_delimiter(text: str) -> str:
    """Pick the delimiter that splits the sample into the same number of fields on (almost) every line.
    Commas inside text or decimal commas no longer fool the guess on semicolon files."""
    from collections import Counter
    lines = [ln for ln in text.splitlines()[:200] if ln.strip()]
    if len(lines) > 2:
        lines = lines[:-1]                       # the last line may be cut in the middle
    if not lines:
        return ","
    best, best_key = None, None
    for d in ",;\t|":
        if d not in lines[0]:
            continue
        try:
            counts = [len(r) for r in csv.reader(lines, delimiter=d)]
        except csv.Error:
            continue
        mode, freq = Counter(counts).most_common(1)[0]
        if mode < 2:
            continue
        head_ok = counts[0] == mode
        key = (round(freq / len(counts), 2), head_ok, mode)
        if best_key is None or key > best_key:
            best, best_key = d, key
    if best is not None:
        return best
    try:
        return csv.Sniffer().sniff("\n".join(lines), delimiters=",;\t|").delimiter
    except csv.Error:
        return max(",;\t|", key=lines[0].count) if any(c in lines[0] for c in ",;\t|") else ","


def peek_columns(path):
    """Column names of a file without loading it."""
    if path.lower().endswith((".parquet", ".pq")):
        return list(pl.read_parquet_schema(path))
    raw = _sample(path, 1 << 16)
    enc = detect_encoding(raw)
    sep = sniff_delimiter(raw.decode("utf-8" if "utf8" in enc else enc, errors="replace"))
    return pl.read_csv(path, n_rows=20, separator=sep, encoding=enc, truncate_ragged_lines=True,
                       infer_schema=False).columns


PREVIEW_BYTES = 8 << 20


def _preview_bytes(path: str, enc: str, limit: int = PREVIEW_BYTES) -> bytes | None:
    """The first ~8 MB of a text file as UTF-8, cut after the last complete line.
    None when the file is small enough to read directly."""
    if os.path.getsize(path) <= limit:
        return None
    pyenc = "utf-8" if enc.lower().replace("-", "").startswith("utf8") else enc
    with open(path, "rb") as f:
        raw = f.read(limit)
    text = codecs.getincrementaldecoder(pyenc)(errors="replace").decode(raw, final=False)
    cut = text.rfind("\n")
    if cut > 0:
        text = text[:cut + 1]
    return text.lstrip("\ufeff").encode("utf-8")


def _head_bytes(path, rows, cap=96_000_000):
    """The first `rows` lines of a file (whole lines only, at most `cap` bytes)."""
    out, n, size = [], 0, 0
    with open(path, "rb") as f:
        while True:
            line = f.readline(cap)         # a limit, so a file without line breaks cannot fill the memory
            if not line:
                break
            out.append(line)
            n += 1
            size += len(line)
            if n > rows or size > cap:
                break
    return b"".join(out)


def sample_rows(src, sep=","):
    """How many rows to sample: more for narrow files, fewer for very wide ones."""
    try:
        with open(src, "rb") as f:
            ncols = max(1, f.readline().count(sep.encode()) + 1)
    except Exception:  # noqa: BLE001
        ncols = 50
    return int(min(200_000, max(20_000, 6_000_000 // ncols))), ncols


def fast_schema(src, kw, parse_dates=True, rows=None):
    """Cheap schema guess: types from the first `rows` lines (fast), date columns found on a tiny sample
    only (date sniffing is single-threaded and very slow on wide files). Returns None to use normal inference."""
    base = {k: kw[k] for k in ("separator", "has_header", "encoding", "truncate_ragged_lines", "decimal_comma") if k in kw}
    if not isinstance(src, str):
        return None
    try:
        if rows is None:
            rows = sample_rows(src, kw.get("separator", ","))[0]
        head = _head_bytes(src, rows)
        sch = dict(pl.read_csv(io.BytesIO(head), infer_schema_length=rows, try_parse_dates=False, **base).schema)
        if parse_dates and any(t == pl.String for t in sch.values()):
            small = _head_bytes(src, 300)
            for c, t in pl.read_csv(io.BytesIO(small), infer_schema_length=300, try_parse_dates=True, **base).schema.items():
                if t in (pl.Date, pl.Datetime) and sch.get(c) == pl.String:
                    sch[c] = t
        return sch
    except Exception:  # noqa: BLE001
        return None


def read_table(path: str, opts: LoadOptions | None = None, n_rows: int | None = None):
    """Read CSV/TSV/Parquet with all cores. Returns (DataFrame, info dict). n_rows: preview only."""
    opts = opts or LoadOptions()
    info = {"separator": ",", "encoding": "utf8", "note": ""}
    if path.lower().endswith((".parquet", ".pq")):
        return pl.read_parquet(path, n_rows=n_rows), info
    raw = _sample(path)
    enc = opts.encoding or detect_encoding(raw)
    sep = opts.separator or sniff_delimiter(raw.decode("utf-8" if "utf8" in enc else enc, errors="replace"))
    info.update(separator=sep, encoding=enc)
    kw = dict(
        separator=sep, has_header=opts.has_header, encoding=enc, low_memory=False,
        truncate_ragged_lines=True, try_parse_dates=opts.parse_dates and not opts.all_text,
    )
    if n_rows:
        kw["n_rows"] = n_rows
    if opts.all_text:
        kw["infer_schema"] = False
    else:
        kw["infer_schema_length"] = 20000
    if opts.decimal_comma and sep != ",":
        kw["decimal_comma"] = True
    src = path
    if not opts.all_text and not n_rows:
        _sch = fast_schema(path, kw, opts.parse_dates)
        if _sch:
            kw["schema"] = _sch
            kw["try_parse_dates"] = False
            kw.pop("infer_schema_length", None)
    if n_rows:
        # Preview: read only the start of the file. Polars decodes non-UTF-8 files completely in memory,
        # which froze the window for minutes on multi-GB files.
        head = _preview_bytes(path, enc)
        if head is not None:
            src = head
            kw["encoding"] = "utf8-lossy"
    try:
        df = pl.read_csv(io.BytesIO(src) if isinstance(src, bytes) else src, **kw)
    except Exception as first_error:  # type guess failed further down the file -> safe text mode
        if "schema" in kw and sample_rows(path, sep)[1] <= 60:
            try:  # narrow file: the old full inference is cheap, keeps real types
                k2 = dict(kw); k2.pop("schema"); k2.update(infer_schema_length=50000, try_parse_dates=opts.parse_dates)
                return pl.read_csv(path, **k2), info
            except Exception:  # noqa: BLE001
                pass
        kw.update(infer_schema=False, try_parse_dates=False)
        kw.pop("infer_schema_length", None)
        kw.pop("decimal_comma", None)
        kw.pop("schema", None)
        df = pl.read_csv(io.BytesIO(src) if isinstance(src, bytes) else src, **kw)
        info["note"] = f"Some columns had mixed types, so everything was loaded as text " \
                       f"(change types with Data ▸ Change type).  Detail: {str(first_error)[:200]}"
    return df, info


# --------------------------------------------------------------------------- value coercion for edits
def _coerce(vals, dtype):
    """Turn user-typed values into a Series of `dtype` (or a wider type)."""
    strs = []
    for v in vals:
        if v is None or (isinstance(v, str) and v == ""):
            strs.append(None)
        else:
            strs.append(v if isinstance(v, str) else fmt_value(v))
    ser = pl.Series("v", strs, dtype=pl.String)
    if is_text(dtype):
        return ser.cast(dtype) if dtype != pl.String else ser, dtype
    if dtype.is_numeric():
        cleaned = pl.Series("v", [s.strip().replace(",", ".") if s and "," in s and "." not in s
                                  else (s.strip() if s else s) for s in strs], dtype=pl.String)
        for target in (dtype, pl.Float64):
            try:
                return cleaned.cast(target, strict=True), target
            except Exception:
                pass
        # 1.234,56  1,234.56  12%  5,50 €  as people write them
        from formula import text_to_number
        loc = ser.to_frame("v").select(text_to_number(pl.col("v")).alias("v")).to_series()
        if loc.null_count() == ser.null_count():
            for target in (dtype, pl.Float64):
                try:
                    return loc.cast(target, strict=True), target
                except Exception:
                    pass
        return ser, pl.String
    if dtype == pl.Boolean:
        out = []
        for s in strs:
            if s is None:
                out.append(None)
            elif s.strip().lower() in TRUE_WORDS:
                out.append(True)
            elif s.strip().lower() in FALSE_WORDS:
                out.append(False)
            else:
                return ser, pl.String
        return pl.Series("v", out, dtype=pl.Boolean), dtype
    try:
        return ser.cast(dtype, strict=True), dtype
    except Exception:
        return ser, pl.String


_INT_RE = re.compile(r"^-?(0|[1-9]\d{0,17})$")
_FLOAT_RE = re.compile(r"^-?(\d+[.,]\d+|\d+[.,]?\d*[eE][-+]?\d+|[.,]\d+)$")
# thousands separators: 1.234,56  1.234.567  1,234,567.89
_THOUSANDS_RE = re.compile(r"^-?\d{1,3}((\.\d{3})+,\d+|(\.\d{3}){2,}|(,\d{3})+\.\d+|(,\d{3}){2,})$")


def infer_typed(vals):
    """Type for values typed into an EMPTY text column (a new sheet): Int64, Float64 or None (keep text).
    Codes with leading zeros ('00123') stay text, like Excel keeps them only when the cell is text."""
    strs = [v.strip() for v in vals if isinstance(v, str) and v.strip() != ""]
    if not strs:
        return None
    if all(_INT_RE.match(s) for s in strs):
        return pl.Int64
    if all(_INT_RE.match(s) or _FLOAT_RE.match(s) or _THOUSANDS_RE.match(s) for s in strs):
        return pl.Float64
    return None


def coerce_into(col: pl.Series, vals):
    """_coerce for writing into column `col`: an all-empty text column takes the type of what is typed."""
    dt = col.dtype
    if dt == pl.String and col.null_count() == col.len():
        dt = infer_typed(vals) or dt
    return _coerce(vals, dt)


# --------------------------------------------------------------------------- document
def cast_expr(col, kind, dtype):
    """Expression converting column `col` (currently `dtype`) to a TYPE_CHOICES kind."""
    e = pl.col(col)
    s = e.cast(pl.String).str.strip_chars()
    txt = is_text(dtype)
    if kind == "Text":
        return e.cast(pl.String)
    if kind == "Integer":
        return (s.str.replace(",", ".", literal=True) if txt else e).cast(pl.Float64, strict=False).round(0).cast(pl.Int64, strict=False)
    if kind == "Decimal":
        return (s if txt else e).cast(pl.Float64, strict=False)
    if kind.startswith("Decimal (comma"):
        return s.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True).cast(pl.Float64, strict=False)
    if kind == "Date":
        if not txt:
            return e.cast(pl.Date, strict=False)
        return pl.coalesce([s.str.to_date(f, strict=False) for f in
                            ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y", "%m/%d/%Y"]]
                           + [s.str.slice(0, 10).str.to_date("%Y-%m-%d", strict=False)])
    if kind == "Datetime":
        if not txt:
            return e.cast(pl.Datetime, strict=False)
        return pl.coalesce([s.str.to_datetime(f, strict=False) for f in
                            ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S",
                             "%d/%m/%Y %H:%M", "%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f"]]
                           + [s.str.to_date(f, strict=False).cast(pl.Datetime) for f in ["%Y-%m-%d", "%d/%m/%Y"]])
    if kind == "Boolean":
        low = s.str.to_lowercase()
        return pl.when(low.is_in(list(TRUE_WORDS))).then(True).when(low.is_in(list(FALSE_WORDS))).then(False).otherwise(None)
    raise FormulaError(f"Unknown type {kind}")


def replace_expr(col, text, repl, case, whole):
    cond = Document._match_expr(col, text, case, whole).fill_null(False)
    s = pl.col(col).cast(pl.String)
    if whole:
        return cond, pl.when(cond).then(pl.lit(repl)).otherwise(s)
    return cond, s.str.replace_all(("" if case else "(?i)") + re.escape(text), repl.replace("$", "$$"))


class Document:
    large = False   # True for the disk-backed DiskDocument (large-file mode)

    def _collect(self, lf):
        return lf.collect()

    def _prepare_read(self):
        self.commit()

    def close(self):
        """Release resources (temporary files in large-file mode)."""

    def __init__(self, df: pl.DataFrame, path=None, title=None, separator=",", note=""):
        if RID in df.columns:
            df = df.drop(RID)
        self.base: pl.DataFrame = df.with_row_index(RID)
        self.path = path
        self.title = title or (os.path.basename(path) if path else "Untitled")
        self.separator = separator
        self.load_note = note
        self.overlay: dict = {}            # (rid, col) -> value typed by the user
        self.formulas: dict = {}           # col -> formula text (live formula columns)
        self.formula_deps: dict = {}
        self.formula_anchor: dict = {}     # col -> row the formula text was written for (relative refs)
        self.regions: list = []            # filled cells: {col, text, anchor, rids, key} (see put_formula)
        self.filter_text: str | None = None
        self.sort_spec: list = []          # [(col, descending)]
        self.view_idx: pl.Series | None = None
        self.formula_errors: dict = {}
        self.undo_stack: list = []
        self.redo_stack: list = []
        self.dirty = False
        self.recipe: list = []          # recorded structural steps (see recipes.py)
        self.recipe_redo: list = []
        self.version = 0
        self.data_stamp = lookupindex.new_stamp()   # changes whenever the data changes (lookup indexes)

    # ---- construction
    @classmethod
    def open(cls, path, opts=None):
        df, info = read_table(path, opts)
        return cls(df, path=path, separator=info["separator"], note=info["note"])

    @classmethod
    def sample(cls, rows=1_000_000):
        """Demo data (generated, no file needed) so new users can try everything at once."""
        cities = ["Madrid", "Barcelona", "Valencia", "Sevilla", "Bilbao", "Málaga", "Zaragoza", "Lisboa", "Paris", "Berlin"]
        products = ["Laptop", "Phone", "Tablet", "Monitor", "Keyboard", "Mouse", "Headset", "Printer"]
        h = pl.int_range(0, rows, eager=True).alias("i")
        df = pl.DataFrame(h).select(
            (pl.col("i") + 100000).alias("OrderID"),
            (pl.date(2023, 1, 1) + pl.duration(days=(pl.col("i").hash(1) % 1096).cast(pl.Int64))).alias("Date"),
            pl.col("i").hash(2).mod(len(cities)).cast(pl.Int64).alias("_c"),
            pl.col("i").hash(3).mod(len(products)).cast(pl.Int64).alias("_p"),
            (pl.col("i").hash(4).mod(20) + 1).cast(pl.Int64).alias("Qty"),
            ((pl.col("i").hash(5).mod(99_000) + 1_000).cast(pl.Float64) / 100).alias("UnitPrice"),
            (pl.col("i").hash(6).mod(50_000) + 1).cast(pl.Int64).alias("CustomerID"),
        )
        df = df.with_columns(
            pl.col("_c").replace_strict(list(range(len(cities))), cities).alias("City"),
            pl.col("_p").replace_strict(list(range(len(products))), products).alias("Product"),
        ).select("OrderID", "Date", "City", "Product", "Qty", "UnitPrice", "CustomerID")
        return cls(df, title="Sample sales (1M rows)")

    @classmethod
    def blank(cls, rows=1000, cols=26):
        from formula import col_letter
        df = pl.DataFrame({col_letter(i): pl.Series([None] * rows, dtype=pl.String) for i in range(cols)})
        doc = cls(df, title="New sheet")
        doc.growable = True          # keeps adding empty rows as you work down the sheet (like Excel)
        return doc

    def grow(self, count=1000):
        """A new sheet gets more empty rows when the cursor nears the end. No undo step."""
        if self.view_idx is not None or not getattr(self, "growable", False):
            return False
        empty = pl.DataFrame({c: pl.Series(c, [None] * count, dtype=t) for c, t in self.schema.items()})
        b = self.base.drop(RID)
        self.base = pl.concat([b, empty], how="vertical").with_row_index(RID)
        return True

    def grow_cols(self, count=26):
        """A new sheet gets more empty columns (next letters, like Excel) when the cursor nears the last one."""
        if self.view_idx is not None or not getattr(self, "growable", False):
            return False
        from formula import col_letter
        k, new = self.n_cols, []
        while len(new) < count and k < 16384:
            name = col_letter(k)
            if name not in self.columns:
                new.append(name)
            k += 1
        if not new:
            return False
        self.base = self.base.with_columns([pl.lit(None, dtype=pl.String).alias(n) for n in new])
        return True

    # ---- basic info
    @property
    def columns(self):
        return self.base.columns[1:]          # RID is always the first column

    @property
    def schema(self):
        return {c: t for c, t in self.base.schema.items() if c != RID}

    @property
    def n_rows(self):
        return self.view_idx.len() if self.view_idx is not None else self.base.height

    @property
    def n_cols(self):
        return self.base.width - 1

    @property
    def total_rows(self):
        return self.base.height

    def rid_at(self, pos):
        return int(self.view_idx[pos]) if self.view_idx is not None else int(pos)

    def rids_at(self, positions):
        if self.view_idx is None:
            return list(positions)
        return self.view_idx.gather(list(positions)).to_list()

    def cell_value(self, rid, col):
        if (rid, col) in self.overlay:
            return self.overlay[(rid, col)]
        return self.base.get_column(col)[rid]

    def get_block(self, offset, n):
        """Rows [offset, offset+n) of the current view as formatted strings."""
        n = max(0, min(n, self.n_rows - offset))
        if n == 0:
            return [], [], set()
        if self.view_idx is None:
            blk = self.base.slice(offset, n)
        else:
            blk = self.base.select(pl.all().gather(self.view_idx.slice(offset, n)))
        return self._format_block(blk)

    def nonempty_mask(self, ci):
        """Which rows of the current view have something in column number ci (for Ctrl+Arrow, like Excel)."""
        c = self.columns[ci]
        s = self.base.get_column(c)
        if self.view_idx is not None:
            s = s.gather(self.view_idx)
        m = s.is_not_null() & (s.cast(pl.String) != "")
        ov = [(rid, v) for (rid, cc), v in self.overlay.items() if cc == c]
        if ov and len(ov) <= 300:
            rid_s = self.base.get_column(RID)
            if self.view_idx is not None:
                rid_s = rid_s.gather(self.view_idx)
            for rid, v in ov:
                pos = (rid_s == rid).arg_true()
                if len(pos):
                    m = m.scatter(pos, [v not in (None, "")] * len(pos))
        return m

    def _format_block(self, blk):
        rids = blk.get_column(RID).to_list()
        cols = self.columns
        out, edited = [], set()
        ov = self.overlay
        for r, (rid, row) in enumerate(zip(rids, blk.select(cols).iter_rows())):
            vals = [fmt_value(v) for v in row]
            if ov:
                for ci, c in enumerate(cols):
                    if (rid, c) in ov:
                        vals[ci] = fmt_value(ov[(rid, c)])
                        edited.add((r, ci))
            out.append(vals)
        return out, rids, edited

    # ---- undo / redo
    def _state(self):
        return (self.base, dict(self.overlay), dict(self.formulas), dict(self.formula_deps),
                dict(self.formula_anchor), [dict(r) for r in self.regions],
                self.filter_text, list(self.sort_spec), self.view_idx, cellstyle.snapshot(self))

    def _restore(self, st):
        (self.base, self.overlay, self.formulas, self.formula_deps, self.formula_anchor, self.regions,
         self.filter_text, self.sort_spec, self.view_idx, styles) = st
        cellstyle.restore(self, styles)

    def _remember(self, st):
        if not getattr(self, "_rec_depth", 0):
            self.untracked = True          # a change a recipe cannot replay (typed cells, pasted values ...)
        self.undo_stack.append(st)
        try:      # small sheets keep more undo steps (each step only holds what changed)
            limit = 100 if self.base.estimated_size() < 300_000_000 else MAX_UNDO
        except Exception:  # noqa: BLE001
            limit = MAX_UNDO
        del self.undo_stack[:-limit]
        self.redo_stack.clear()
        self.dirty = True
        self._bump()

    def _bump(self):
        self.version = getattr(self, "version", 0) + 1
        self.data_stamp = lookupindex.new_stamp()
        self.recipe_redo = []

    def _mutate(self, fn):
        """Run a structural change with undo support; roll back on error."""
        st = self._state()
        try:
            self.commit()
            result = fn()
        except Exception:
            self._restore(st)
            raise
        self._remember(st)
        return result

    def undo(self):
        if not self.undo_stack:
            return False
        self.redo_stack.append(self._state())
        self._restore(self.undo_stack.pop())
        self.dirty = True
        self.version -= 1
        self.data_stamp = lookupindex.new_stamp()
        gone = [r for r in self.recipe if r["v"] > self.version]
        self.recipe = [r for r in self.recipe if r["v"] <= self.version]
        self.recipe_redo = gone + self.recipe_redo
        return True

    def redo(self):
        if not self.redo_stack:
            return False
        self.undo_stack.append(self._state())
        self._restore(self.redo_stack.pop())
        self.dirty = True
        self.version += 1
        self.data_stamp = lookupindex.new_stamp()
        back = [r for r in self.recipe_redo if r["v"] == self.version]
        self.recipe_redo = [r for r in self.recipe_redo if r["v"] != self.version]
        self.recipe += back
        return True

    # ---- formulas
    def compile(self, text, anchor=None):
        return compile_formula(text, self.columns, self.schema, RID,
                               cell_lookup=self._cell_lookup, frame=self.base, anchor_row=anchor)

    def _compile_info(self, text, anchor=None, few_rows=False):
        from formula import compile_formula_ex
        return compile_formula_ex(text, self.columns, self.schema, RID, cell_lookup=self._cell_lookup,
                                  frame=self.base, anchor_row=anchor, few_rows=few_rows)

    def _cell_lookup(self, col, row):
        rid = row - 1
        if not 0 <= rid < self.base.height:
            raise FormulaError(f"Row {row} does not exist")
        return self.cell_value(rid, col)

    def eval_cell_formula(self, text, rid):
        expr, _ = self.compile(text, anchor=rid)
        res = self.base.select(expr.alias("v")).get_column("v")
        return res[0] if res.len() == 1 else res[rid]

    def preview_formula(self, text, n=30):
        expr, deps = self.compile(text)
        res = self.base.select(expr.alias("v")).get_column("v")
        if res.len() == 1:
            return [res[0]] * min(n, self.base.height), deps
        if self.view_idx is not None:
            res = res.gather(self.view_idx.slice(0, n))
        return res.head(n).to_list(), deps

    # ---- cell editing
    def set_cell(self, pos, col, text):
        return self.set_cells([(pos, col, text)])

    def set_cells(self, items):
        """items: [(view_position, column, text)]. A text starting with '=' is a formula for that cell.
        Typing over a formula replaces it, like Excel. Returns True if a recalculation is needed."""
        items = [(p, c, t) for p, c, t in items if 0 <= p < self.n_rows and c in self.columns]
        if not items:
            return False
        rids = self.rids_at([p for p, _, _ in items])
        has_formula = any(isinstance(t, str) and t.startswith("=") and len(t) > 1 for _, _, t in items)
        if has_formula:
            def fn():
                for rid, (_, c, t) in zip(rids, items):
                    r = pl.Series([rid], dtype=pl.UInt32)
                    if isinstance(t, str) and t.startswith("=") and len(t) > 1:
                        self._put_formula(c, t, rid, r)
                    else:
                        self._release(c, r)
                        self._scatter_values(c, r, coerce_into(self.base.get_column(c), [t])[0])
                self.recalc()
            self._mutate(fn)
            return False
        st = self._state()
        try:
            for rid, (_, c, t) in zip(rids, items):
                if self._is_formula_cell(rid, c):
                    self._release(c, pl.Series([rid], dtype=pl.UInt32))
                self.overlay[(rid, c)] = t
        except Exception:
            self._restore(st)
            raise
        self._remember(st)
        return bool(self.formulas or self.regions)

    # ---- filled formulas (Excel-style) ----------------------------------------------------
    def rids_range(self, p0, p1):
        """Row ids of view positions p0..p1 (inclusive) as a UInt32 Series."""
        p0, p1 = max(0, p0), min(p1, self.n_rows - 1)
        if p1 < p0:
            return pl.Series([], dtype=pl.UInt32)
        if self.view_idx is None:
            return pl.int_range(p0, p1 + 1, eager=True, dtype=pl.UInt32)
        return self.view_idx.slice(p0, p1 - p0 + 1).cast(pl.UInt32)

    def values_at(self, col, rids):
        self.commit()
        return self.base.get_column(col).gather(rids)

    def _copy_values(self, src_col, dst_col, rids):
        self._scatter_values(dst_col, rids, self.base.get_column(src_col).gather(rids))

    def _col_index(self, col):
        return self.columns.index(col)

    def _is_formula_cell(self, rid, col):
        return self.formula_at(rid, col) is not None

    def formula_at(self, rid, col):
        """The formula of a cell as Excel would show it in the formula bar (references for that row)."""
        t = self._raw_formula_at(rid, col)
        return shown_formula(t) if t is not None else None

    def _raw_formula_at(self, rid, col):
        for r in reversed(self.regions):
            if r["col"] == col:
                ids = r["rids"]
                i = int(ids.search_sorted(rid))
                if i < ids.len() and ids[i] == rid:
                    if is_spill_formula(r["text"]):          # the cells of a spilled list show its formula
                        return r["text"]
                    return shift_formula(r["text"], rows=rid - r["anchor"])
        if col in self.formulas:
            a = self.formula_anchor.get(col)
            t = self.formulas[col]
            return shift_formula(t, rows=rid - a) if a is not None and not is_spill_formula(t) else t
        return None

    def _release(self, col, rids):
        """Cells rids of col stop being formula cells (their values stay)."""
        if col in self.formulas:            # a whole-column formula with some cells overwritten -> a filled range
            a = self.formula_anchor.get(col)
            self.regions.insert(0, {"col": col, "text": self.formulas.pop(col), "anchor": a if a is not None else 0,
                                    "rids": pl.int_range(0, self.total_rows, eager=True, dtype=pl.UInt32),
                                    "key": None})
            self.formula_deps.pop(col, None)
            self.formula_anchor.pop(col, None)
        drop = rids.cast(pl.UInt32).unique().sort()
        keep = []
        gone = []
        for r in list(self.regions):
            i = int(drop.search_sorted(r["anchor"])) if r["col"] == col else drop.len()
            if i < drop.len() and int(drop[i]) == r["anchor"] and is_spill_formula(r["text"]):
                # the formula cell of a spilled list is replaced: its list disappears, like in Excel
                rest = r["rids"].filter(~r["rids"].is_in(drop.implode()))
                self.regions.remove(r)
                gone.append(r)
                if rest.len():
                    self._scatter_values(col, rest, pl.Series([None], dtype=self.schema[col]))
        for r in self.regions:
            if r["col"] == col:
                ids = r["rids"]
                left = ids.filter(~ids.is_in(drop.implode())) if drop.len() else ids
                if left.len():
                    r = dict(r, rids=left)
                    keep.append(r)
            else:
                keep.append(r)
        self.regions = keep
        for r in gone:                       # a list several columns wide: its other columns go too
            self._release_wide(col, r["text"], r["anchor"])

    def _release_wide(self, col, text, anchor):
        if spill_owner(text) or col not in self.columns:
            return
        i, cols = self._col_index(col), self.columns
        one = pl.Series([anchor], dtype=pl.UInt32)
        for k in range(2, min(len(cols) - i, 1000) + 1):
            c = cols[i + k - 1]
            if self._raw_formula_at(anchor, c) != spill_part(text, k):
                continue                     # (a part that was typed over is gone already; later parts are not)
            self._release(c, one)
            self._scatter_values(c, one, pl.Series([None], dtype=self.schema[c]))

    def _spill_wide(self, col, text, anchor, comp):
        """A list several columns wide (UNIQUE(A:B), TRANSPOSE, CHOOSECOLS …): the columns to the right
        get the other columns of the list, like Excel."""
        w = getattr(comp, "width", 1) or 1
        if w <= 1 or spill_owner(text):
            return
        i, cols = self._col_index(col), self.columns
        if i + w > len(cols):
            raise FormulaError(f"#SPILL! The list is {w} columns wide but there are only {len(cols) - i} columns "
                               f"from {col} to the right. Add empty columns or move the formula to the left.")
        one = pl.Series([anchor], dtype=pl.UInt32)
        for k in range(2, w + 1):
            c = cols[i + k - 1]
            raw = self._raw_formula_at(anchor, c)
            if raw == spill_part(text, k):
                continue
            v = self._spill_values(c, one)
            busy = raw is not None or (v.len() and v[0] is not None and str(v[0]) != "")
            if busy:
                raise FormulaError(f"#SPILL! The list is {w} columns wide: clear column {c} from row {anchor + 1} "
                                   f"down, or put the formula where there is room.")
        for k in range(2, w + 1):
            self._put_formula(cols[i + k - 1], spill_part(text, k), anchor, one)

    def _scatter_values(self, col, rids, vals):
        s = self.base.get_column(col)
        if s.dtype == pl.String and vals.dtype != pl.String and vals.dtype != pl.Null \
                and s.null_count() != s.len():
            vals = as_text_series(vals)
        if vals.len() == 1 and rids.len() != 1:
            vals = pl.select(pl.repeat(vals[0], rids.len(), dtype=vals.dtype)).to_series()
        if vals.dtype != s.dtype:
            if s.null_count() == s.len() or vals.dtype == pl.Null:
                if s.null_count() == s.len() and vals.dtype != pl.Null:
                    s = s.cast(vals.dtype, strict=False)
                vals = vals.cast(s.dtype, strict=False)
            else:
                try:
                    vals = vals.cast(s.dtype, strict=True)
                except Exception:
                    target = pl.Float64 if (s.dtype.is_numeric() and vals.dtype.is_numeric()) else pl.String
                    if target == pl.String:
                        s, vals = as_text_series(s), as_text_series(vals)
                    else:
                        s, vals = s.cast(target, strict=False), vals.cast(target, strict=False)
        s = s.clone()
        s.scatter(rids.cast(pl.Int64), vals)
        self.base = self.base.with_columns(s.alias(col))

    def _eval_region(self, col, text, anchor, rids):
        few = rids.len() <= 5000
        can_filter = few and self.base.height > 50000 and rids.is_sorted() and rids.n_unique() == rids.len()
        expr, comp = self._compile_info(text, anchor, few_rows=few and (can_filter or self.base.height <= 50000))
        if col in comp.deps and comp.needs_order and rids.len() > 1:
            raise FormulaError(f"A filled formula in column {col} refers to other rows of the same column "
                               f"(like =D1+1 in D2). Use Fill Series or ROW() for numbering instead.")
        if can_filter:
            # a few cells of a big table: let the optimizer compute only those rows where that is safe
            # (row-wise formulas such as lookups); formulas that need the whole column still see all of it
            one = self.base.lazy().with_columns(expr.alias("__v")).filter(pl.col(RID).is_in(rids.cast(pl.UInt32).implode())) \
                .select("__v").collect().get_column("__v")
            if one.len() == rids.len():
                return one, comp
            if comp.few_rows:                           # the whole column after all: the hash lookup is faster
                expr, comp = self._compile_info(text, anchor)
        full = self.base.select(expr.alias("__v")).get_column("__v")
        vals = full if full.len() == 1 else full.gather(rids)
        return vals, comp

    def _spill_values(self, col, rids):
        return self.base.get_column(col).gather(rids)

    def _grow_for_list(self, text, anchor):
        """A list formula (UNIQUE / SORT / FILTER ...) on a new sheet adds the rows its result needs."""
        if not getattr(self, "growable", False) or self.view_idx is not None:
            return
        try:
            _, comp = self._compile_info(text, anchor)
            raw = getattr(comp, "raw_list", None)
            if raw is None:
                return
            need = anchor + int(self.base.select(raw.len().alias("__n")).item())
        except Exception:  # noqa: BLE001      # the real error is reported when the formula is evaluated
            return
        short = need - self.total_rows
        if short > 0:
            self.grow(short + 100)

    def _spill_rids(self, col, anchor):
        """Cells a list formula (UNIQUE / SORT / FILTER) at row `anchor` fills: down to the last row.
        Like Excel's #SPILL!, the cells below must be empty."""
        below = pl.int_range(anchor + 1, self.total_rows, eager=True, dtype=pl.UInt32)
        own = [r["rids"] for r in self.regions if r["col"] == col and r["anchor"] == anchor
               and is_spill_formula(r["text"])]       # typing a new list formula over the same one
        if col in self.formulas and is_spill_formula(self.formulas[col]) and (self.formula_anchor.get(col) or 0) == anchor:
            own.append(below)
        if own:
            below = below.filter(~below.is_in(pl.concat(own).implode()))
        if below.len():
            v = self._spill_values(col, below)
            busy = v.len() - v.null_count()
            if busy and v.dtype == pl.String:
                busy = int((v.fill_null("") != "").sum())
            pending = any(c == col and r > anchor and t not in ("", None) for (r, c), t in self.overlay.items())
            if busy or pending:
                raise FormulaError(f"#SPILL! {col}: UNIQUE, SORT and FILTER write their results into the cells "
                                   f"below. Clear the cells under row {anchor + 1} in column {col}, or use an "
                                   f"empty column.")
        return pl.int_range(anchor, self.total_rows, eager=True, dtype=pl.UInt32)

    def _put_formula(self, col, text, anchor, rids):
        """Make cells rids of col hold formula `text` written for row `anchor` (Excel fill)."""
        text = text if text.strip().startswith("=") else "=" + text.strip()
        rids = rids.cast(pl.UInt32).unique().sort()
        if rids.len() == 1 and is_spill_formula(text):
            self._grow_for_list(text, int(rids[0]))
            rids = self._spill_rids(col, int(rids[0]))
        vals, comp = self._eval_region(col, text, anchor, rids)
        self._register_formula(col, text, anchor, rids, comp)
        self._scatter_values(col, rids, vals)
        if rids.len() and is_spill_formula(text):
            self._spill_wide(col, text, int(rids[0]), comp)

    def _register_formula(self, col, text, anchor, rids, comp):
        """Bookkeeping only: which cells hold which formula (shared by memory and disk documents)."""
        self._release(col, rids)
        if rids.len() == self.total_rows and not any(r["col"] == col for r in self.regions):
            self.formulas[col] = text                      # the whole column: a live formula column
            self.formula_deps[col] = comp.deps
            self.formula_anchor[col] = anchor if has_relative_rows(text) else None
        else:
            key = shared_key(text, anchor, self._col_index(col))
            for r in self.regions:
                if r["col"] == col and r["key"] == key:
                    r["rids"] = pl.concat([r["rids"], rids]).unique().sort()
                    break
            else:
                self.regions.append({"col": col, "text": text, "anchor": anchor, "rids": rids, "key": key})
            mine = [r for r in self.regions if r["col"] == col]
            if len(mine) == 1 and mine[0]["rids"].len() == self.total_rows:   # filled to the end
                r = mine[0]
                self.regions.remove(r)
                self.formulas[col] = r["text"]
                self.formula_deps[col] = comp.deps
                self.formula_anchor[col] = r["anchor"] if has_relative_rows(r["text"]) else None

    def put_formula(self, col, text, anchor, rids):
        def fn():
            self._put_formula(col, text, anchor, rids)
            self.recalc()
        return self._mutate(fn)

    def put_values(self, col, rids, vals):
        """Write a Series of values into cells rids of col (fill series, clear, paste of many cells)."""
        def fn():
            r = rids.cast(pl.UInt32)
            self._release(col, r)
            self._scatter_values(col, r, vals)
            self.recalc()
        return self._mutate(fn)

    def batch(self, fn):
        """Run several put_* steps as ONE undo step: fn receives this document and calls _put_*."""
        def run():
            out = fn(self)
            self.recalc()
            return out
        return self._mutate(run)

    def _remap_refs(self, old_cols):
        new = self.columns
        if old_cols == new:
            return
        self.formulas = {c: remap_columns(t, old_cols, new) for c, t in self.formulas.items()}
        for r in self.regions:
            r["text"] = remap_columns(r["text"], old_cols, new)
            r["key"] = shared_key(r["text"], r["anchor"], new.index(r["col"])) if r["col"] in new else None
        if self.filter_text:
            self.filter_text = remap_columns(self.filter_text, old_cols, new)

    def _apply_overlay(self, ov):
        groups = defaultdict(lambda: ([], []))
        for (rid, c), v in ov.items():
            if c in self.base.columns:
                groups[c][0].append(rid)
                groups[c][1].append(v)
        newcols = []
        for c, (idx, vals) in groups.items():
            s = self.base.get_column(c)
            new, ndt = coerce_into(s, vals)
            if ndt != s.dtype:
                s = s.cast(ndt, strict=False)
            s = s.clone()
            s.scatter(pl.Series(idx, dtype=pl.Int64), new.cast(s.dtype))
            newcols.append(s.alias(c))
        if newcols:
            self.base = self.base.with_columns(newcols)

    def commit(self):
        """Write pending cell edits into the columns and recalculate formulas."""
        if self.overlay:
            ov, self.overlay = self.overlay, {}
            self._apply_overlay(ov)
            self.recalc({c for _, c in ov})
        return True

    def recalc(self, changed=None):
        """Recalculate formulas. `changed` = set of edited columns (None = everything)."""
        if not self.formulas and not self.regions:
            return
        self._recalc_columns(None if self.regions else changed)
        if self.regions:
            for r in list(self.regions):
                try:
                    vals, _ = self._eval_region(r["col"], r["text"], r["anchor"], r["rids"])
                    self._scatter_values(r["col"], r["rids"], vals)
                except Exception as e:
                    self.formula_errors[f"{r['col']} ({r['text']})"] = str(e).split("\n")[0][:300]
            if self.formulas:
                self._recalc_columns()

    def _recalc_columns(self, changed=None):
        self.formula_errors = {}
        dirty = None if changed is None else set(changed)
        for col, text in list(self.formulas.items()):
            if dirty is not None:
                deps = self.formula_deps.get(col, set())
                uses_cells = bool(re.search(r"\b[A-Za-z]{1,3}\$?\d+\b", text))
                if not (deps & dirty) and not uses_cells:
                    continue
                dirty.add(col)
            try:
                expr, _ = self.compile(text, anchor=self.formula_anchor.get(col))
                self.base = self.base.with_columns(expr.alias(col))
            except Exception as e:  # like Excel's #VALUE!: keep going, report it
                self.formula_errors[col] = str(e).split("\n")[0][:300]
                self.base = self.base.with_columns(pl.lit(None).cast(self.schema.get(col, pl.String)).alias(col))

    @recorded
    def add_formula_column(self, name, text, overwrite=False):
        name = name.strip()
        if not name:
            raise FormulaError("Column name is empty")
        if name == RID:
            raise FormulaError("Reserved name")

        def fn():
            if name in self.columns and not overwrite:
                raise FormulaError(f"Column '{name}' already exists")
            expr, deps = self.compile(text)
            if name in deps:
                raise FormulaError("A formula column cannot refer to itself")
            self.base = self.base.with_columns(expr.alias(name))
            self.formulas[name] = text if text.strip().startswith("=") else "=" + text.strip()
            self.formula_deps[name] = deps
            self.formula_anchor.pop(name, None)
            self.regions = [r for r in self.regions if r["col"] != name]
            self._rebuild_view()
        return self._mutate(fn)

    @recorded
    def materialize(self, col):
        def fn():
            self.formulas.pop(col, None)
            self.formula_deps.pop(col, None)
            self.formula_anchor.pop(col, None)
            self.regions = [r for r in self.regions if r["col"] != col]
        return self._mutate(fn)

    # ---- view (filter / sort)
    def _filtered_lazy(self):
        lf = self.base.lazy()
        if self.filter_text:
            expr, _ = self.compile(self.filter_text)
            lf = lf.filter(expr.fill_null(False))
        return lf

    def _rebuild_view(self):
        if not self.filter_text and not self.sort_spec:
            self.view_idx = None
            return
        lf = self._filtered_lazy()
        if self.sort_spec:
            lf = lf.sort([c for c, _ in self.sort_spec], descending=[d for _, d in self.sort_spec],
                         nulls_last=True, maintain_order=True)
        self.view_idx = lf.select(RID).collect().to_series()

    @recorded
    def set_sort(self, spec):
        def fn():
            self.sort_spec = [(c, bool(d)) for c, d in spec if c in self.columns]
            self._rebuild_view()
        return self._mutate(fn)

    @recorded
    def set_filter(self, text):
        def fn():
            self.filter_text = (text or "").strip() or None
            self._rebuild_view()
        return self._mutate(fn)

    @recorded
    def clear_view(self):
        def fn():
            self.filter_text, self.sort_spec = None, []
            self._rebuild_view()
        return self._mutate(fn)

    # ---- rows
    def _renumber(self, kept: pl.DataFrame):
        """kept: frame still holding old RIDs (ascending). Remaps filled formulas to the new row numbers."""
        old = kept.get_column(RID).cast(pl.UInt32)
        n_old = old.len()

        def new_index(rid):
            return int(old.search_sorted(rid))

        regions = []
        for r in self.regions:
            ids = r["rids"]
            idx = old.search_sorted(ids)
            ok = idx.cast(pl.Int64) < n_old
            hit = ids.filter(ok).cast(pl.Int64) == old.gather(idx.filter(ok)).cast(pl.Int64)
            kept_old = ids.filter(ok).filter(hit)
            if kept_old.len():
                first_old = int(kept_old[0])
                regions.append({"col": r["col"], "text": shift_formula(r["text"], rows=first_old - r["anchor"]),
                                "anchor": new_index(first_old), "rids": idx.filter(ok).filter(hit).cast(pl.UInt32),
                                "key": None})
        for r in regions:
            r["key"] = shared_key(r["text"], r["anchor"], self.columns.index(r["col"]))
        self.regions = regions
        for col, a in list(self.formula_anchor.items()):
            if a is not None:
                i = new_index(a)
                if i < n_old:
                    self.formulas[col] = shift_formula(self.formulas[col], rows=int(old[i]) - a)
                    self.formula_anchor[col] = i
        self.base = kept.drop(RID).with_row_index(RID)

    def delete_rows(self, positions):
        def fn():
            rids = sorted(set(self.rids_at(positions)))
            drop = pl.DataFrame({RID: pl.Series(rids, dtype=self.base[RID].dtype)})
            kept = self.base.join(drop, on=RID, how="anti").sort(RID)
            self._renumber(kept)
            self._rebuild_view()
            return len(rids)
        return self._mutate(fn)

    def insert_rows(self, pos, count=1):
        def fn():
            at = pos if self.view_idx is None else self.base.height
            at = max(0, min(at, self.base.height))
            empty = pl.DataFrame({c: pl.Series(c, [None] * count, dtype=t) for c, t in self.schema.items()})
            b = self.base.drop(RID)
            self.base = pl.concat([b.slice(0, at), empty, b.slice(at)], how="vertical").with_row_index(RID)
            for r in self.regions:
                ids = r["rids"]
                r["rids"] = ids.to_frame("i").select(
                    pl.when(pl.col("i") >= at).then(pl.col("i") + count).otherwise(pl.col("i"))).to_series().cast(pl.UInt32)
                # the anchor stays: references keep their offsets, like Excel when rows are inserted
            self.recalc()
            self._rebuild_view()
            return at
        return self._mutate(fn)

    @recorded
    def remove_duplicates(self, subset=None):
        def fn():
            before = self.base.height
            kept = self.base.unique(subset=subset or self.columns, keep="first", maintain_order=True)
            self._renumber(kept)
            self._rebuild_view()
            return before - self.base.height
        return self._mutate(fn)

    # ---- columns
    def _need(self, *cols):
        for c in cols:
            if c not in self.columns:
                raise FormulaError(f"Column '{c}' does not exist. Columns: {', '.join(self.columns[:30])}")

    def _check_name(self, name):
        name = (name or "").strip()
        if not name:
            raise FormulaError("Column name is empty")
        if name in self.columns or name == RID:
            raise FormulaError(f"Column '{name}' already exists")
        return name

    @recorded
    def add_column(self, name, at=None):
        def fn():
            nm = self._check_name(name)
            old = list(self.columns)
            cols = list(old)
            self.base = self.base.with_columns(pl.lit(None, dtype=pl.String).alias(nm))
            cols.insert(len(cols) if at is None else at, nm)
            self.base = self.base.select([RID] + cols)
            self._remap_refs(old)
        return self._mutate(fn)

    @recorded
    def delete_columns(self, cols):
        cols = [c for c in cols if c in self.columns]
        users = [f for f, d in self.formula_deps.items() if f not in cols and set(cols) & set(d)]
        for r in self.regions:
            if r["col"] not in cols and r["col"] not in users:
                try:
                    if set(cols) & self._compile_info(r["text"], r["anchor"])[1].deps:
                        users.append(r["col"])
                except FormulaError:
                    pass
        if users:
            raise FormulaError(f"Cannot delete: formula column(s) {', '.join(users)} use it.")

        def fn():
            old = list(self.columns)
            self.base = self.base.drop(cols)
            for c in cols:
                self.formulas.pop(c, None)
                self.formula_deps.pop(c, None)
                self.formula_anchor.pop(c, None)
            self.regions = [r for r in self.regions if r["col"] not in cols]
            self._remap_refs(old)
            self.sort_spec = [(c, d) for c, d in self.sort_spec if c not in cols]
            if self.filter_text:
                try:
                    self.compile(self.filter_text)
                except FormulaError:
                    self.filter_text = None
            self._rebuild_view()
        return self._mutate(fn)

    @recorded
    def rename_column(self, old, new):
        self._need(old)
        def fn():
            nm = self._check_name(new)
            import cellstyle
            cellstyle.rename_column(self, old, nm)
            import validation
            validation.rename_column(self, old, nm)
            self.base = self.base.rename({old: nm})
            pat = re.compile(r"\[\s*" + re.escape(old) + r"\s*\]", re.I)
            fix = lambda t: pat.sub(f"[{nm}]", t) if t else t  # noqa: E731
            self.formulas = {(nm if c == old else c): fix(t) for c, t in self.formulas.items()}
            self.formula_deps = {(nm if c == old else c): {nm if d == old else d for d in ds}
                                 for c, ds in self.formula_deps.items()}
            self.formula_anchor = {(nm if c == old else c): a for c, a in self.formula_anchor.items()}
            for r in self.regions:
                r["text"] = fix(r["text"])
                if r["col"] == old:
                    r["col"] = nm
            self.sort_spec = [(nm if c == old else c, d) for c, d in self.sort_spec]
            self.filter_text = fix(self.filter_text)
        return self._mutate(fn)

    @recorded
    def move_column(self, col, new_index):
        self._need(col)
        def fn():
            old = list(self.columns)
            cols = [c for c in old if c != col]
            cols.insert(max(0, min(new_index, len(cols))), col)
            self.base = self.base.select([RID] + cols)
            self._remap_refs(old)
        return self._mutate(fn)

    @recorded
    def move_columns(self, names, new_index):
        """Move a block of columns (kept in their order) so the first lands at new_index of the remaining list."""
        for c in names:
            self._need(c)

        def fn():
            old = list(self.columns)
            moving = [c for c in old if c in set(names)]
            cols = [c for c in old if c not in set(names)]
            at = max(0, min(new_index, len(cols)))
            cols[at:at] = moving
            self.base = self.base.select([RID] + cols)
            self._remap_refs(old)
        return self._mutate(fn)

    @recorded
    def cast_column(self, col, kind):
        self._need(col)
        if col in self.formulas:
            raise FormulaError("Convert the formula column to values first.")

        def fn():
            new = cast_expr(col, kind, self.schema[col])
            self._keep_errors(self.base.lazy(), col, new, kind)
            before_nulls = self.base.get_column(col).null_count()
            self.base = self.base.with_columns(new.alias(col))
            self.recalc()
            return self.base.get_column(col).null_count() - before_nulls
        return self._mutate(fn)

    MAX_ERROR_ROWS = 100_000

    def _keep_errors(self, lf, col, new_expr, kind):
        """Values a type change cannot convert become empty, like Power Query's errors: the rows are kept aside
        (up to 100,000 of them, with the value that failed) so they can be looked at – Data ▸ Conversion errors."""
        old = pl.col(col)
        filled = old.is_not_null() & (old.cast(pl.String).str.strip_chars() != "")
        bad = lf.filter(filled & new_expr.is_null())
        try:
            n = int(bad.select(pl.len()).collect().item())
        except Exception:  # noqa: BLE001
            return
        if not n:
            return
        rows = bad.head(self.MAX_ERROR_ROWS).collect().drop(RID, strict=False)
        rows = rows.select([pl.lit(f"Cannot convert to {kind}").alias("Error")] + rows.columns)
        errs = self.__dict__.setdefault("error_rows", [])
        errs.append({"step": f"Change type of {col} to {kind}", "col": col, "count": n, "rows": rows})
        del errs[:-20]

    # ---- find / replace
    @staticmethod
    def _match_expr(col, text, case, whole):
        s = pl.col(col).cast(pl.String)
        if whole:
            return (s == text) if case else (s.str.to_lowercase() == text.lower())
        return s.str.contains(("" if case else "(?i)") + re.escape(text))

    def find(self, text, start_pos=-1, start_col=None, cols=None, case=False, whole=False):
        """Next match after (start_pos, start_col) in view order. Returns (pos, col) or None."""
        if not text:
            return None
        self.commit()
        cols = [c for c in (cols or self.columns) if c in self.columns]
        mask = pl.any_horizontal([self._match_expr(c, text, case, whole) for c in cols]).fill_null(False)
        rids = self.base.lazy().filter(mask).select(RID).collect().to_series()
        if rids.len() == 0:
            return None
        if self.view_idx is None:
            positions = rids
        else:
            positions = (self.view_idx.to_frame(RID).with_row_index("pos")
                         .join(rids.to_frame(RID), on=RID, how="semi").sort("pos").get_column("pos"))
        if positions.len() == 0:
            return None

        def match_py(v):
            sv = fmt_value(v)
            if whole:
                return sv == text if case else sv.lower() == text.lower()
            return text in sv if case else text.lower() in sv.lower()

        def cols_matching(pos):
            rid = self.rid_at(pos)
            return [c for c in cols if match_py(self.base.get_column(c)[rid])]

        if start_pos >= 0 and start_col in cols:
            here = cols_matching(start_pos) if start_pos < self.n_rows else []
            later = [c for c in here if cols.index(c) > cols.index(start_col)]
            if later:
                return start_pos, later[0]
        i = int(positions.search_sorted(start_pos + 1))
        pos = int(positions[i]) if i < positions.len() else int(positions[0])
        found = cols_matching(pos)
        return (pos, found[0] if found else cols[0])

    def count_matches(self, text, cols=None, case=False, whole=False):
        cols = [c for c in (cols or self.columns) if c in self.columns]
        mask = pl.any_horizontal([self._match_expr(c, text, case, whole) for c in cols]).fill_null(False)
        return int(self._collect(self._filtered_lazy().select(mask.sum())).item())

    @recorded
    def replace_all(self, text, repl, cols=None, case=False, whole=False):
        def fn():
            total = 0
            targets = [c for c in (cols or self.columns) if c in self.columns and c not in self.formulas]
            updates = []
            for c in targets:
                cond, new = replace_expr(c, text, repl, case, whole)
                n = int(self.base.select(cond.sum()).item())
                if not n:
                    continue
                total += n
                if not is_text(self.schema[c]):   # keep the old type when possible
                    new = new.cast(self.schema[c], strict=False) if not repl.strip() == "" else new
                updates.append(new.alias(c))
            if updates:
                self.base = self.base.with_columns(updates)
                self.recalc()
            return total
        return self._mutate(fn)

    # ---- cleaning tools (Data ▸ Clean) – one undo step each, recorded in recipes
    def _transform(self, exprs, order=None):
        """Replace/add columns with expressions (in-memory version; large-file mode overrides)."""
        self.commit()
        self.base = self.base.with_columns(exprs)
        if order is not None:
            self.base = self.base.select([RID] + order)
        self.recalc()
        self._rebuild_view()

    def _keep_rows(self, keep):
        kept = self.base.filter(keep).sort(RID)
        self._renumber(kept)
        self._rebuild_view()

    def _editable(self, cols):
        cols = [c for c in cols if c in self.columns]
        bad = [c for c in cols if c in self.formulas]
        if bad:
            raise FormulaError(f"{', '.join(bad)}: formula columns cannot be cleaned. Use Formulas ▸ Convert "
                               "formula to values first.")
        return cols

    @recorded
    def clean_text(self, cols, op):
        """op: trim (spaces at the ends), clean (also double spaces and invisible characters), upper, lower, proper."""
        def fn():
            out = []
            for c in self._editable(cols):
                s = pl.col(c).cast(pl.String)
                if op == "trim":
                    e = s.str.strip_chars()
                elif op == "clean":
                    e = s.str.replace_all(r"[\x00-\x1f\x7f\u00a0\u200b]", " ").str.replace_all(r"\s+", " ").str.strip_chars()
                elif op == "upper":
                    e = s.str.to_uppercase()
                elif op == "lower":
                    e = s.str.to_lowercase()
                elif op == "proper":
                    e = s.str.to_titlecase()
                else:
                    raise FormulaError(f"Unknown cleaning step {op}")
                if is_text(self.schema[c]):
                    out.append(e.alias(c))
            if out:
                self._transform(out)
            return len(out)
        return self._mutate(fn)

    @recorded
    def split_column(self, col, sep, parts=0, names=None):
        """Split a text column at sep into new columns after it (parts=0: as many as the longest value needs)."""
        def fn():
            self._need(col)
            from autofilter import _base_lazy, _collect
            s = pl.col(col).cast(pl.String)
            n = parts or int(_collect(self, _base_lazy(self).select(
                s.str.split(sep).list.len().max())).item() or 1)
            n = max(1, min(n, 50))
            new = list(names or [])[:n]
            used = set(self.columns)
            for i in range(len(new), n):
                nm, k = f"{col}.{i + 1}", 1
                while nm in used:
                    k += 1
                    nm = f"{col}.{i + 1}_{k}"
                new.append(nm)
                used.add(nm)
            sp = s.str.splitn(sep, n) if parts else s.str.split(sep)
            if parts:
                exprs = [sp.struct.field(f"field_{i}").alias(nm) for i, nm in enumerate(new)]
            else:
                exprs = [s.str.split(sep).list.get(i, null_on_oob=True).alias(nm) for i, nm in enumerate(new)]
            order = list(self.columns)
            at = order.index(col) + 1
            order[at:at] = new
            old = list(self.columns)
            self._transform(exprs, order)
            self._remap_refs(old)
            return new
        return self._mutate(fn)

    @recorded
    def merge_columns(self, cols, sep=" ", name=None):
        def fn():
            self._need(*cols)
            nm = self._check_name(name or "_".join(cols))
            e = pl.concat_str([pl.col(c).cast(pl.String).fill_null("") for c in cols], separator=sep).alias(nm)
            order = list(self.columns)
            order.insert(order.index(cols[-1]) + 1, nm)
            old = list(self.columns)
            self._transform([e], order)
            self._remap_refs(old)
            return nm
        return self._mutate(fn)

    @recorded
    def fill_down(self, cols):
        """Empty cells take the value of the nearest filled cell above (in file order)."""
        def fn():
            out = []
            for c in self._editable(cols):
                x = pl.col(c)
                blank = x.is_null() | (x.cast(pl.String) == "") if is_text(self.schema[c]) else x.is_null()
                out.append(pl.when(blank).then(None).otherwise(x).forward_fill().alias(c))
            if out:
                self._transform(out)
            return len(out)
        return self._mutate(fn)

    @recorded
    def fill_blanks(self, cols, value):
        def fn():
            out = []
            for c in self._editable(cols):
                x = pl.col(c)
                v, dt = _coerce([value], self.schema[c])
                blank = x.is_null() | (x.cast(pl.String) == "") if is_text(self.schema[c]) else x.is_null()
                lit = pl.lit(v[0], dtype=dt)
                out.append(pl.when(blank).then(lit).otherwise(x.cast(dt, strict=False)).alias(c))
            if out:
                self._transform(out)
            return len(out)
        return self._mutate(fn)

    @recorded
    def map_values(self, col, mapping):
        """Replace whole values: {old: new} (used by 'Fix similar spellings')."""
        def fn():
            c = self._editable([col])[0]
            old = list(mapping)
            new = [mapping[k] for k in old]
            e = pl.col(c).cast(pl.String).replace(old, new)
            if not is_text(self.schema[c]):
                e = e.cast(self.schema[c], strict=False)
            self._transform([e.alias(c)])
            return len(mapping)
        return self._mutate(fn)

    @recorded
    def first_row_as_headers(self):
        """The first row becomes the column names (a new sheet where Excel data was pasted with its headers);
        text columns that hold numbers or dates are turned into numbers / dates."""
        def fn():
            self.commit()
            if self.base.height < 2:
                raise FormulaError("There is no data below the first row.")
            if self.formulas or self.regions:
                raise FormulaError("This sheet has formulas. Convert them to values first (Formulas ▸ Convert to values).")
            row = self.base.row(0)[1:]
            names, used = [], set()
            for col, v in zip(self.columns, row):
                nm = str(v).strip() if v not in (None, "") else col
                nm, k = (nm or col), 2
                base = nm
                while nm in used:
                    nm = f"{base} {k}"
                    k += 1
                used.add(nm)
                names.append(nm)
            body = self.base.slice(1).drop(RID)
            body.columns = names
            out = []
            for nm in names:
                s = body.get_column(nm)
                if s.dtype == pl.String and s.null_count() < s.len():
                    vals = [v for v in s.head(2000).to_list() if v not in (None, "")]
                    kind = infer_typed(vals)
                    if kind is not None:
                        s = _coerce(s.to_list(), kind)[0].alias(nm)
                    elif vals:
                        d = body.select(cast_expr(nm, "Date", pl.String).alias(nm)).get_column(nm)
                        if d.null_count() == s.null_count():
                            s = d
                out.append(s)
            if getattr(self, "growable", False):      # a new sheet: leave out its unused columns and rows
                used = [s for s in out if s.null_count() < s.len()]
                out = used or out[:1]
            self.base = pl.DataFrame(out).with_row_index(RID)
            self.sort_spec, self.filter_text = [], ""
            self.view_idx = None
            self._trim_empty_tail()
        return self._mutate(fn)

    @recorded
    def remove_empty_rows(self):
        def fn():
            before = self.total_rows
            blanks = [pl.col(c).is_null() | (pl.col(c).cast(pl.String) == "") for c in self.columns]
            self.commit()
            self._keep_rows(~pl.all_horizontal(blanks))
            return before - self.total_rows
        return self._mutate(fn)

    # ---- statistics / analysis
    def quick_stats(self, col):
        dt = self.schema[col]
        e = pl.col(col)
        aggs = [e.count().alias("Count")]
        if is_numeric(dt):
            aggs += [e.sum().alias("Sum"), e.mean().alias("Average"), e.min().alias("Min"), e.max().alias("Max")]
        return self._collect(self._filtered_lazy().select(aggs)).row(0, named=True)

    def column_stats(self, col):
        self._prepare_read()
        dt = self.schema[col]
        e = pl.col(col)
        aggs = [pl.len().alias("Rows"), e.count().alias("Non-empty"), e.null_count().alias("Empty"),
                e.n_unique().alias("Distinct values")]
        if is_numeric(dt):
            aggs += [e.sum().alias("Sum"), e.mean().alias("Average"), e.median().alias("Median"),
                     e.std().alias("Std dev"), e.min().alias("Min"), e.max().alias("Max"),
                     e.quantile(0.25).alias("25th percentile"), e.quantile(0.75).alias("75th percentile")]
        else:
            aggs += [e.min().alias("Min"), e.max().alias("Max")]
            if is_text(dt):
                aggs += [e.str.len_chars().mean().alias("Average length")]
        res = self._collect(self._filtered_lazy().select(aggs)).row(0, named=True)
        top = self._collect(self._filtered_lazy().group_by(col).agg(pl.len().alias("n"))
                            .sort("n", descending=True).head(10))
        return res, top

    def group_by(self, keys, aggs, pivot_col=None):
        """aggs: [(column or ROWS_COL, function name)]. Returns a new DataFrame."""
        self._prepare_read()
        exprs = []
        for col, fn in aggs:
            if col == ROWS_COL:
                exprs.append(pl.len().alias("Rows"))
            else:
                exprs.append(AGG_FUNCS[fn](pl.col(col)).alias(f"{fn} of {col}"))
        if not exprs:
            exprs = [pl.len().alias("Rows")]
        lf = self._filtered_lazy().drop(RID)
        if not keys:
            return self._collect(lf.select(exprs))
        if pivot_col:
            g = self._collect(lf.group_by(keys + [pivot_col]).agg(exprs[0]))
            name = g.columns[-1]
            g = g.with_columns(pl.col(pivot_col).cast(pl.String).fill_null("(blank)"))
            return g.pivot(on=pivot_col, index=keys, values=name, aggregate_function="first").sort(keys, nulls_last=True)
        return self._collect(lf.group_by(keys).agg(exprs)).sort(keys, nulls_last=True)

    def chart_data(self, x, y, agg, kind, max_points=5000):
        """Returns (x_values, y_values, note). y may be ROWS_COL to count rows."""
        self._prepare_read()
        lf = self._filtered_lazy()
        note = ""
        if kind == "Scatter":
            df = lf.select(pl.col(x).cast(pl.Float64, strict=False), pl.col(y).cast(pl.Float64, strict=False)).drop_nulls()
            n = self._collect(df.select(pl.len())).item()
            if n > max_points:   # every k-th row: cheap even for files on disk
                step = n // max_points + 1
                df = self._collect(df.gather_every(step))
                note = f"{df.height:,} evenly spaced points of {n:,} rows."
            else:
                df = self._collect(df)
            return df[x].to_list(), df[y].to_list(), note
        val = pl.len().alias("v") if y == ROWS_COL else AGG_FUNCS[agg](pl.col(y)).alias("v")
        g = lf.group_by(x).agg(val)
        if kind == "Line":
            g = self._collect(g).sort(x, nulls_last=True)
            if g.height > max_points:
                note = f"Showing the first {max_points:,} of {g.height:,} points."
                g = g.head(max_points)
        else:
            g = self._collect(g).sort("v", descending=True, nulls_last=True)
            limit = 12 if kind == "Pie" else 40
            if g.height > limit:
                note = f"Top {limit} of {g.height:,} groups."
                g = g.head(limit)
        return [fmt_value(v) for v in g[x].to_list()], g["v"].to_list(), note

    @recorded
    def join(self, other_path, left_key, right_key, how, opts=None):
        other, _ = read_table(other_path, opts)
        other = other.drop(RID, strict=False)

        def fn():
            left = self.base
            l_on, r_on = left_key, right_key
            ldt, rdt = self.schema[left_key], other.schema[right_key]
            o = other
            if ldt != rdt:
                left = left.with_columns(pl.col(left_key).cast(pl.String).alias("__k__"))
                o = o.with_columns(pl.col(right_key).cast(pl.String).alias("__k__"))
                l_on = r_on = "__k__"
            res = left.join(o, left_on=l_on, right_on=r_on, how=how, suffix=" (2)", coalesce=True)
            res = res.drop("__k__", strict=False)
            if how != "full":
                res = res.sort(RID, maintain_order=True)
            else:
                res = res.sort(RID, nulls_last=True, maintain_order=True)
            if how in ("semi", "anti"):
                self._renumber(res)
            else:
                self.regions = []
                self.base = res.drop(RID).with_row_index(RID)
            self.recalc()
            self._rebuild_view()
            return self.base.height
        return self._mutate(fn)

    @recorded
    def join_sheet(self, sheet, left_key, right_key, how):
        """Merge with another OPEN sheet (its rows as shown), like Merge Queries in Power Query."""
        import query
        from largefile import _new_path, _remove
        tmp = _new_path("merge", ".parquet")
        query._sheet_frame(sheet).sink_parquet(tmp)
        if getattr(self, "large", False):           # read lazily (maybe later, in one pass): kept until closed
            self.__dict__.setdefault("_keep_files", set()).add(tmp)
            return self.join(tmp, left_key, right_key, how)
        try:
            return self.join(tmp, left_key, right_key, how)
        finally:
            _remove(tmp)

    # ---- saving
    def _export_source(self, view_only):
        """(columns, total rows, get_chunk(start, n)) of what Save / Export writes."""
        self.commit()
        if view_only:
            idx = self.view_idx
        elif self.sort_spec:
            idx = self.base.lazy().sort([c for c, _ in self.sort_spec], descending=[d for _, d in self.sort_spec],
                                        nulls_last=True, maintain_order=True).select(RID).collect().to_series()
        else:
            idx = None
        data = self.base.drop(RID)
        total = data.height if idx is None else idx.len()

        def chunk(start, n):
            return data.slice(start, n) if idx is None else data.select(pl.all().gather(idx.slice(start, n)))
        return list(data.columns), total, chunk

    def _trim_empty_tail(self):
        """A new sheet is saved with the rows that are used, not with its empty rows below (like Excel)."""
        if not getattr(self, "growable", False) or self.view_idx is not None or self.base.height < 2:
            return
        mask = pl.any_horizontal([pl.col(c).is_not_null() & (pl.col(c).cast(pl.String) != "") for c in self.columns])
        last = self.base.select(pl.when(mask).then(pl.col(RID)).otherwise(None).max()).item()
        if last is not None and last + 1 < self.base.height:
            self.base = self.base.head(last + 1)
        cols = list(self.columns)
        used = [bool(self.base.select((pl.col(c).is_not_null() & (pl.col(c).cast(pl.String) != "")).any()).item())
                or c in self.formulas for c in cols]
        keep = max((i for i, u in enumerate(used) if u), default=-1) + 1
        if 0 < keep < len(cols):                 # unused empty columns at the right are not saved
            self.base = self.base.drop(cols[keep:])

    def export_excel(self, path, view_only=False):
        from excel_io import EXCEL_MAX_ROWS, write_xlsx
        self.commit()
        if not view_only:
            self._trim_empty_tail()
        cols, total, chunk = self._export_source(view_only)
        if total > 20 * (EXCEL_MAX_ROWS - 1):
            raise FormulaError(f"{total:,} rows would need {total // (EXCEL_MAX_ROWS - 1) + 1} Excel sheets. "
                               "Filter the data first, or save as CSV or Parquet.")
        vs = getattr(self, "xlsx_view", None) or {}
        # live row-wise formula columns are written as real Excel formulas when the rows come out in sheet order
        same_order = not view_only and self.view_idx is None and not self.sort_spec
        base = getattr(self, "xlsx_sheet_name", None) or os.path.splitext(os.path.basename(path))[0][:25] or "Sheet"
        write_xlsx(path, cols, total, chunk, sheet_base=base,
                   formats=getattr(self, "col_formats", None), table=self._xlsx_table(cols, view_only),
                   hidden=vs.get("hidden"), widths=vs.get("colw"), frozen=vs.get("frozen", (0, 0)),
                   formulas={c: t for c, t in self.formulas.items() if not self.formula_has_agg(c)} if same_order else None,
                   extra_sheets=getattr(self, "xlsx_extra", None), **self._xlsx_styles(cols, view_only))
        return total

    def formula_has_agg(self, col):
        agg = getattr(self, "formula_agg", None)
        if agg is not None and col in agg:
            return bool(agg[col])
        try:
            return bool(self._compile_info(self.formulas[col], self.formula_anchor.get(col) or 0)[1].has_agg)
        except Exception:  # noqa: BLE001
            return True

    def _xlsx_table(self, cols, view_only):
        """The table to write with the sheet: the whole sheet, or its range when the rows come out in the stored order."""
        t = getattr(self, "table", None)
        if not t:
            return None
        reg = t.get("range")
        if not reg:
            return t
        try:
            if view_only or self.view_idx is not None or self.sort_spec:
                return None
            rids = reg["rids"] if reg.get("rids") is not None else list(range(reg["rid0"], reg["rid1"] + 1))
            allr = self.rids_range(0, self.n_rows - 1)
            p0 = int((allr == reg["hdr"]).arg_max())
            n = len(rids)
            if p0 + n > self.n_rows or allr.slice(p0, n).to_list() != list(rids) or n < 2:
                return None
            ci = [cols.index(c) for c in reg["cols"] if c in cols]
            if not ci or ci != list(range(ci[0], ci[0] + len(ci))):
                return None
            return dict(t, range=None, xrange={"row": p0, "nrows": n, "c0": ci[0], "c1": ci[-1]})
        except Exception:  # noqa: BLE001
            return None

    def _xlsx_styles(self, cols, view_only):
        """Manual cell formatting for the Excel export: whole columns always, single cells when the rows come out
        in the order shown on screen."""
        ks = dict(getattr(self, "col_styles", None) or {})
        cs = getattr(self, "cell_styles", None) or {}
        by_pos = {}
        if cs:
            try:
                if self.view_idx is None and not self.sort_spec:
                    rid_pos = None
                elif view_only:
                    rid_pos = {int(r): i for i, r in enumerate(self.rids_range(0, self.n_rows - 1).to_list())}
                else:
                    cs = {}
                for rid, d in cs.items():
                    pos = rid if (rid_pos is None) else rid_pos.get(rid)
                    if pos is not None:
                        by_pos[pos] = {cols.index(c): st for c, st in d.items() if c in cols}
            except Exception:  # noqa: BLE001
                by_pos = {}
        return {"col_styles": ks, "cell_styles": by_pos}

    def save(self, path, view_only=False, separator=None, excel_bom=False):
        if path.lower().endswith(".xlsx"):
            rows = self.export_excel(path, view_only)
            self.dirty = self.dirty if view_only else False
            return rows
        self.commit()
        if not view_only:
            self._trim_empty_tail()
        sep = separator or self.separator or ","
        tmp = path + ".tmp-gigarow"
        if view_only or self.sort_spec:
            if view_only:
                idx = self.view_idx if self.view_idx is not None else None
            else:
                idx = self.base.lazy().sort([c for c, _ in self.sort_spec], descending=[d for _, d in self.sort_spec],
                                            nulls_last=True, maintain_order=True).select(RID).collect().to_series()
            total = self.base.height if idx is None else idx.len()
        else:
            idx, total = None, self.base.height
        data = self.base.drop(RID)
        if path.lower().endswith((".parquet", ".pq")):
            (data if idx is None else data.select(pl.all().gather(idx))).write_parquet(tmp)
        elif idx is None:
            data.write_csv(tmp, separator=sep, include_bom=excel_bom)
        else:   # write in chunks so a sorted / filtered save does not double the memory
            step = 2_000_000
            with open(tmp, "wb") as fh:
                if excel_bom:
                    fh.write(b"\xef\xbb\xbf")
                if total == 0:
                    data.head(0).write_csv(fh, separator=sep)
                for start in range(0, total, step):
                    part = data.select(pl.all().gather(idx.slice(start, step)))
                    part.write_csv(fh, separator=sep, include_header=(start == 0))
        os.replace(tmp, path)
        rows = total
        if not view_only:
            self.path = path
            self.title = os.path.basename(path)
            self.separator = sep
            self.dirty = False
        return rows
