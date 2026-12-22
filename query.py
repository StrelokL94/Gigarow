"""Queries, like Excel's Power Query: a source + a list of applied steps that can be refreshed at any time.

  source   where the rows come from (file, folder, database, web, cloud, another sheet, several sheets appended)
  steps    the recorded changes (doc.recipe), replayed on every refresh – in one pass for big files
  layout   column order, widths, hidden and frozen columns (kept by a refresh)

Sources may contain parameters such as {Folder} or {Year}: they are filled in when the source is loaded, so one
change of a parameter moves every query that uses it.
"""
from __future__ import annotations

import copy
import os
import re

import polars as pl

PARAMS: dict = {}               # name -> value (set by the window from the settings / the project file)
SHEET_LOOKUP = None             # set by the window: title -> open document
_PARAM_RE = re.compile(r"\{([A-Za-z_][\w ]{0,40})\}")


# ------------------------------------------------------------------ parameters
def resolve(spec: dict) -> dict:
    """A copy of spec with {Parameter} replaced in every text field."""
    def fill(v):
        if isinstance(v, str):
            return _PARAM_RE.sub(lambda m: str(PARAMS[m.group(1)]) if m.group(1) in PARAMS else m.group(0), v)
        if isinstance(v, list):
            return [fill(x) for x in v]
        if isinstance(v, dict):
            return {k: fill(x) for k, x in v.items()}
        return v
    return fill(copy.deepcopy(spec))


def params_used(spec) -> set:
    out = set()

    def walk(v):
        if isinstance(v, str):
            out.update(m.group(1) for m in _PARAM_RE.finditer(v))
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
    walk(spec)
    return out


# ------------------------------------------------------------------ the spec of a sheet
def spec_of(doc):
    """The source of a sheet (None when it was typed in or pasted)."""
    spec = getattr(doc, "query", None)
    if spec:
        return spec
    p = getattr(doc, "path", None)
    if p and os.path.exists(p) and not p.lower().endswith((".gigarow", ".tgproj")):
        kind = "parquet" if p.lower().endswith((".parquet", ".pq")) else "csv"
        return {"kind": kind, "path": p, "opts": {}}
    return None


def describe_source(spec) -> str:
    if not spec:
        return "(no source)"
    k = spec.get("kind")
    if k == "sheet":
        return f"Sheet “{spec['sheet']}”"
    if k == "append":
        return "Append: " + " + ".join(f"“{s}”" for s in spec["sheets"])
    from getdata import describe
    try:
        return f"{k.upper() if k in ('csv', 'json', 'odbc') else k.title()}: {describe(spec)}"
    except Exception:  # noqa: BLE001
        return str(k)


def depends_on(doc) -> set:
    """Titles of the other sheets this sheet's query reads (source and merge steps)."""
    out = set()
    spec = getattr(doc, "query", None) or {}
    if spec.get("kind") == "sheet":
        out.add(spec["sheet"])
    elif spec.get("kind") == "append":
        out.update(spec["sheets"])
    for st in getattr(doc, "recipe", []) or []:
        if st.get("op") == "join_sheet":
            a = st.get("args", [])
            out.add(a[0] if a else st.get("kwargs", {}).get("sheet"))
    out.discard(None)
    return out


def refresh_order(docs) -> list:
    """Docs ordered so that every sheet comes after the sheets it reads (Refresh All). Cycles keep their order."""
    by_title = {d.title: d for d in docs}
    done, out, busy = set(), [], set()

    def visit(d):
        if id(d) in done or id(d) in busy:
            return
        busy.add(id(d))
        for t in sorted(depends_on(d)):
            if t in by_title:
                visit(by_title[t])
        busy.discard(id(d))
        done.add(id(d))
        out.append(d)
    for d in docs:
        visit(d)
    return out


# ------------------------------------------------------------------ loading a source
def _lookup(title):
    doc = SHEET_LOOKUP(title) if SHEET_LOOKUP else None
    if doc is None:
        raise ValueError(f"The sheet “{title}” is not open. Open it first (queries can read other open sheets).")
    return doc


def _sheet_frame(title) -> pl.LazyFrame:
    """What another sheet shows (its rows after filters, in its order), as a lazy table."""
    from bigtools import lazy_source
    return lazy_source(_lookup(title), view_only=True)


def _from_lazy(lf, title, large):
    from engine import Document
    if not large:
        return Document(lf.collect(), title=title)
    from engine import RID
    from largefile import DiskDocument, _new_path
    out = _new_path("query", ".parquet")
    lf.with_row_index(RID).sink_parquet(out)
    doc = DiskDocument(out, path=None, title=title)
    doc.owned.add(out)
    return doc


