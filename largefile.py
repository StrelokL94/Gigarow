"""
Large-file mode: files bigger than the computer's memory.

The CSV is converted once (streaming, low memory) into a Parquet cache on disk
with a hidden row-id column. Only the rows on screen are read into memory.
Filters, sorts, group-by, statistics, find and saving run as streaming
queries over the cache, so memory use stays roughly constant whatever the
file size. Sorting keeps only the sort keys in memory and rearranges the rows
on disk in memory-sized buckets.

Differences from the in-memory mode, shown to the user in the status bar:
  * cell edits are kept aside and shown immediately; formula columns that
    depend on edited cells update when you press F9 (Recalculate) or save
  * operations that change rows (delete, insert, dedupe, merge) rewrite the
    cache, which takes about as long as a save
  * undo keeps the last 3 steps (each step may be a copy of the file on disk)
"""
from __future__ import annotations

import codecs
import dataclasses
import cellstyle
import sheetlinks
import glob
import contextlib
import hashlib
import logging
import json
import math
import os
import re
import shutil
import sys
import time
import uuid

import polars as pl

from engine import (BAD_CHARS_NOTE, LONG_ROWS_NOTE, RID, Document, LoadOptions, _coerce, _holds_something, _sample,
                    as_text_expr, cast_expr, detect_encoding, fmt_value, is_long_row_error, late_encoding, month_order,
                    plain_exprs, plain_table, read_exact, search_text, sniff_delimiter, stream, sure_dates, typed_texts,
                    wide_start)
from cellrefs import REF_ERROR, RowMap, rename_column_refs
from formula import FormulaError, compile_formula_ex, is_spill_formula
from recipes import recorded
from version import APP_ID

_OTHER_ROWS = re.compile(r"\$?\b[A-Za-z]{1,3}\$?\d+\b|\bROWS?\s*\(", re.I)     # A5, $B$2, ROW(): depends on row numbers

SORT_BUDGET = int(os.environ.get("GIGAROW_SORT_MB", "256")) * 1024 ** 2   # working memory of one sort bucket
ROW_GROUP = 50_000
U32MAX = 4_294_967_295
MAX_UNDO_DISK = 3


# ----------------------------------------------------------------------------- helpers
def collect(lf: pl.LazyFrame) -> pl.DataFrame:
    """Streaming collect (constant memory where possible) on Polars 1.x and 2.x."""
    return stream(lf)


def cache_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    custom = os.environ.get("GR_CACHE_DIR")
    path = custom or os.path.join(base, APP_ID, "cache")
    os.makedirs(path, exist_ok=True)
    return path


def free_disk_gb(path=None) -> float:
    try:
        return shutil.disk_usage(path or cache_dir()).free / 1e9
    except OSError:
        return float("inf")


def available_ram_bytes() -> int:
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:  # noqa: BLE001
        return 4 * 1024 ** 3


def scan_parts(path) -> pl.LazyFrame:
    """A Parquet file, or a folder with the parts of one."""
    if os.path.isdir(path):
        path = sorted(glob.glob(os.path.join(glob.escape(path), "*.parquet")))
    return pl.scan_parquet(path, glob=False)


def _new_path(prefix, suffix=".parquet"):
    return os.path.join(cache_dir(), f"{prefix}-{uuid.uuid4().hex[:12]}{suffix}")


def _remove(path):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def other_instances() -> list[int]:
    """Process ids of other running Gigarow windows and batch runs (they share the cache folder)."""
    try:
        import psutil
    except ImportError:
        return []
    me = psutil.Process()
    own = {me.pid, *(p.pid for p in me.parents()), *(p.pid for p in me.children(recursive=True))}
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        if p.info["pid"] in own:
            continue
        name = (p.info["name"] or "").lower()
        if name.startswith("gigarow") or name.startswith("python") and any(
                os.path.basename(a).lower() == "gigarow.py" for a in p.info["cmdline"] or ()):
            out.append(p.info["pid"])
    return out


# files the program makes in the cache folder for as long as a sheet is open. (Not "dbraw-": the rows kept for
# "only new rows" database sources may be gone from the database.)
_LEFTOVERS = ("src-", "work-", "view-", "tmp-", "project-", "query-", "folder-", "merge-", "gigarow-db-")


def prune_cache() -> int:
    """Delete what sessions that crashed left behind. Called when the program starts, before a file is opened."""
    old, now = [], time.time()
    for p in glob.glob(os.path.join(glob.escape(cache_dir()), "*")):
        try:
            if os.path.basename(p).startswith(_LEFTOVERS) and now - os.path.getmtime(p) > 86400:
                old.append(p)
        except OSError:
            pass
    if not old:
        return 0
    try:
        if other_instances():                       # they may be in use there
            return 0
    except Exception:  # noqa: BLE001
        return 0
    for p in old:
        _remove(p)
    logging.getLogger("Gigarow").info("cache: %d old files removed", len(old))
    return len(old)


def _transcode_to_utf8(path, encoding, out):
    dec = codecs.getincrementaldecoder(encoding)(errors="replace")
    with open(path, "rb") as fi, open(out, "w", encoding="utf-8", newline="") as fo:
        while True:
            chunk = fi.read(16 * 1024 * 1024)
            if not chunk:
                fo.write(dec.decode(b"", final=True))
                break
            fo.write(dec.decode(chunk))


def _low_memory_needed() -> bool:
    """The memory-saving CSV reader is ~20% slower; only use it when the computer has little free RAM."""
    try:
        import psutil
        return psutil.virtual_memory().available < 6e9
    except Exception:  # noqa: BLE001
        return True


LAST_OPEN: dict = {}          # how the last file was opened: {"cached": bool, "secs": float, "gb": float}


def convert_to_cache(path: str, opts: LoadOptions | None = None):
    """CSV/TSV/Parquet -> Parquet cache with a row id. Reused while the source file is unchanged."""
    t0 = time.time()
    out, info = _convert_to_cache(path, opts)
    LAST_OPEN.update(cached=bool(info.get("_cached")), secs=time.time() - t0, gb=os.path.getsize(path) / 1e9)
    info.pop("_cached", None)
    logging.getLogger("Gigarow").info("large-file open: %s", LAST_OPEN)
    return out, info


