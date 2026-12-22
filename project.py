"""Gigarow project files (*.gigarow): every open sheet with its data, formulas, filters, sorting, number formats,
column widths, conditional formatting and frozen/hidden columns, in one file.

The file is a zip: manifest.json + one Parquet file per sheet (+ one per filled-formula range). Parquet is already
compressed, so members are stored. Also used for auto-save / crash recovery.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import zipfile

import polars as pl

from cellrefs import shared_key
from engine import RID, Document

FORMAT = "gigarow-project"
EXT = ".gigarow"


def _write_data(doc, path):
    if getattr(doc, "large", False):
        doc.commit()
        doc._plan(overlay=True).sort(RID).drop(RID).sink_parquet(path)
    else:
        doc.commit()
        doc.base.drop(RID).write_parquet(path)


def sheet_state(sheet) -> dict:
    """What the grid shows on top of the data (kept with the project)."""
    g = sheet.grid
    return {"widths": dict(g.colw), "formats": dict(g.formats), "zoom": g.zoom,
            "cond": list(getattr(sheet.doc, "cond_formats", []) or []),
            "frozen_cols": getattr(g, "frozen_cols", 0), "frozen_rows": getattr(g, "frozen_rows", 0), "hidden": sorted(getattr(g, "hidden", set()) or []),
            "summary": dict(getattr(g, "summary", {}) or {}),
            "styles": __import__("cellstyle").to_state(sheet.doc),
            "validations": dict(getattr(sheet.doc, "validations", None) or {}),
            "table": getattr(sheet.doc, "table", None),
            "auto_refresh": getattr(sheet.doc, "auto_refresh", None),
            "query_title": getattr(sheet.doc, "query_title", None),
            "params": dict(__import__("query").PARAMS)}


def _link(doc):
    """The source file a sheet can be rebuilt from (so the project need not contain its data), or None."""
    if getattr(doc, "untracked", False) or doc.regions:
        return None
    q = getattr(doc, "query", None)
    if not q and doc.path and str(doc.path).lower().endswith((".csv", ".tsv", ".txt")):
        q = {"kind": "csv", "path": doc.path, "opts": {}}
    if q and q.get("kind") == "csv" and os.path.isfile(q.get("path", "")):
        return q
    return None


def save(path: str, items, progress=None, light: bool = False) -> int:
    """items: [(doc, state dict)]. Writes atomically. Returns the number of sheets.
    light=True: a sheet that came from a CSV file and holds only replayable steps is stored as a link + recipe."""
    tmpdir = tempfile.mkdtemp(prefix="gigarow-save-")
    manifest = {"format": FORMAT, "version": 1, "sheets": []}
    files = []
    try:
        for i, (doc, state) in enumerate(items):
            if progress:
                progress(i, doc.title)
            data = f"sheet{i}.parquet"
            link = _link(doc) if light else None
            if link:
                data = None
            else:
                _write_data(doc, os.path.join(tmpdir, data))
                files.append(data)
            regions = []
            for k, r in enumerate(doc.regions):
                rf = f"sheet{i}-range{k}.parquet"
                pl.DataFrame({"rid": r["rids"].cast(pl.UInt32)}).write_parquet(os.path.join(tmpdir, rf))
                files.append(rf)
                regions.append({"col": r["col"], "text": r["text"], "anchor": int(r["anchor"]), "rids": rf})
            manifest["sheets"].append({
                "title": doc.title, "data": data, "large": bool(getattr(doc, "large", False)), "light": bool(link),
                "source": getattr(doc, "source", None) if isinstance(getattr(doc, "source", None), str) else None,
                "query": link or getattr(doc, "query", None), "separator": getattr(doc, "separator", ","),
                "formulas": dict(doc.formulas),
                "formula_anchor": {c: a for c, a in doc.formula_anchor.items()},
                "regions": regions, "filter": doc.filter_text, "sort": [list(x) for x in (doc.sort_spec or [])],
                "col_filters": getattr(doc, "col_filters", {}) or {}, "recipe": list(getattr(doc, "recipe", []) or []),
                "state": state or {},
            })
        out = path + ".tmp-gigarow"
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
            z.writestr("manifest.json", json.dumps(manifest, default=str, indent=1))
            for f in files:
                z.write(os.path.join(tmpdir, f), f)
        os.replace(out, path)
    finally:
        for f in os.listdir(tmpdir):
            try:
                os.remove(os.path.join(tmpdir, f))
            except OSError:
                pass
        try:
            os.rmdir(tmpdir)
        except OSError:
            pass
    return len(items)


def _load_light(sh):
    """A project sheet stored as a link: read the source file again and replay the recorded steps."""
    import recipes
    from engine import Document, LoadOptions
    q = sh["query"]
    if not os.path.isfile(q["path"]):
        raise ValueError(f"The data file of sheet “{sh['title']}” was not found:\n{q['path']}\n\n"
                         "Put the file back in its place (or open the project on the computer it was saved on).")
    opts = LoadOptions(**q.get("opts", {}))
    if sh.get("large"):
        from largefile import DiskDocument
        doc = DiskDocument.open(q["path"], opts)
    else:
        doc = Document.open(q["path"], opts)
    doc.path = None
    doc.title = sh["title"]
    doc.query, doc.source = q, q["path"]
    doc.recipe = []
    skipped = recipes.apply_tolerant(doc, sh.get("recipe") or [])
    if skipped:
        doc.load_note = ("The data file changed; these steps no longer fit and were skipped:\n\n" +
                         "\n".join(f"{n}. {d} – {why}" for n, d, why in skipped))
    doc.col_filters = sh.get("col_filters") or {}
    doc.cond_formats = (sh.get("state") or {}).get("cond", [])
    doc.col_formats = (sh.get("state") or {}).get("formats", {})
    doc.undo_stack, doc.redo_stack = [], []
    doc.dirty = False
    return doc


def _restore(doc, sh, z):
    doc.formulas = dict(sh.get("formulas") or {})
    doc.formula_anchor = {c: a for c, a in (sh.get("formula_anchor") or {}).items()}
    doc.regions = []
    for r in sh.get("regions") or []:
        with z.open(r["rids"]) as f:
            rids = pl.read_parquet(f, glob=False).get_column("rid").cast(pl.UInt32)
        doc.regions.append({"col": r["col"], "text": r["text"], "anchor": r["anchor"], "rids": rids,
                            "key": shared_key(r["text"], r["anchor"], doc.columns.index(r["col"]))
                            if r["col"] in doc.columns else None})
    for c, t in doc.formulas.items():
        try:
            _, comp = doc._compile_info(t, doc.formula_anchor.get(c), info_only=True)
            doc.formula_deps[c] = comp.deps
            if hasattr(doc, "formula_agg"):
                doc.formula_agg[c] = comp.has_agg
        except Exception:  # noqa: BLE001  (a broken formula is reported on recalculation)
            doc.formula_deps[c] = set()
    if sh.get("sort"):
        doc.set_sort([tuple(x) for x in sh["sort"]])
    if sh.get("filter"):
        doc.set_filter(sh["filter"])
    doc.col_filters = sh.get("col_filters") or {}
    doc.cond_formats = (sh.get("state") or {}).get("cond", [])
    doc.col_formats = (sh.get("state") or {}).get("formats", {})
    doc.query = sh.get("query")
    doc.source = sh.get("source")
    doc.recipe = list(sh.get("recipe") or [])
    doc.undo_stack, doc.redo_stack = [], []
    doc.dirty = False
    return doc


def load(path: str):
    """Returns [(doc, state)]. Large sheets are opened in large-file mode from an extracted copy."""
    out = []
    if not zipfile.is_zipfile(path):
        raise ValueError("This is not a Gigarow project file, or it is damaged.")
    with zipfile.ZipFile(path) as z:
        if "manifest.json" not in z.namelist():
            raise ValueError("This is not a Gigarow project file.")
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("format") != FORMAT:
            raise ValueError("This is not a Gigarow project file.")
        for sh in manifest["sheets"]:
            if sh.get("light"):
                doc = _load_light(sh)
                doc.project_path = path
                out.append((doc, sh.get("state") or {}))
                continue
            if sh.get("large"):
                from largefile import DiskDocument, _new_path, _remove
                target = _new_path("project")
                try:
                    with z.open(sh["data"]) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst, 16 << 20)
                    doc = DiskDocument.open(target)      # (makes a copy of its own)
                finally:
                    _remove(target)
                doc.owned.add(doc.src_cache)
                doc.title = sh["title"]
                doc.path = None
            else:
                with z.open(sh["data"]) as f:
                    df = pl.read_parquet(f, glob=False)
                doc = Document(df, title=sh["title"], separator=sh.get("separator", ","))
            doc.project_path = path
            out.append((_restore(doc, sh, z), sh.get("state") or {}))
    return out


def recovery_dir() -> str:
    from largefile import cache_dir
    d = os.path.join(cache_dir(), "recovery")
    os.makedirs(d, exist_ok=True)
    return d