def _big_file(path) -> bool:
    try:
        from largefile import available_ram_bytes
        return os.path.getsize(path) * 4 > available_ram_bytes() * 0.5
    except OSError:
        return False


def load_source(spec, password=None, large=None, title=None, want=None):
    """Load the rows of a source into a new sheet (no steps applied yet). large=None decides by size."""
    from engine import Document, LoadOptions
    import getdata as G
    import dbsource
    r = resolve(spec)
    k = r["kind"]
    doc = None
    if k in ("csv", "parquet"):
        if not os.path.exists(r["path"]):
            raise FileNotFoundError(f"The source file was not found:\n{r['path']}")
        big = _big_file(r["path"]) if large is None else large
        if big:
            from largefile import DiskDocument
            doc = DiskDocument.open(r["path"], LoadOptions(**r.get("opts", {})) if k == "csv" else None)
        elif k == "parquet":
            doc = Document(pl.read_parquet(r["path"], glob=False), title=os.path.basename(r["path"]))
        else:
            doc = Document(G.read_table(r["path"], LoadOptions(**r.get("opts", {})))[0],
                           title=os.path.basename(r["path"]))
        doc.path = r["path"]
    elif k == "folder":
        files = G.folder_files(r["folder"], r.get("ftype", "csv"), r.get("recursive", False))
        if not files:
            raise FileNotFoundError(f"No files of this type in the folder:\n{r['folder']}")
        if large if large is not None else sum(os.path.getsize(f) for f in files) * 4 > \
                __import__("largefile").available_ram_bytes() * 0.5:
            # every file is converted once and kept: on the next refresh only new or changed files are read
            doc = G.combine_folder_large(files, r.get("ftype", "csv"), r.get("add_name", True),
                                         LoadOptions(**r.get("opts", {})), by_position=r.get("by_position", False))
        else:
            doc = Document(G.combine_folder(files, r.get("ftype", "csv"), LoadOptions(**r.get("opts", {})),
                                            r.get("add_name", True), by_position=r.get("by_position", False)),
                           title=os.path.basename(r["folder"].rstrip("\\/")))
    elif k in ("db", "odbc"):
        doc = dbsource.load_doc(r, password)
    elif k == "cloud":
        local = dbsource.fetch_cloud(r["url"])
        n = pl.scan_parquet(local, glob=False).select(pl.len()).collect().item()
        doc = dbsource.open_result(local, n, r.get("title", "cloud"))
    elif k == "web" and large:
        path, kind = G.fetch_url(r["url"])
        if kind in ("csv", "parquet"):
            from largefile import DiskDocument
            try:
                doc = DiskDocument.open(path)
            finally:
                G._rm(path)
            doc.path = None
    elif k == "sheet":
        src = _lookup(r["sheet"])
        doc = _from_lazy(_sheet_frame(r["sheet"]), r["sheet"],
                         getattr(src, "large", False) if large is None else large)
    elif k == "append":
        parts = [_sheet_frame(t) for t in r["sheets"]]
        big = any(getattr(_lookup(t), "large", False) for t in r["sheets"]) if large is None else large
        doc = _from_lazy(pl.concat(parts, how="diagonal_relaxed"), " + ".join(r["sheets"]), big)
    if doc is None:                                   # Excel, JSON, SQLite, web pages: small, in memory
        frames = G.load(r, password)
        t, df = next((f for f in frames if f[0] == want), frames[0])
        doc = Document(df, title=t)
    doc.query = spec
    doc.query_title = want or getattr(doc, "query_title", None) or title or doc.title
    if title:
        doc.title = title
    return doc