def _convert_to_cache(path: str, opts: LoadOptions | None = None, _wide=False):
    import formula
    opts = opts or LoadOptions()
    st = os.stat(path)
    # (v5: not the copies older versions made: 31/01/24 was the year 24, long rows were cut, codes became numbers)
    key = hashlib.sha1(f"v5|{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{opts}|{formula.DAY_FIRST}"
                       .encode()).hexdigest()[:20]
    out = os.path.join(cache_dir(), f"src-{key}.parquet")
    meta_path = out + ".json"
    if os.path.exists(out) and os.path.exists(meta_path):
        os.utime(out)
        with open(meta_path, encoding="utf-8") as f:
            info = json.load(f)
        info["_cached"] = True
        return out, info
    need = st.st_size / 1e9 * 0.8
    if free_disk_gb() < need:
        raise OSError(f"Not enough free disk space for large-file mode: about {need:.1f} GB needed in {cache_dir()}.")
    info = {"separator": ",", "encoding": "utf8", "note": ""}
    tmp = _new_path("tmp")
    temp_text = temp_wide = None
    try:
        if path.lower().endswith((".parquet", ".pq")):
            lf = pl.scan_parquet(path, glob=False)
            plain, info["note"] = plain_exprs(lf.drop(RID, strict=False).collect_schema())
            lf.drop(RID, strict=False).with_columns(plain).with_row_index(RID).sink_parquet(tmp, row_group_size=ROW_GROUP)
        else:
            raw = _sample(path)
            enc = opts.encoding or detect_encoding(raw)
            sep = opts.separator or sniff_delimiter(raw.decode("utf-8" if "utf8" in enc else enc, errors="replace"))
            info.update(separator=sep, encoding=enc)
            src = path
            if "utf8" not in enc:
                temp_text = _new_path("tmp", ".csv")
                _transcode_to_utf8(path, enc, temp_text)
                src = temp_text
            # guessed from the start of the file: read strictly, so that other characters further down are noticed
            guessed = not opts.encoding and enc == "utf8-lossy"
            kw = dict(separator=sep, has_header=opts.has_header, encoding="utf8" if guessed else "utf8-lossy",
                      truncate_ragged_lines=True, try_parse_dates=opts.parse_dates and not opts.all_text,
                      low_memory=False, glob=False)
            if opts.all_text:
                kw["infer_schema"] = False
            else:
                kw["infer_schema_length"] = 50000
            if opts.decimal_comma and sep != ",":
                kw["decimal_comma"] = True
            if _wide:                                      # rows with more values than the first line
                extra, temp_wide = [], _new_path("tmp", ".csv")
                with open(src, "rb") as f, open(temp_wide, "wb") as g:
                    start, extra = wide_start(f, sep, opts.has_header)
                    g.write(start)
                    shutil.copyfileobj(f, g, 1 << 22)
                src = temp_wide
                some = collect(pl.scan_csv(src, separator=sep, has_header=opts.has_header, encoding="utf8-lossy",
                                           infer_schema=False, truncate_ragged_lines=True, glob=False)
                               .select([_holds_something(c).fill_null(False).alias(c) for c in extra])).row(0)
                last = max((i for i, x in enumerate(some) if x), default=-1)
                unused = extra[last + 1:]
                if last >= 0 and opts.has_header:
                    info["note"] = LONG_ROWS_NOTE.format(extra[0] if not last else f"{extra[0]} – {extra[last]}")
            dates = {}
            if not opts.all_text:
                from engine import _head_bytes, date_columns, date_exprs, fast_schema
                _sch = fast_schema(src, kw, opts.parse_dates)
                if opts.parse_dates:
                    dates = date_columns(_head_bytes(src, 300), dict(kw, encoding="utf8-lossy"), opts.day_first)
                if _sch:
                    _sch.update({c: pl.String for c, v in dates.items() if c in _sch and not (v and v[3])})
                    kw["schema"] = _sch
                    kw["try_parse_dates"] = False
                    kw.pop("infer_schema_length", None)

            kw["truncate_ragged_lines"] = _wide             # (an error tells that there are longer rows)

            def write(lf):
                if _wide:
                    lf = lf.drop(unused)
                info["dates"] = {}
                texts = {c: v for c, v in dates.items() if lf.collect_schema().get(c) == pl.String}
                if texts:
                    lf = lf.with_columns(date_exprs(lf, texts, opts.day_first, info["dates"]))
                lf.with_row_index(RID).sink_parquet(tmp, row_group_size=ROW_GROUP)

            def scan(schema):
                return pl.scan_csv(src, schema=schema, **{k: v for k, v in kw.items() if k != "schema"})
            schema = kw.get("schema")
            try:
                if schema:
                    read_exact(scan, schema, write)
                else:
                    write(pl.scan_csv(src, **kw))
            except Exception as first:  # noqa: BLE001  mixed types further down -> all text
                _remove(tmp)
                if is_long_row_error(first, opts.has_header) and not _wide:
                    return _convert_to_cache(path, opts, True)
                real = late_encoding(path) if guessed else None
                if real:
                    out, info = _convert_to_cache(path, dataclasses.replace(opts, encoding=real))
                    if real == "utf8-lossy" and not info["note"]:
                        info["note"] = BAD_CHARS_NOTE
                    return out, info
                if "schema" in kw:
                    from engine import sample_rows
                    if sample_rows(src, sep)[1] <= 60:  # narrow file: the old full inference is cheap
                        try:
                            k2 = dict(kw); k2.pop("schema")
                            k2.update(infer_schema_length=50000, try_parse_dates=opts.parse_dates,
                                      truncate_ragged_lines=True)
                            sch = dict(pl.scan_csv(src, **k2).collect_schema())
                            sch.update({c: pl.String for c, t in schema.items()
                                        if t == pl.String and (sch.get(c, t).is_numeric() or c in dates)})
                            read_exact(lambda s: pl.scan_csv(src, **k2, schema_overrides={
                                c: t for c, t in s.items() if t == pl.String}), sch, write)
                            sure_dates(pl.scan_parquet(tmp, glob=False), dates, info["dates"])
                            os.replace(tmp, out)
                            with open(meta_path, "w", encoding="utf-8") as f:
                                json.dump(info, f)
                            prune_cache()
                            return out, info
                        except Exception:  # noqa: BLE001
                            _remove(tmp)
                kw.pop("infer_schema_length", None)
                kw.pop("decimal_comma", None)
                kw.pop("schema", None)
                kw.update(infer_schema=False, try_parse_dates=False, truncate_ragged_lines=True)
                dates = {}
                write(pl.scan_csv(src, **kw))
                info["note"] = (info["note"] + "\n\n" if info["note"] else "") + (
                                "Some columns had mixed types, so everything was loaded as text "
                                f"(change types with Data ▸ Change type). Detail: {str(first)[:200]}")
            if dates:
                sure_dates(pl.scan_parquet(tmp, glob=False), dates, info["dates"])
        os.replace(tmp, out)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(info, f)
    finally:
        _remove(tmp)
        for t in (temp_text, temp_wide):
            if t:
                _remove(t)
    prune_cache()
    return out, info


class _FrameProxy:
    """Lets XLOOKUP/VLOOKUP read two columns of the disk data."""

    def __init__(self, doc, base=None):
        self.doc = doc
        self.base = base

    def select(self, *exprs):
        return collect((self.base if self.base is not None else self.doc._plan()).select(*exprs))

    def run(self, fn):
        """fn(the data as a lazy table), calculated in one pass over the file."""
        return collect(fn(self.base if self.base is not None else self.doc._plan()))