def preview_source(spec, password=None, n=500) -> pl.DataFrame:
    """The first rows of a source, quickly (for the Applied steps preview)."""
    from engine import LoadOptions
    import getdata as G
    import dbsource
    r = resolve(spec)
    k = r["kind"]
    if k == "csv":
        return G.read_table(r["path"], LoadOptions(**r.get("opts", {})), n_rows=n)[0]
    if k == "parquet":
        return pl.scan_parquet(r["path"], glob=False).head(n).collect()
    if k == "folder":
        files = G.folder_files(r["folder"], r.get("ftype", "csv"), r.get("recursive", False))
        return G.combine_folder(files[:20], r.get("ftype", "csv"), LoadOptions(**r.get("opts", {})),
                                r.get("add_name", True), by_position=r.get("by_position", False),
                                rows_per_file=max(1, n // max(1, min(len(files), 20)))).head(n)
    if k == "db":
        return dbsource.read(r, password, r["query"], n)
    if k == "cloud":
        u = r["url"]
        opts = dbsource.cloud_options(u) or None
        low = u.lower()
        if low.endswith((".parquet", ".pq", "*")):
            return pl.scan_parquet(u, storage_options=opts).head(n).collect()
        from engine import read_exact
        kw = dict(storage_options=opts, separator="\t" if low.split("?")[0].endswith(".tsv") else ",")
        schema = dict(pl.scan_csv(u, infer_schema_length=10000, **kw).collect_schema())
        return read_exact(lambda s: pl.scan_csv(u, schema=s, **kw).head(n), schema, lambda x: x.collect())
    if k == "sheet":
        return _sheet_frame(r["sheet"]).head(n).collect()
    if k == "append":
        return pl.concat([_sheet_frame(t).head(n) for t in r["sheets"]], how="diagonal_relaxed").head(n)
    frames = G.load(r, password)
    return frames[0][1].head(n)


# ------------------------------------------------------------------ replaying steps
def replay(doc, steps):
    """Apply steps, skipping the ones that no longer fit. Big files: chained and written in one pass.
    The names given to steps are kept."""
    import recipes
    n0 = len(getattr(doc, "recipe", []) or [])
    if getattr(doc, "large", False) and hasattr(doc, "deferred"):
        with doc.deferred():
            skipped = recipes.apply_tolerant(doc, steps)
    else:
        skipped = recipes.apply_tolerant(doc, steps)
    gone = {n for n, _d, _w in skipped}
    done = [st for i, st in enumerate(steps, 1) if i not in gone]
    rec = doc.recipe[n0:]
    if len(rec) == len(done):
        for r, st in zip(rec, done):
            if st.get("label"):
                r["label"] = st["label"]
    return skipped


def keep_layout(doc, order):
    """Columns the source gained go to the end; the others keep the order they had (not recorded as a step)."""
    now = list(doc.columns)
    known = [c for c in order if c in now]
    target = known + [c for c in now if c not in known]
    if target != now and len(target) == len(now):
        n = len(doc.recipe)
        try:
            doc.move_columns(target, 0)
        except Exception:  # noqa: BLE001
            pass
        del doc.recipe[n:]


def rebuild(old, steps, order=None, password=None, spec=None):
    """Load the source of `old` again and apply `steps` (Refresh, or after editing the steps).
    Returns (new document, skipped steps, change report)."""
    spec = spec or spec_of(old)
    if not spec:
        raise ValueError("This sheet was not loaded from a data source that can be refreshed.")
    want = getattr(old, "query_title", None)
    doc = load_source(spec, password, large=getattr(old, "large", False), title=old.title, want=want)
    for attr in ("project_path", "source", "auto_refresh"):
        if getattr(old, attr, None):
            setattr(doc, attr, getattr(old, attr))
    if spec.get("kind") in ("csv", "parquet") and getattr(old, "path", None):
        doc.path = old.path
    skipped = replay(doc, steps)
    keep_layout(doc, order or list(old.columns))
    doc.dirty = False
    return doc, skipped, change_report(old, doc, skipped)


def preview(spec, steps, password=None, n=500):
    """(document after the steps, skipped) for the first n rows of the source – shown while editing steps."""
    from engine import Document
    df = preview_source(spec, password, n)
    doc = Document(df, title="preview")
    skipped = replay(doc, steps)
    return doc, skipped


# ------------------------------------------------------------------ what changed in a refresh
def change_report(old, new, skipped=()) -> dict:
    oc, nc = list(old.columns), list(new.columns)
    try:
        before = old.total_rows
    except Exception:  # noqa: BLE001
        before = None
    rep = {"rows_before": before, "rows_after": new.total_rows, "shown_after": new.n_rows,
           "new_columns": [c for c in nc if c not in oc], "missing_columns": [c for c in oc if c not in nc],
           "skipped": list(skipped), "errors": [{"step": e["step"], "col": e["col"], "count": e["count"]}
                                                for e in getattr(new, "error_rows", [])]}
    return rep


def report_text(rep) -> str:
    out = []
    b, a = rep.get("rows_before"), rep.get("rows_after")
    if b is not None and a is not None:
        d = a - b
        out.append(f"Rows: {b:,} → {a:,} ({'+' if d >= 0 else ''}{d:,})")
    if rep.get("new_columns"):
        out.append("New columns: " + ", ".join(rep["new_columns"]))
    if rep.get("missing_columns"):
        out.append("Columns no longer there: " + ", ".join(rep["missing_columns"]))
    for e in rep.get("errors", []):
        out.append(f"{e['count']:,} values of “{e['col']}” could not be converted ({e['step']}) – "
                   f"Data ▸ Show conversion errors")
    if rep.get("skipped"):
        out.append(f"{len(rep['skipped'])} step(s) skipped:")
        out += [f"   {n}. {d} – {why}" for n, d, why in rep["skipped"]]
    return "\n".join(out)