# ----------------------------------------------------------------------------- the document
class DiskDocument(Document):
    large = True
    STATE_FORMULAS = (3, 4, 13, 14, 6)

    def state_rows(self, st):
        return st[11]

    def __init__(self, cache_path, path=None, title=None, separator=",", note=""):
        # deliberately not calling Document.__init__: there is no in-memory DataFrame
        self.src_cache = cache_path
        self.cache = cache_path
        self.steps = []              # row-wise lazy steps applied on top of the cache
        self.view_path = None        # filtered/sorted copy (file or folder of parts)
        self.view_from = 0           # steps that came after the view was built
        self.view_n = 0
        self.view_idx = None         # kept for the GUI: not None while a view is active
        self.path = path
        self.title = title or (os.path.basename(path) if path else "Untitled")
        self.separator = separator
        self.load_note = note
        self.overlay = {}
        self.formulas = {}
        self.formula_deps = {}
        self.formula_agg = {}
        self.formula_anchor = {}
        self.regions = []
        self._pending = None          # writes collected by batch() and done in one pass
        self._empty_cols = set()
        self.filter_text = None
        self.sort_spec = []
        self.undo_stack, self.redo_stack = [], []
        self.dirty = False
        self.recipe, self.recipe_redo, self.version = [], [], 0
        self.data_stamp = __import__("lookupindex").new_stamp()
        self.formula_errors = {}
        self.owned = set()
        self.stale_formulas = False
        self._refresh_meta(count=True)

    @classmethod
    def open(cls, path, opts=None):
        cache, info = convert_to_cache(path, opts)
        return cls(cache, path=path, separator=info["separator"], note=info["note"])

    # ---- plans
    def _scan(self):
        return pl.scan_parquet(self.cache, glob=False)

    def _apply_steps(self, lf, steps):
        for st in steps:
            lf = st(lf)
        return lf

    def _plan(self, overlay=True):
        lf = self._apply_steps(self._scan(), self.steps)
        return self._join_overlay(lf) if overlay and self.overlay else lf

    def _view_scan(self, overlay=False):
        lf = self._apply_steps(scan_parts(self.view_path), self.steps[self.view_from:])
        return self._join_overlay(lf) if overlay and self.overlay else lf

    def _source(self, overlay=True):
        """What the user sees: the view if there is one, else everything."""
        return self._view_scan(overlay) if self.view_path else self._plan(overlay)

    def _refresh_meta(self, count=False):
        sch = self._plan(overlay=False).collect_schema()
        self._rid_dtype = sch[RID]
        self._schema = {c: t for c, t in sch.items() if c != RID}
        if count:
            self._total = collect(self._scan().select(pl.len())).item()

    # ---- overlay of cell edits
    def _overlay_frames(self):
        by_col = {}
        for (rid, c), v in self.overlay.items():
            if c in self._schema:
                by_col.setdefault(c, ([], []))
                by_col[c][0].append(rid)
                by_col[c][1].append(v)
        out = []
        for c, (rids, vals) in by_col.items():
            new, dt = _coerce(vals, self._schema[c])
            df = pl.DataFrame({RID: pl.Series(rids, dtype=self._rid_dtype), "\x00v": new.cast(dt),
                               "\x00f": pl.Series([True] * len(rids))})
            out.append((c, df, dt))
        return out

    def _join_overlay(self, lf, eager=False):
        for c, ov, dt in self._overlay_frames():
            if dt != self._schema[c]:
                lf = lf.with_columns((as_text_expr(pl.col(c), self._schema[c]) if dt == pl.String
                                      else pl.col(c).cast(dt, strict=False)).alias(c))
            right = ov if eager else ov.lazy()
            lf = (lf.join(right, on=RID, how="left", maintain_order="left")
                  .with_columns(pl.when(pl.col("\x00f").fill_null(False)).then(pl.col("\x00v")).otherwise(pl.col(c)).alias(c))
                  .drop("\x00v", "\x00f"))
        return lf

    # ---- basic info
    @property
    def columns(self):
        return list(self._schema)

    @property
    def schema(self):
        """Column types as the sheet has them now, including cell edits not yet written to the file
        (text typed into a number column makes it a text column, like in normal mode)."""
        out = dict(self._schema)
        if self.overlay:
            by_col = {}
            for (_, c), v in self.overlay.items():
                if c in out:
                    by_col.setdefault(c, []).append(v)
            for c, vals in by_col.items():
                out[c] = _coerce(vals, self._schema[c])[1]
        return out

    @property
    def _total(self):
        """Rows in the data (counted when first needed after a step that was chained but not written yet)."""
        if getattr(self, "_total_v", None) is None:
            self._total_v = collect(self._plan(overlay=False).select(pl.len())).item()
        return self._total_v

    @_total.setter
    def _total(self, v):
        self._total_v = v

    @property
    def n_rows(self):
        return self.view_n if self.view_path else self._total

    @property
    def n_cols(self):
        return len(self._schema)

    @property
    def total_rows(self):
        return self._total

    def _collect(self, lf):
        return collect(lf)

    def _prepare_read(self):
        pass

    def rid_at(self, pos):
        if not self.view_path:
            return int(pos)
        return int(self._view_scan().slice(int(pos), 1).select(RID).collect().item())

    def rids_at(self, positions):
        positions = [int(p) for p in positions]
        if not self.view_path:
            return positions
        if not positions:
            return []
        lo, hi = min(positions), max(positions)
        if hi - lo < 200_000:      # typical: a block selected on screen
            ids = self._view_scan().slice(lo, hi - lo + 1).select(RID).collect().to_series()
            return [int(ids[p - lo]) for p in positions]
        want = pl.DataFrame({"\x00pos": pl.Series(positions, dtype=pl.UInt64)})
        got = collect(self._view_scan().select(RID).with_row_index("\x00pos")
                      .with_columns(pl.col("\x00pos").cast(pl.UInt64))
                      .join(want.lazy(), on="\x00pos", how="inner"))
        m = dict(zip(got["\x00pos"].to_list(), got[RID].to_list()))
        return [int(m[p]) for p in positions]

    def get_block(self, offset, n, text=fmt_value):
        n = max(0, min(n, self.n_rows - offset))
        if n == 0:
            return [], [], set()
        blk = self._source(overlay=False).slice(offset, n).collect()
        return self._format_block(blk, text)

    def nonempty_mask(self, ci):
        c = self.columns[ci]
        s = self._source(overlay=False).select(pl.col(c)).collect().get_column(c)
        return s.is_not_null() & (s.cast(pl.String) != "")

    def cell_value(self, rid, col):
        if (rid, col) in self.overlay:
            return self.overlay[(rid, col)]
        return self._plan(overlay=False).filter(pl.col(RID) == rid).select(col).collect().item()

    # ---- undo / redo with files on disk
    def _state(self):
        return (self.cache, list(self.steps), dict(self.overlay), dict(self.formulas), dict(self.formula_deps),
                dict(self.formula_agg), self.filter_text, list(self.sort_spec), self.view_path, self.view_from,
                self.view_n, self._total_v, self.stale_formulas, dict(self.formula_anchor),
                [dict(r) for r in self.regions], set(self._empty_cols), cellstyle.snapshot(self))

    def _restore(self, st):
        self._moves_new = ()
        (self.cache, self.steps, self.overlay, self.formulas, self.formula_deps, self.formula_agg,
         self.filter_text, self.sort_spec, self.view_path, self.view_from, self.view_n, self._total_v,
         self.stale_formulas, self.formula_anchor, self.regions, self._empty_cols, styles) = st
        cellstyle.restore(self, styles)
        self.view_idx = True if self.view_path else None
        self._refresh_meta()

    def files_in_use(self) -> set:
        keep = {self.cache, self.view_path, self.src_cache, self.src_cache + ".json"} | set(getattr(self, "_keep_files", ()))
        for st in self.undo_stack + self.redo_stack:
            keep.update({st[0], st[8]})
        return {p for p in keep if p}

    def _gc(self):
        keep = self.files_in_use()
        for f in list(self.owned):
            if f not in keep:
                _remove(f)
                self.owned.discard(f)

    def _remember(self, st):
        if not getattr(self, "_rec_depth", 0):
            self.untracked = True          # a change a recipe cannot replay (typed cells, pasted values ...)
        self.undo_stack.append(st)
        del self.undo_stack[:-MAX_UNDO_DISK]
        self.redo_stack.clear()
        self.dirty = True
        self._bump()
        self._gc()

    def _mutate(self, fn):
        st = self._state()
        try:
            result = fn()
        except Exception:
            self._restore(st)
            self._gc()
            raise
        self._remember(st)
        return result

    def close(self):
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.cache = self.src_cache
        self.view_path = None
        self._gc()
        if self.src_cache in self.owned:          # made for this sheet only (a query, a combined folder)
            _remove(self.src_cache)
            _remove(self.src_cache + ".json")
            self.owned.discard(self.src_cache)
        for f in getattr(self, "_keep_files", ()):  # copies of other sheets read by merge steps
            _remove(f)
        self._keep_files = set()

    # ---- formulas
    def compile(self, text, anchor=None):
        expr, comp = self._compile_ex(text, anchor=anchor)
        return expr, comp.deps

    def _compile_info(self, text, anchor=None, few_rows=False, rids=None, info_only=False):
        return self._compile_ex(text, None, anchor, few_rows, rids, info_only)

    def _compile_ex(self, text, base=None, anchor=None, few_rows=False, rids=None, info_only=False):
        """Aggregates (SUM, COUNTIF...) are computed once with a streaming pass and used as numbers,
        so the formula itself works row by row and never needs the whole column in memory."""
        src = base if base is not None else self._plan()

        def scalar(e):
            return collect(src.select(e.alias("\x00s"))).item()
        # the types of the data being calculated (a number column may have become text through an edit)
        try:
            schema = dict(src.collect_schema())
        except Exception:  # noqa: BLE001
            schema = self.schema

        def cell(col, row):                             # $B$1 as it is in the data being calculated now
            if not 0 < row <= self._total:
                raise FormulaError(f"Row {row} does not exist")
            return collect(base.filter(pl.col(RID) == row - 1).select(col)).item()
        return compile_formula_ex(text, self.columns, schema, RID, cell_lookup=self._cell_lookup if base is None else cell,
                                  frame=_FrameProxy(self, base), scalar_eval=scalar, anchor_row=anchor,
                                  few_rows=few_rows, rids=rids, info_only=info_only)

    def _cell_lookup(self, col, row):
        rid = row - 1
        if not 0 <= rid < self._total:
            raise FormulaError(f"Row {row} does not exist")
        return self.cell_value(rid, col)

    def eval_cell_formula(self, text, rid):
        expr, _ = self._compile_ex(text, anchor=rid, rids=[rid])
        return collect(self._plan().with_columns(expr.alias("\x00v")).filter(pl.col(RID) == rid).select("\x00v")).item()

    def preview_formula(self, text, n=30):
        expr, comp = self._compile_ex(text)
        vals = self._source().with_columns(expr.alias("\x00v")).select("\x00v").head(n).collect()["\x00v"].to_list()
        return vals, comp.deps

    def set_cells(self, items):
        """Edits are kept aside (shown at once). A typed formula is computed for its cell now;
        formulas that depend on edited cells update with F9 or when saving."""
        items = [(p, c, t) for p, c, t in items if 0 <= p < self.n_rows and c in self.columns]
        if not items:
            return False
        spill = [(p, c, t) for p, c, t in items if isinstance(t, str) and is_spill_formula(t)]
        if spill:                     # a list formula writes the cells below it: done in one pass over the file
            def run(d):
                for p, c, t in spill:
                    rid = d.rids_at([p])[0]
                    d._put_formula(c, t.strip(), rid, pl.Series([rid], dtype=pl.UInt32))
            self.batch(run)
            rest = [x for x in items if x not in spill]
            return self.set_cells(rest) if rest else False
        rids = self.rids_at([p for p, _, _ in items])
        anchors = [(rid, x) for rid, x in zip(rids, items)
                   if is_spill_formula(self._raw_formula_at(rid, x[1]) or "")]
        if anchors:              # typing over a list formula clears its list: one pass over the file, one undo step
            def wipe(d):
                for rid, (_, c, t) in anchors:
                    r = pl.Series([rid], dtype=pl.UInt32)
                    d._release(c, r)
                    d._scatter_values(c, r, pl.Series([t]))
            self.batch(wipe)
            done = {id(x) for _, x in anchors}
            rest = [x for x in items if id(x) not in done]
            return self.set_cells(rest) if rest else False
        st = self._state()
        try:
            for rid, (_, c, t) in zip(rids, items):
                r = pl.Series([rid], dtype=pl.UInt32)
                if isinstance(t, str) and t.startswith("=") and len(t) > 1:
                    text = t.strip()
                    expr, comp = self._compile_ex(text, anchor=rid, few_rows=True, rids=[rid])
                    self.overlay[(rid, c)] = collect(self._plan().with_columns(expr.alias("\x00v"))
                                                     .filter(pl.col(RID) == rid).select("\x00v")).item()
                    self._register_formula(c, text, rid, r, comp)
                else:
                    if self._is_formula_cell(rid, c):
                        self._release(c, r)
                    self.overlay[(rid, c)] = t
                if self.regions or any(c in d for d in self.formula_deps.values()):
                    self.stale_formulas = True
        except Exception:
            self._restore(st)
            raise
        self._remember(st)
        return False

    # ---- Excel-style fill: writes are collected and done in ONE pass over the file
    def rids_range(self, p0, p1):
        p0, p1 = max(0, p0), min(p1, self.n_rows - 1)
        if p1 < p0:
            return pl.Series([], dtype=pl.UInt32)
        if not self.view_path:
            return pl.int_range(p0, p1 + 1, eager=True, dtype=pl.UInt32)
        return self._view_scan().slice(p0, p1 - p0 + 1).select(RID).collect().to_series().cast(pl.UInt32)

    def values_at(self, col, rids):
        want = pl.DataFrame({RID: rids.cast(self._rid_dtype)}).with_row_index("\x00o")
        got = collect(self._plan().join(want.lazy(), on=RID, how="inner").select("\x00o", col)).sort("\x00o")
        return got.get_column(col)

    def _queue(self, op):
        if self._pending is None:
            self.batch(lambda d: d._pending.append(op))
        else:
            self._pending.append(op)

    def _scatter_values(self, col, rids, vals):
        self._queue(("values", col, rids.cast(pl.UInt32), vals))

    def _copy_values(self, src_col, dst_col, rids):
        self._queue(("copy", dst_col, rids.cast(pl.UInt32), src_col))

    def _spill_values(self, col, rids):
        return self.values_at(col, rids)

    def _put_formula(self, col, text, anchor, rids):
        text = text if text.strip().startswith("=") else "=" + text.strip()
        rids = rids.cast(pl.UInt32).unique().sort()
        if rids.len() == 1 and is_spill_formula(text):
            rids = self._spill_rids(col, int(rids[0]))
        expr, comp = self._compile_ex(text, anchor=anchor, rids=rids)
        if col in comp.deps and comp.needs_order and rids.len() > 1:
            raise FormulaError(f"A filled formula in column {col} refers to other rows of the same column "
                               f"(like =D1+1 in D2). Use Fill Series or ROW() for numbering instead.")
        self._register_formula(col, text, anchor, rids, comp)
        if col in self.formulas:
            self.formula_agg[col] = comp.has_agg
            self._queue(("whole", col, expr))
        else:
            self._queue(("formula", col, rids, expr))
        if rids.len() and is_spill_formula(text):
            self._spill_wide(col, text, int(rids[0]), comp)

    def put_formula(self, col, text, anchor, rids):
        return self.batch(lambda d: d._put_formula(col, text, anchor, rids))

    def put_values(self, col, rids, vals):
        def fn(d):
            d._release(col, rids.cast(pl.UInt32))
            d._scatter_values(col, rids, vals)
        return self.batch(fn)

    def batch(self, fn):
        def run():
            self._pending = []
            try:
                out = fn(self)
                ops = self._pending
                if ops:
                    touched = {op[1] for op in ops}
                    redo = [c for c, ds in self.formula_deps.items()
                            if c in self.formulas and c not in touched and set(ds) & touched]

                    def run_ops(lf):
                        lf = self._apply_ops(lf, ops)
                        for c in redo:                  # formula columns that read what was just changed
                            expr, _ = self._compile_ex(self.formulas[c], base=lf, anchor=self.formula_anchor.get(c))
                            lf = lf.with_columns(expr.alias(c))
                        return lf
                    self._rewrite(run_ops)
            finally:
                self._pending = None
            return out
        return self._mutate(run)

    def _merge(self, lf, col, rids, value_expr, value_dtype):
        """Cells rids of col take value_expr (evaluated row by row)."""
        cur = lf.collect_schema()[col]
        target = cur
        if value_dtype != cur and value_dtype != pl.Null:
            if col in self._empty_cols:
                target = value_dtype
            elif cur.is_numeric() and value_dtype.is_numeric():
                target = pl.Float64 if (cur.is_float() or value_dtype.is_float()) else pl.Int64
            else:
                target = pl.String
        flag = pl.DataFrame({RID: rids.cast(self._rid_dtype), "\x00f": pl.Series([True] * rids.len())}).lazy()
        if target == pl.String:            # numbers become text the way the sheet shows them (84, not 84.0)
            v_ = as_text_expr(value_expr, value_dtype) if value_dtype not in (pl.Null, pl.String) else \
                value_expr.cast(pl.String, strict=False)
            old_ = as_text_expr(pl.col(col), cur)
        else:
            v_ = value_expr.cast(target, strict=False)
            old_ = pl.col(col).cast(target, strict=False)
        lf = lf.with_columns(v_.alias("\x00v"))
        lf = lf.join(flag, on=RID, how="left", maintain_order="left")
        return lf.with_columns(pl.when(pl.col("\x00f").fill_null(False)).then(pl.col("\x00v"))
                               .otherwise(old_).alias(col)).drop("\x00v", "\x00f")

    def _apply_ops(self, lf, ops):
        for op in ops:
            kind, col = op[0], op[1]
            if kind == "whole":
                lf = lf.with_columns(op[2].alias(col))
            elif kind == "formula":
                rids, expr = op[2], op[3]
                dt = lf.select(expr.alias("\x00t")).collect_schema()["\x00t"]
                lf = self._merge(lf, col, rids, expr, dt)
            elif kind == "copy":
                rids, src = op[2], op[3]
                lf = self._merge(lf, col, rids, pl.col(src), lf.collect_schema()[src])
            else:                                   # values
                rids, vals = op[2], op[3]
                if vals.len() == 1 and rids.len() != 1:
                    lf = self._merge(lf, col, rids, pl.lit(vals[0], dtype=vals.dtype), vals.dtype)
                else:
                    frame = pl.DataFrame({RID: rids.cast(self._rid_dtype), "\x00w": vals}).lazy()
                    lf = lf.join(frame, on=RID, how="left", maintain_order="left")
                    lf = self._merge(lf, col, rids, pl.col("\x00w"), vals.dtype).drop("\x00w")
            self._empty_cols.discard(col)
        return lf

    def _with_formulas(self, lf):
        self.formula_errors = {}                     # like in normal mode: report it and go on with the others
        for col, text in self.formulas.items():
            try:
                expr, _ = self._compile_ex(text, base=lf, anchor=self.formula_anchor.get(col))
            except FormulaError as e:
                self.formula_errors[col] = str(e).split("\n")[0][:300]
                expr = pl.lit(None, dtype=lf.collect_schema().get(col, pl.String))
            lf = lf.with_columns(expr.alias(col))
        for r in self.regions:
            few = r["rids"].len() <= 5000
            try:
                expr, comp = self._compile_ex(r["text"], base=lf, anchor=r["anchor"], few_rows=few, rids=r["rids"])
            except FormulaError as e:
                self.formula_errors[f"{r['col']} ({r['text']})"] = str(e).split("\n")[0][:300]
                if REF_ERROR in r["text"]:           # the cell it used was deleted: do not keep showing the old number
                    lf = self._merge(lf, r["col"], r["rids"], pl.lit(None), pl.Null)
                continue
            if few and not (comp.has_agg or comp.needs_order or comp.array_out):
                lf = self._merge_few(lf, r["col"], r["rids"], expr)     # a few cells: computed only for them
                continue
            if few:
                expr, comp = self._compile_ex(r["text"], base=lf, anchor=r["anchor"], rids=r["rids"])
            dt = lf.select(expr.alias("\x00t")).collect_schema()["\x00t"]
            lf = self._merge(lf, r["col"], r["rids"], expr, dt)
        return lf

    def _merge_few(self, lf, col, rids, expr):
        """A formula in a few cells of a huge file: evaluated for those rows only, then put in place."""
        want = rids.cast(self._rid_dtype)
        vals = collect(lf.filter(pl.col(RID).is_in(want.implode())).select(pl.col(RID), expr.alias("\x00nv")))
        joined = lf.join(vals.lazy(), on=RID, how="left", maintain_order="left")
        return self._merge(joined, col, rids, pl.col("\x00nv"), vals.schema["\x00nv"]).drop("\x00nv")

    @contextlib.contextmanager
    def deferred(self):
        """Replaying many steps (Refresh, Applied steps): instead of each step writing the whole file again, the
        steps are chained into one plan and the data is written ONCE at the end – one pass over the data."""
        if getattr(self, "_defer", False):
            yield
            return
        self._defer, self._defer_dirty, self._defer_view = True, False, False
        try:
            yield
        finally:
            self._defer = False
            if self._defer_dirty:
                self._rewrite()                      # writes the whole chain once (and builds the view)
            elif self._defer_view:
                self._rebuild_view()

    def _flush_deferred(self):
        """Write the chained steps now (a step is about to read all the data, better from a file)."""
        self._defer = False
        try:
            self._rewrite()
        finally:
            self._defer, self._defer_dirty = True, False

    def _rewrite(self, fn=None, renumber=False):
        """Materialise everything (steps, edits, formulas, fn) into a new cache file."""
        if getattr(self, "_defer", False) and not self.overlay and not self.stale_formulas and not self.regions:
            def step(lf, f=fn, r=renumber):
                if f:
                    lf = f(lf)
                return lf.drop(RID).with_row_index(RID) if r else lf
            self.steps.append(step)
            self._defer_dirty = True
            self._refresh_meta()
            self._total = None                       # counted only if something asks for it
            self._defer_view = True
            return
        lf = self._plan(overlay=True)
        if (self.overlay or self.stale_formulas) and (self.formulas or self.regions):
            lf = self._with_formulas(lf)
        if fn:
            lf = fn(lf)
        if renumber:
            lf = lf.drop(RID).with_row_index(RID)
        out = _new_path("work")
        self.owned.add(out)
        lf.sink_parquet(out, row_group_size=ROW_GROUP)
        self.cache, self.steps, self.overlay = out, [], {}
        self.stale_formulas = False
        self._refresh_meta(count=True)
        self._rebuild_view()      # the old filtered/sorted copy no longer matches the data

    def commit(self):
        """F9 / before saving: write edits into the data and recalculate formulas."""
        if not self.overlay and not self.stale_formulas:
            return True

        self._mutate(self._rewrite)
        return True

    def recalc(self, changed=None):
        self.commit()

    @recorded
    def add_formula_column(self, name, text, overwrite=False):
        name = name.strip()
        if not name or name == RID:
            raise FormulaError("Column name is empty or reserved")

        def fn():
            if name in self.columns and not overwrite:
                raise FormulaError(f"Column '{name}' already exists")
            expr, comp = self._compile_ex(text)
            if name in comp.deps:
                raise FormulaError("A formula column cannot refer to itself")
            collect(self._plan(overlay=False).head(5).with_columns(expr.alias(name)))   # validate early
            if comp.has_agg and getattr(self, "_defer", False) and self._defer_dirty:
                self._flush_deferred()
                expr, comp = self._compile_ex(text)
            if self.overlay or comp.has_agg:
                # edits pending, or the formula needs other rows (lookups, SUM ...): computing it for every screen
                # would repeat the whole job each time you scroll, so calculate it once and keep the values
                lf = self._plan(overlay=True)
                need = [c for c in comp.deps if c in self.columns]
                try:
                    # the answer is worked out from the columns the formula reads (not the whole wide table),
                    # then streamed into the new data file next to everything else
                    ser = collect(lf.select(need + [RID]).select(expr.alias(name))).get_column(name)
                    self._rewrite(lambda lf2: lf2.with_columns(ser))
                except Exception:  # noqa: BLE001  anything unusual: the plain way
                    self._rewrite(lambda lf2: lf2.with_columns(expr.alias(name)))
            else:     # computed on the fly, only for the rows you look at
                self._add_step(lambda lf, e=expr, nm=name: lf.with_columns(e.alias(nm)))
            self.formulas[name] = text if text.strip().startswith("=") else "=" + text.strip()
            self.formula_deps[name] = comp.deps
            self.formula_agg[name] = comp.has_agg
        return self._mutate(fn)

    @recorded
    def materialize(self, col):
        def fn():
            self.formulas.pop(col, None)
            self.formula_deps.pop(col, None)
            self.formula_agg.pop(col, None)
            self.formula_anchor.pop(col, None)
            self.regions = [r for r in self.regions if r["col"] != col]
        return self._mutate(fn)

    # ---- view: filter and sort
    def _filtered_lazy(self):
        lf = self._plan(overlay=True)
        if self.filter_text:
            expr, _ = self.compile(self.filter_text)
            lf = lf.filter(expr.fill_null(False))
        return lf

    def _rebuild_view(self):
        if getattr(self, "_defer", False):
            self._defer_view = True
            return
        if not self.filter_text and not self.sort_spec:
            self.view_path, self.view_idx, self.view_n = None, None, 0
            return
        # the same sort/filter on the same data comes back at once (the earlier result is still on disk)
        memo = getattr(self, "_view_memo", None)
        if memo is None:
            memo = self._view_memo = {}
        key = None if (self.overlay or self.formulas or self.stale_formulas) else (
            self.cache, tuple(map(id, self.steps)), self.filter_text, tuple(self.sort_spec))
        if key is not None and key in memo and os.path.exists(memo[key][0]):
            out, n = memo[key]
            self.view_path, self.view_from, self.view_idx, self.view_n = out, len(self.steps), True, n
            return
        if self.sort_spec:
            out = self._external_sort(self._filtered_lazy(), self.sort_spec)
        else:
            out = _new_path("view")
            self.owned.add(out)
            self._filtered_lazy().sink_parquet(out, row_group_size=ROW_GROUP)
        self.view_path, self.view_from, self.view_idx = out, len(self.steps), True
        self.view_n = collect(self._view_scan().select(pl.len())).item()
        if key is not None:
            memo[key] = (out, self.view_n)

    def _external_sort(self, lf, spec):
        """Sample sort on disk. Rows are split into ordered buckets using boundaries taken from a
        sample of the keys (row id as the final tie-breaker, so buckets are even); each bucket is
        sorted in memory on its own. Peak memory ~ one bucket, whatever the file size."""
        keys = [c for c, _ in spec]
        desc = [bool(d) for _, d in spec]
        filt = self._filter_expr()
        n = self._total
        bytes_per_row = max(64, os.path.getsize(self.cache) / max(1, n) * 6)
        budget = max(128 * 1024 ** 2, min(available_ram_bytes() // 8, SORT_BUDGET))
        bucket_rows = max(50_000, int(budget / bytes_per_row))
        chunk = min(bucket_rows, 1_000_000)
        n_buckets = max(1, math.ceil(n / bucket_rows))
        out_dir = _new_path("view", "")
        os.makedirs(out_dir)
        self.owned.add(out_dir)
        sort_by, sort_desc = keys + [RID], desc + [False]
        bounds = []
        if n_buckets > 1:
            step = max(1, n // (n_buckets * 200))
            sample = collect(lf.select(keys + [RID]).gather_every(step))
            sample = sample.sort(sort_by, descending=sort_desc, nulls_last=True)
            if sample.height:
                for j in range(1, n_buckets):
                    bounds.append(sample.row(min(sample.height - 1, j * sample.height // n_buckets)))
                bounds = [b for i, b in enumerate(bounds) if i == 0 or b != bounds[i - 1]]

        def ge(bound):
            """Expression: the row comes at or after `bound` in the sort order."""
            expr = pl.col(RID) >= bound[-1]
            for k, d, bv in reversed(list(zip(keys, desc, bound[:-1]))):
                c = pl.col(k)
                if bv is None:                       # nulls sort last
                    gt, eq = pl.lit(False), c.is_null()
                else:
                    gt = c.is_null() | ((c < bv) if d else (c > bv))
                    eq = (c == bv)
                expr = gt.fill_null(False) | (eq.fill_null(False) & expr)
            return expr

        bucket_expr = pl.sum_horizontal([ge(b).cast(pl.UInt32) for b in bounds]) if bounds else pl.lit(0)
        tmp_dir = _new_path("tmp", "")
        os.makedirs(tmp_dir)
        try:
            base = self._plan(overlay=False)
            for start in range(0, n, chunk):
                df = base.slice(start, chunk).collect()
                if self.overlay:
                    df = self._join_overlay(df.lazy()).collect()
                if filt is not None:
                    df = df.filter(filt)
                if df.height == 0:
                    continue
                df = df.with_columns(bucket_expr.alias("\x00b"))
                for part in df.partition_by("\x00b"):
                    b = int(part["\x00b"][0])
                    part.drop("\x00b").write_parquet(os.path.join(tmp_dir, f"b{b:06d}-{start:012d}.parquet"))
                del df
            written = 0
            for b in range(len(bounds) + 1):
                files = sorted(glob.glob(os.path.join(tmp_dir, f"b{b:06d}-*.parquet")))
                if not files:
                    continue
                df = pl.concat([pl.read_parquet(f, glob=False) for f in files], how="vertical_relaxed")
                df.sort(sort_by, descending=sort_desc, nulls_last=True).write_parquet(
                    os.path.join(out_dir, f"part-{b:06d}.parquet"), row_group_size=ROW_GROUP)
                written += 1
                del df
                for f in files:
                    _remove(f)
            if not written:
                collect(self._plan(overlay=False).head(0)).write_parquet(os.path.join(out_dir, "part-000000.parquet"))
        finally:
            _remove(tmp_dir)
        return out_dir

    def _filter_expr(self):
        if not self.filter_text:
            return None
        expr, _ = self.compile(self.filter_text)
        return expr.fill_null(False)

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

    # ---- rows (rewrite the cache)
    def _formulas_need_f9(self):
        """Do formulas have to be calculated again after rows were deleted? (Not when every formula only reads its
        own row.)"""
        return bool(self.regions) or any(self.formula_agg.get(c) or _OTHER_ROWS.search(t)
                                         for c, t in self.formulas.items())

    def _follows_rows(self):
        """Is there anything (formulas, formatting ...) that has to move when rows are deleted?"""
        return bool(self.regions or getattr(self, "cell_styles", None) or _OTHER_ROWS.search(self.filter_text or "")
                    or (getattr(self, "table", None) or {}).get("range") or sheetlinks.watched(self)
                    or any(_OTHER_ROWS.search(t) for t in self.formulas.values()))

    def _drop_rows(self, fn, dropped=None):
        """Write the file again without the rows fn removes from a plan. dropped: their row ids, when known."""
        if dropped is None and self._follows_rows():
            if self.overlay or self.stale_formulas:
                self._rewrite()                      # fn has to look at calculated values
            left = collect(fn(self._plan()).select(RID)).to_series().cast(pl.UInt32)
            every = pl.int_range(0, self._total, eager=True, dtype=pl.UInt32)
            dropped = every.filter(~every.is_in(left.implode()))
        if dropped is None:
            self._rewrite(fn, renumber=True)
        else:
            n_old = self._total

            def run(lf):                             # (formulas waiting for F9 were just calculated with the old rows)
                lf = fn(lf)
                for col, ids in self._move_rows(RowMap(dropped), n_old):
                    lf = lf.with_columns(pl.when(pl.col(RID).is_in(ids.cast(self._rid_dtype).implode())).then(None)
                                         .otherwise(pl.col(col)).alias(col))
                return lf
            chained, self._defer = getattr(self, "_defer", False), False      # run must happen now, and once
            try:
                self._rewrite(run, renumber=True)
            finally:
                if chained:
                    self._defer, self._defer_dirty, self._defer_view = True, False, True
        if self._formulas_need_f9():
            self.stale_formulas = True

    def delete_rows(self, positions):
        def fn():
            rids = sorted(set(self.rids_at(positions)))
            drop = pl.DataFrame({RID: pl.Series(rids, dtype=self._rid_dtype)}).lazy()
            self.overlay = {k: v for k, v in self.overlay.items() if k[0] not in set(rids)}
            self._drop_rows(lambda lf: lf.join(drop, on=RID, how="anti", maintain_order="left"),
                            pl.Series(rids, dtype=pl.UInt32))
            return len(rids)
        return self._mutate(fn)

    def insert_rows(self, pos, count=1):
        """Like Excel: new empty rows at pos (at the end while a filter or sort is shown)."""
        def fn():
            n = self.n_rows
            at = n if self.view_idx is not None or pos >= n else max(0, pos)
            split_rid = self.rids_at([at])[0] if at < n else None

            def add(lf):
                sch = lf.collect_schema()          # current types (edits may have turned a column into text)
                empty = pl.DataFrame({c: pl.Series([None] * count, dtype=t) for c, t in sch.items()}).lazy()
                if split_rid is None:
                    return pl.concat([lf, empty], how="vertical")
                return pl.concat([lf.filter(pl.col(RID) < split_rid), empty, lf.filter(pl.col(RID) >= split_rid)],
                                 how="vertical")
            total = self._total
            self._rewrite(add, renumber=True)
            self._move_rows(RowMap(at=total if split_rid is None else split_rid, count=count), total)
            if self.formulas or self.regions:
                self.stale_formulas = True       # the new rows get their formula values with F9 / save
            return at
        return self._mutate(fn)

    def _transform(self, exprs, order=None):
        if self.overlay:
            self._rewrite()
        self._add_step(lambda lf, ex=list(exprs), od=order: (lf.with_columns(ex) if od is None
                                                             else lf.with_columns(ex).select([RID] + od)))
        if self.filter_text or self.sort_spec:
            self._rebuild_view()

    def _keep_rows(self, keep):
        self._drop_rows(lambda lf, k=keep: lf.filter(k))

    @recorded
    def remove_duplicates(self, subset=None):
        def fn():
            before = self._total_v
            sub = list(subset or self.columns)        # fixed now: later steps may add columns
            self._drop_rows(lambda lf, sub=sub: lf.unique(subset=sub, keep="first", maintain_order=True))
            if before is None or self._total_v is None:          # (chained in a refresh: not counted)
                return 0
            return before - self._total
        return self._mutate(fn)

    # ---- columns (cheap lazy steps)
    def _add_step(self, step):
        self.steps.append(step)
        self._refresh_meta()

    @recorded
    def add_column(self, name, at=None):
        def fn():
            nm = self._check_name(name)
            old = list(self.columns)
            cols = self.columns
            cols.insert(len(cols) if at is None else at, nm)
            self._add_step(lambda lf, nm=nm, cols=list(cols):
                           lf.with_columns(pl.lit(None, dtype=pl.String).alias(nm)).select([RID] + cols))
            self._empty_cols.add(nm)
            self._remap_refs(old)
        return self._mutate(fn)

    @recorded
    def delete_columns(self, cols):
        cols = [c for c in cols if c in self.columns]
        users = [f for f, d in self.formula_deps.items() if f not in cols and set(cols) & set(d)]
        if users:
            raise FormulaError(f"Cannot delete: formula column(s) {', '.join(users)} use it.")

        def fn():
            old = list(self.columns)
            self._add_step(lambda lf, cols=list(cols): lf.drop(cols))
            for c in cols:
                self.formulas.pop(c, None)
                self.formula_deps.pop(c, None)
                self.formula_anchor.pop(c, None)
            self.regions = [r for r in self.regions if r["col"] not in cols]
            self._remap_refs(old)
            self.overlay = {k: v for k, v in self.overlay.items() if k[1] not in cols}
            old_sort = list(self.sort_spec)
            self.sort_spec = [(c, d) for c, d in self.sort_spec if c not in cols]
            changed = old_sort != self.sort_spec
            if self.filter_text:
                try:
                    self.compile(self.filter_text)
                except FormulaError:
                    self.filter_text = None
                    changed = True
            if changed:
                self._rebuild_view()
        return self._mutate(fn)

    @recorded
    def first_row_as_headers(self):
        def fn():
            src = self._plan(overlay=True)
            names = self._names_from_row(collect(src.head(2)))
            back = dict(zip(self.columns, names))
            body = src.slice(1).drop(RID).rename(back)
            typed = typed_texts(lambda e: collect(body.select(e)), collect(body.head(2000)))
            self.sort_spec, self.filter_text, self._empty_cols = [], "", set()
            self._rewrite(lambda lf: lf.slice(1).rename(back).with_columns(typed), renumber=True)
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
            self._add_step(lambda lf, o=old, n=nm: lf.rename({o: n}))
            own = self._own_names()
            sheetlinks.record(self, name=(old, nm))
            fix = lambda t: rename_column_refs(t, old, nm, own, self.columns)  # noqa: E731
            self.formulas = {(nm if c == old else c): fix(t) for c, t in self.formulas.items()}
            self.formula_deps = {(nm if c == old else c): {nm if d == old else d for d in ds}
                                 for c, ds in self.formula_deps.items()}
            self.overlay = {(r, nm if c == old else c): v for (r, c), v in self.overlay.items()}
            self.formula_anchor = {(nm if c == old else c): a for c, a in self.formula_anchor.items()}
            for r in self.regions:
                r["text"] = fix(r["text"])
                if r["col"] == old:
                    r["col"] = nm
            self._empty_cols = {nm if c == old else c for c in self._empty_cols}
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
            self._add_step(lambda lf, cols=list(cols): lf.select([RID] + cols))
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
            self._add_step(lambda lf, cols=list(cols): lf.select([RID] + cols))
            self._remap_refs(old)
        return self._mutate(fn)

    @recorded
    def cast_column(self, col, kind):
        self._need(col)
        if col in self.formulas:
            raise FormulaError("Convert the formula column to values first.")

        def fn():
            before = collect(self._plan().select(pl.col(col).null_count())).item()
            dtype = self.schema[col]
            expr = cast_expr(col, kind, dtype, month_order(lambda e: collect(self._plan().select(e)).item(), col, kind, dtype))
            self._keep_errors(self._plan(), col, expr, kind)
            if self.overlay:
                self._rewrite()
            self._add_step(lambda lf, e=expr, c=col: lf.with_columns(e.alias(c)))
            after = collect(self._plan().select(pl.col(col).null_count())).item()
            if self.filter_text or any(c == col for c, _ in self.sort_spec):
                self._rebuild_view()   # the filter or sort may depend on the new type
            return after - before
        return self._mutate(fn)

    # ---- find / replace
    def find(self, text, start_pos=-1, start_col=None, cols=None, case=False, whole=False):
        if not text:
            return None
        cols = [c for c in (cols or self.columns) if c in self.columns]
        sch = self.schema
        mask = pl.any_horizontal([self._match_expr(c, text, case, whole, sch[c]) for c in cols]).fill_null(False)
        src = self._source(overlay=True).with_row_index("\x00pos")

        total = self.n_rows

        def first(after, stop=None):
            """First matching position after `after`: looks at a slice at a time (small ones first), so a hit
            near the cursor comes back at once and the rest of the file is read only when needed."""
            lo, size = after + 1, 50_000
            end = total if stop is None else min(stop, total)
            while lo < end:
                r = collect(src.slice(lo, min(size, end - lo)).filter(mask).select("\x00pos").head(1))
                if r.height:
                    return int(r.item())
                lo += size
                size = min(size * 4, 4_000_000)
            return None

        pos = first(start_pos)
        if pos is None and start_pos >= 0:
            pos = first(-1, start_pos + 1)
        if pos is None:
            return None
        row = self._source(overlay=True).slice(pos, 1).collect()
        for c in cols:
            v = row[c][0]
            sv = search_text(v)
            hit = (sv == text if case else sv.lower() == text.lower()) if whole else \
                (text in sv if case else text.lower() in sv.lower())
            if hit and not (pos == start_pos and start_col in cols and cols.index(c) <= cols.index(start_col)):
                return pos, c
        return pos, cols[0]

    @recorded
    def replace_all(self, text, repl, cols=None, case=False, whole=False, visible_only=False):
        def fn():
            total, news = self._replacements(text, repl, cols, case, whole, visible_only,
                                             lambda ex: collect(self._plan().select(ex)).row(0, named=True))
            if total:
                changed = {e.meta.output_name() for e in news}
                if self.overlay:
                    self._rewrite()
                self._add_step(lambda lf, ex=list(news): lf.with_columns(ex))
                if self.regions or any(changed & set(d) for d in self.formula_deps.values()):
                    self.stale_formulas = True             # formulas that use what was replaced: F9 / save
                if self.filter_text or self.sort_spec:
                    self._rebuild_view()
            return total
        return self._mutate(fn)

    # ---- merge
    @recorded
    def join(self, other_path, left_key, right_key, how, opts=None):
        if other_path.lower().endswith((".parquet", ".pq")) and opts is None:
            other = plain_table(pl.scan_parquet(other_path, glob=False))       # (no converted copy needed)
            if RID in other.collect_schema().names():
                other = other.drop(RID)
        else:
            other_cache, _ = convert_to_cache(other_path, opts)
            other = pl.scan_parquet(other_cache, glob=False).drop(RID)

        def fn():
            o = other
            ldt = self.schema[left_key]
            rdt = o.collect_schema()[right_key]
            l_on, r_on = left_key, right_key
            extra = None
            if ldt != rdt:
                extra = (as_text_expr(pl.col(left_key), ldt).alias("\x00k"),
                         as_text_expr(pl.col(right_key), rdt).alias("\x00k"))
                o = o.with_columns(extra[1])
                l_on = r_on = "\x00k"

            def j(lf):
                if extra:
                    lf = lf.with_columns(extra[0])
                order = "left" if how in ("left", "inner", "semi", "anti") else "left_right"
                res = lf.join(o, left_on=l_on, right_on=r_on, how=how, suffix=" (2)", coalesce=True,
                              maintain_order=order)
                return res.drop("\x00k", strict=False)
            self._rewrite(j, renumber=True)
            self.regions = []
            self.formulas, self.formula_deps = ({k: v for k, v in self.formulas.items() if k in self._schema},
                                                {k: v for k, v in self.formula_deps.items() if k in self._schema})
            return self._total_v if getattr(self, "_defer", False) else self._total
        return self._mutate(fn)

    # ---- save (streaming)
    def _export_lf(self, view_only):
        if view_only and self.view_path:
            lf = self._view_scan(overlay=True)
        elif not view_only and self.sort_spec:
            if self.filter_text:      # full data in sort order: sort everything (not just the filtered view)
                ft, self.filter_text = self.filter_text, None
                try:
                    tmp = self._external_sort(self._plan(overlay=True), self.sort_spec)
                finally:
                    self.filter_text = ft
                lf = scan_parts(tmp)
                lf = self._join_overlay(lf) if self.overlay else lf
            else:
                lf = self._view_scan(overlay=True)
        else:
            lf = self._plan(overlay=True)
        if self.stale_formulas or (self.overlay and self.formulas):
            lf = self._with_formulas(lf)
        return lf.drop(RID)

    def _export_source(self, view_only):
        tmp = _new_path("tmp")
        self.owned.add(tmp)
        self._export_lf(view_only).sink_parquet(tmp, row_group_size=ROW_GROUP)
        lf = pl.scan_parquet(tmp, glob=False)
        total = collect(lf.select(pl.len())).item()
        return lf.collect_schema().names(), total, lambda start, n: lf.slice(start, n).collect()

    def _blank_columns(self) -> set:
        n = collect(self._plan().select(pl.all().exclude(RID).null_count()))
        return {c for c in n.columns if n[c][0]}

    def export_excel(self, path, view_only=False):
        try:
            return Document.export_excel(self, path, view_only)
        finally:
            self._gc()

    def save(self, path, view_only=False, separator=None, excel_bom=False):
        if path.lower().endswith(".xlsx"):
            rows = self.export_excel(path, view_only)
            self.dirty = self.dirty if view_only else False
            return rows
        sep = separator or self.separator or ","
        lf = self._export_lf(view_only)
        tmp_out = path + ".tmp-gigarow"
        if path.lower().endswith((".parquet", ".pq")):
            lf.sink_parquet(tmp_out)
        else:
            if excel_bom:
                with open(tmp_out + ".body", "wb"):
                    pass
                lf.sink_csv(tmp_out + ".body", separator=sep)
                with open(tmp_out, "wb") as fo, open(tmp_out + ".body", "rb") as fi:
                    fo.write(b"\xef\xbb\xbf")
                    shutil.copyfileobj(fi, fo, 16 * 1024 * 1024)
                _remove(tmp_out + ".body")
            else:
                lf.sink_csv(tmp_out, separator=sep)
        os.replace(tmp_out, path)
        self._gc()
        rows = collect(pl.scan_parquet(path, glob=False).select(pl.len())).item() if path.lower().endswith((".parquet", ".pq")) \
            else (self.n_rows if view_only and self.view_path else self._total)
        if not view_only:
            self.path = path
            self.title = os.path.basename(path)
            self.separator = sep
            self.dirty = False
        return rows
