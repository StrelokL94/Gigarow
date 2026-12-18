"""Get Data, like Excel's Data ▸ Get Data: text/CSV with a preview, Excel workbooks and web pages with a
navigator, a whole folder of files combined into one table, JSON, SQLite and ODBC databases (SQL Server,
MySQL, PostgreSQL, Access, Oracle…), a URL, and the clipboard. Every loaded table remembers its source
(doc.query) so Data ▸ Refresh can load it again.

Passwords are never stored: a database refresh asks for it again.
"""
from __future__ import annotations

import glob
import io
import os
import re
import tempfile
import threading
import urllib.parse
import urllib.request
from html.parser import HTMLParser

import polars as pl

import query
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from engine import Document, LoadOptions, fmt_value, read_table
from i18n import tr

PREVIEW_ROWS = 200
TEXT_EXT = (".csv", ".tsv", ".txt", ".tab", ".dat")
EXCEL_EXT = (".xlsx", ".xlsm", ".xls", ".xlsb", ".ods")
PARQUET_EXT = (".parquet", ".pq")
JSON_EXT = (".json", ".jsonl", ".ndjson")


# ================================================================== loaders (no GUI; used by Refresh and tests)
def read_json(path: str) -> pl.DataFrame:
    if path.lower().endswith((".jsonl", ".ndjson")):
        return pl.read_ndjson(path)
    try:
        df = pl.read_json(path)
    except Exception:  # noqa: BLE001
        return pl.read_ndjson(path)
    # {"data": [...]} style: use the first list of records
    if df.height == 1 and any(isinstance(dt, pl.List) for dt in df.dtypes):
        for c, dt in zip(df.columns, df.dtypes):
            if isinstance(dt, pl.List) and isinstance(dt.inner, pl.Struct):
                return df.select(pl.col(c).explode()).unnest(c)
    return df


def flatten(df: pl.DataFrame) -> pl.DataFrame:
    """Nested JSON values (records, lists) become plain columns/text so they can be shown and edited."""
    for _ in range(3):
        structs = [c for c, t in zip(df.columns, df.dtypes) if isinstance(t, pl.Struct)]
        if not structs:
            break
        for c in structs:
            fields = df.get_column(c).struct.fields
            df = df.with_columns(pl.col(c).struct.rename_fields([f"{c}.{f}" for f in fields])).unnest(c)
    exprs = []
    for c, t in zip(df.columns, df.dtypes):
        if isinstance(t, pl.List) and not isinstance(t.inner, (pl.List, pl.Struct)):
            exprs.append(pl.col(c).list.eval(pl.element().cast(pl.String)).list.join(", ").alias(c))
        elif isinstance(t, (pl.List, pl.Array, pl.Object)):
            exprs.append(pl.col(c).map_elements(str, return_dtype=pl.String).alias(c))
    if exprs:
        df = df.with_columns(exprs)
    return df


_XL_LOCK = threading.Lock()
_XL_CACHE: dict = {}


def _excel_reader(path: str):
    """Opening a workbook parses it, so keep the last one open while its sheets are previewed."""
    import fastexcel
    key = (os.path.abspath(path), os.path.getmtime(path))
    rd = _XL_CACHE.get(key)
    if rd is None:
        _XL_CACHE.clear()
        rd = _XL_CACHE[key] = fastexcel.read_excel(path)
    return rd


def excel_sheets(path: str) -> list[str]:
    with _XL_LOCK:
        return list(_excel_reader(path).sheet_names)


def read_excel_sheet(path: str, sheet: str, n_rows: int | None = None) -> pl.DataFrame:
    with _XL_LOCK:
        return _excel_reader(path).load_sheet(sheet, n_rows=n_rows).to_polars()


def forget_excel():
    with _XL_LOCK:
        _XL_CACHE.clear()


def folder_files(folder: str, kind: str = "csv", recursive: bool = False) -> list[str]:
    ext = {"csv": TEXT_EXT, "parquet": PARQUET_EXT, "excel": EXCEL_EXT, "json": JSON_EXT}[kind]
    pattern = os.path.join(folder, "**", "*") if recursive else os.path.join(folder, "*")
    files = [f for f in glob.glob(pattern, recursive=recursive) if os.path.isfile(f) and f.lower().endswith(ext)]
    return sorted(files, key=lambda f: f.lower())


def resolve_folder_opts(files, opts=None):
    """One delimiter / encoding for the whole folder. 'Automatic' is decided once (majority vote over the
    first files) instead of per file, so every file is read the same way as the preview."""
    import dataclasses
    from collections import Counter
    from engine import _sample, detect_encoding, sniff_delimiter
    opts = opts or LoadOptions()
    if opts.separator and opts.encoding:
        return opts
    seps, encs = Counter(), Counter()
    for f in files[:5]:
        try:
            if f.lower().endswith((".parquet", ".pq")):
                continue
            raw = _sample(f, 1 << 18)
            enc = opts.encoding or detect_encoding(raw)
            encs[enc] += 1
            seps[sniff_delimiter(raw.decode("utf-8" if "utf8" in enc else enc, errors="replace"))] += 1
        except Exception:  # noqa: BLE001
            continue
    return dataclasses.replace(opts, separator=opts.separator or (seps.most_common(1)[0][0] if seps else None),
                               encoding=opts.encoding or (encs.most_common(1)[0][0] if encs else None))


def file_header(path, kind, opts=None):
    """Column names of one file, read cheaply (first line only)."""
    import csv
    from engine import _sample, detect_encoding
    opts = opts or LoadOptions()
    if kind == "parquet":
        return list(pl.read_parquet_schema(path))
    if kind != "csv":
        return list(_read_one(path, kind, opts, 1).columns)
    raw = _sample(path, 1 << 16)
    enc = opts.encoding or detect_encoding(raw)
    text = raw.decode("utf-8" if "utf8" in enc else enc, errors="replace").lstrip("\ufeff")
    line = text.split("\n", 1)[0].rstrip("\r")
    if not opts.has_header:
        n = len(next(csv.reader([line], delimiter=opts.separator or ",")))
        return [f"column_{i + 1}" for i in range(n)]
    return next(csv.reader([line], delimiter=opts.separator or ","))


def scan_layouts(files, kind="csv", opts=None):
    """Group files by their column layout: {tuple(columns): [files]} (first-seen order)."""
    from concurrent.futures import ThreadPoolExecutor
    opts = resolve_folder_opts(files, opts) if kind == "csv" else opts

    def one(f):
        try:
            return tuple(file_header(f, kind, opts))
        except Exception:  # noqa: BLE001
            return None
    with ThreadPoolExecutor(8) as ex:
        heads = list(ex.map(one, files))
    out: dict = {}
    for f, h in zip(files, heads):
        if h is not None:
            out.setdefault(h, []).append(f)
    return out


def _read_one(path, kind, opts, n_rows=None):
    if kind == "csv":
        df = read_table(path, opts, n_rows=n_rows)[0]
        blank = [c for c in df.columns if not c.strip()]     # trailing delimiter -> unnamed empty column
        return df.drop(blank) if blank else df
    if kind == "parquet":
        return pl.read_parquet(path, n_rows=n_rows)
    if kind == "excel":
        return read_excel_sheet(path, excel_sheets(path)[0], n_rows)
    df = flatten(read_json(path))
    return df.head(n_rows) if n_rows else df


def combine_folder(files, kind="csv", opts=None, add_name=True, n_rows=None, by_position=False,
                   rows_per_file=None) -> pl.DataFrame:
    """Stack files that have the same (or similar) columns; columns missing in a file are left empty.
    by_position: columns are matched by position and named like the first file (headers may differ)."""
    frames = []
    template = None
    if kind == "csv":
        opts = resolve_folder_opts(files, opts)
    for f in files:
        df = _read_one(f, kind, opts, rows_per_file or n_rows)
        if by_position:
            if template is None:
                template = list(df.columns)
            k = min(len(template), df.width)
            df = df.rename(dict(zip(df.columns[:k], template[:k]))) if df.columns[:k] != template[:k] else df
        if add_name:
            df = df.with_columns(pl.lit(os.path.basename(f)).alias("Source.Name"))
            df = df.select(["Source.Name"] + [c for c in df.columns if c != "Source.Name"])
        frames.append(df)
        if n_rows and sum(x.height for x in frames) >= n_rows:
            break
    if not frames:
        return pl.DataFrame()
    try:
        out = pl.concat(frames, how="diagonal_relaxed")
    except Exception:  # noqa: BLE001  (incompatible types: fall back to text)
        out = pl.concat([fr.cast(pl.String) for fr in frames], how="diagonal")
    return out.head(n_rows) if n_rows else out


def combine_folder_large(files, kind="csv", add_name=True, opts=None, by_position=False):
    """Folders too big for memory: every file is converted on disk, then streamed into one Parquet file
    and opened in large-file mode."""
    from largefile import ROW_GROUP, DiskDocument, _new_path, convert_to_cache
    from engine import RID
    scans = []
    template = None
    if kind == "csv":
        opts = resolve_folder_opts(files, opts)
    for f in files:
        if kind in ("csv", "parquet"):
            cache, _info = convert_to_cache(f, opts if kind == "csv" else None)
            lf = pl.scan_parquet(cache).drop(RID)
            blank = [c for c in lf.collect_schema().names() if not c.strip()]
            if blank:
                lf = lf.drop(blank)
        else:
            lf = _read_one(f, kind, None).lazy()
        if by_position:
            names = lf.collect_schema().names()
            if template is None:
                template = list(names)
            k = min(len(template), len(names))
            if names[:k] != template[:k]:
                lf = lf.rename(dict(zip(names[:k], template[:k])))
        if add_name:
            lf = lf.with_columns(pl.lit(os.path.basename(f)).alias("Source.Name"))
        scans.append(lf)
    out = _new_path("folder", ".parquet")
    combined = pl.concat(scans, how="diagonal_relaxed")
    if add_name:
        names = combined.collect_schema().names()
        combined = combined.select(["Source.Name"] + [c for c in names if c != "Source.Name"])
    # one pass: the combined rows are written once, already numbered (no second conversion); unchanged files
    # come from their cached copies, so a refresh only reads the files that are new or changed
    combined.with_row_index(RID).sink_parquet(out, row_group_size=ROW_GROUP)
    doc = DiskDocument(out, path=None, title=os.path.basename(os.path.dirname(files[0])) if files else "folder")
    doc.owned.add(out)
    return doc


class _Tables(HTMLParser):
    """Collects the <table> elements of a web page as lists of rows."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack, self._cell, self._row = [], [], None, None
        self.captions = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append({"rows": [], "caption": ""})
        elif not self._stack:
            return
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
            self._span = int(dict(attrs).get("colspan", "1") or 1) if str(dict(attrs).get("colspan", "1")).isdigit() else 1
        elif tag == "caption":
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        if not self._stack:
            return
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            text = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._row.extend([text] + [""] * (getattr(self, "_span", 1) - 1))
            self._cell = None
        elif tag == "caption" and self._cell is not None:
            self._stack[-1]["caption"] = re.sub(r"\s+", " ", "".join(self._cell)).strip()
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(self._row):
                self._stack[-1]["rows"].append(self._row)
            self._row = None
        elif tag == "table":
            t = self._stack.pop()
            if len(t["rows"]) >= 2:
                self.tables.append(t)


def _rows_to_frame(rows) -> pl.DataFrame:
    width = max(len(r) for r in rows)
    header, seen = [], {}
    for i, h in enumerate(rows[0] + [""] * (width - len(rows[0]))):
        h = h or f"Column{i + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h}_{seen[h]}"
        else:
            seen[h] = 0
        header.append(h)
    buf = io.StringIO()
    import csv
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows[1:]:
        w.writerow(r + [""] * (width - len(r)))
    return pl.read_csv(io.BytesIO(buf.getvalue().encode()), infer_schema_length=10000, try_parse_dates=True,
                       truncate_ragged_lines=True)


def html_tables(html: str) -> list[tuple[str, pl.DataFrame]]:
    p = _Tables()
    p.feed(html)
    out = []
    for i, t in enumerate(p.tables, 1):
        try:
            df = _rows_to_frame(t["rows"])
        except Exception:  # noqa: BLE001
            continue
        name = t["caption"] or f"Table {i}"
        out.append((f"{name}  ({df.height:,} × {df.width})", df))
    return out


def fetch_url(url: str) -> tuple[str, str]:
    """Download url to a temporary file. Returns (path, kind) with kind csv/excel/parquet/json/html."""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Gigarow data import)"})
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - the user typed this address
        ctype = (r.headers.get("Content-Type") or "").lower()
        name = os.path.basename(urllib.parse.urlparse(r.geturl()).path) or "download"
        ext = os.path.splitext(name)[1].lower()
        kind = ("excel" if ext in EXCEL_EXT or "spreadsheet" in ctype or "excel" in ctype else
                "parquet" if ext in PARQUET_EXT or "parquet" in ctype else
                "json" if ext in JSON_EXT or "json" in ctype else
                "csv" if ext in TEXT_EXT or "csv" in ctype or "text/plain" in ctype or "tab-separated" in ctype else
                "html")
        suffix = {"excel": ext if ext in EXCEL_EXT else ".xlsx", "parquet": ".parquet", "json": ".json",
                  "csv": ext if ext in TEXT_EXT else ".csv", "html": ".html"}[kind]
        fd, path = tempfile.mkstemp(prefix="gigarow-web-", suffix=suffix)
        with os.fdopen(fd, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
    return path, kind


def read_html_file(path: str):
    raw = open(path, "rb").read()
    m = re.search(rb'charset=["\']?([\w-]+)', raw[:4000])
    return html_tables(raw.decode(m.group(1).decode() if m else "utf-8", errors="replace"))


def parse_clipboard(text: str) -> pl.DataFrame:
    text = text.replace("\r\n", "\n").strip("\n")
    if not text:
        raise ValueError(tr("The clipboard is empty."))
    sep = "\t" if "\t" in text.split("\n", 1)[0] else ("," if "," in text.split("\n", 1)[0] else "\t")
    return pl.read_csv(io.BytesIO(text.encode()), separator=sep, infer_schema_length=10000, try_parse_dates=True,
                       truncate_ragged_lines=True)


# ---- databases
def sqlite_tables(path: str) -> list[str]:
    import sqlite3
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                           "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        return [r[0] for r in rows]
    finally:
        con.close()


def quote_ident(name: str, dialect="sqlite") -> str:
    if dialect == "mssql":
        return ".".join("[" + p.replace("]", "]]") + "]" for p in name.split("."))
    if dialect == "mysql":
        return ".".join("`" + p.replace("`", "``") + "`" for p in name.split("."))
    return ".".join('"' + p.replace('"', '""') + '"' for p in name.split("."))


def read_sqlite(path: str, query: str, n_rows: int | None = None) -> pl.DataFrame:
    import sqlite3
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        cur = con.execute(query)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(n_rows) if n_rows else cur.fetchall()
        return _frame(cols, rows)
    finally:
        con.close()


def _frame(cols, rows) -> pl.DataFrame:
    cols = [c or f"Column{i + 1}" for i, c in enumerate(cols)]
    if not rows:
        return pl.DataFrame({c: [] for c in cols})
    data = list(zip(*[tuple(r) for r in rows]))
    series = []
    for c, vals in zip(cols, data):
        vals = [float(v) if v.__class__.__name__ == "Decimal" else v for v in vals]
        try:
            s = pl.Series(c, vals, strict=False)
        except Exception:  # noqa: BLE001
            s = pl.Series(c, [None if v is None else str(v) for v in vals], dtype=pl.String)
        if s.dtype == pl.Object:
            s = pl.Series(c, [None if v is None else str(v) for v in vals], dtype=pl.String)
        series.append(s)
    return pl.DataFrame(series)


def odbc_drivers() -> list[str]:
    try:
        import pyodbc
    except ImportError:
        return []
    return list(pyodbc.drivers())


def odbc_dialect(conn_str: str) -> str:
    s = conn_str.lower()
    return "mssql" if "sql server" in s else "mysql" if "mysql" in s or "mariadb" in s else "ansi"


def odbc_tables(conn_str: str) -> list[str]:
    import pyodbc
    con = pyodbc.connect(conn_str, timeout=15, autocommit=True)
    try:
        out = []
        for t in con.cursor().tables():
            if (t.table_type or "").upper() in ("TABLE", "VIEW") and (t.table_schem or "").lower() not in (
                    "sys", "information_schema", "pg_catalog", "mysql", "performance_schema"):
                out.append(f"{t.table_schem}.{t.table_name}" if t.table_schem else t.table_name)
        return out
    finally:
        con.close()


def read_odbc(conn_str: str, query: str, n_rows: int | None = None) -> pl.DataFrame:
    import pyodbc
    con = pyodbc.connect(conn_str, timeout=15, autocommit=True)
    try:
        cur = con.cursor()
        cur.execute(query)
        cols = [d[0] for d in cur.description]
        if n_rows:
            return _frame(cols, cur.fetchmany(n_rows))
        parts = []
        while True:
            rows = cur.fetchmany(200_000)
            if not rows:
                break
            parts.append(_frame(cols, rows))
        return pl.concat(parts, how="diagonal_relaxed") if parts else _frame(cols, [])
    finally:
        con.close()


def table_query(table: str, dialect: str) -> str:
    return f"SELECT * FROM {quote_ident(table, 'mssql' if dialect == 'mssql' else 'mysql' if dialect == 'mysql' else 'sqlite')}"


def load(spec: dict, password: str | None = None):
    """Re-run a saved source (Data ▸ Refresh). Returns a list of (title, DataFrame)."""
    k = spec["kind"]
    if k == "csv":
        return [(os.path.basename(spec["path"]), read_table(spec["path"], LoadOptions(**spec.get("opts", {})))[0])]
    if k == "excel":
        return [(f"{os.path.basename(spec['path'])} – {s}", read_excel_sheet(spec["path"], s)) for s in spec["sheets"]]
    if k == "json":
        return [(os.path.basename(spec["path"]), flatten(read_json(spec["path"])))]
    if k == "folder":
        files = folder_files(spec["folder"], spec.get("ftype", "csv"), spec.get("recursive", False))
        return [(os.path.basename(spec["folder"].rstrip("\\/")) + " (folder)",
                 combine_folder(files, spec.get("ftype", "csv"), LoadOptions(**spec.get("opts", {})),
                                spec.get("add_name", True), by_position=spec.get("by_position", False)))]
    if k == "sqlite":
        return [(spec["title"], read_sqlite(spec["path"], spec["query"]))]
    if k == "odbc":
        cs = spec["conn"] + (f";PWD={password}" if password else "")
        return [(spec["title"], read_odbc(cs, spec["query"]))]
    if k == "db":
        import dbsource
        return [(spec["title"], dbsource.read(spec, password, spec["query"]))]
    if k == "web":
        path, kind = fetch_url(spec["url"])
        try:
            if kind == "html":
                tables = dict(read_html_file(path))
                return [(spec["title"], tables[spec["table"]] if spec.get("table") in tables
                         else next(iter(tables.values())))]
            if kind == "excel":
                return [(spec["title"], read_excel_sheet(path, excel_sheets(path)[0]))]
            if kind == "json":
                return [(spec["title"], flatten(read_json(path)))]
            if kind == "parquet":
                return [(spec["title"], pl.read_parquet(path))]
            return [(spec["title"], read_table(path)[0])]
        finally:
            _rm(path)
    raise ValueError(f"Unknown source {k}")


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def describe(spec: dict) -> str:
    k = spec["kind"]
    if k in ("csv", "json", "sqlite"):
        return spec.get("path", "")
    if k == "excel":
        return f"{spec['path']} ({', '.join(spec['sheets'])})"
    if k == "folder":
        return spec["folder"]
    if k == "web":
        return spec["url"]
    if k == "odbc":
        return re.sub(r"(?i)(pwd|password)=[^;]*", r"\1=***", spec["conn"])
    if k == "db":
        import dbsource
        return dbsource.describe(spec)
    if k == "cloud":
        return spec["url"]
    return k


# ================================================================== dialogs
def fill_preview(table: QTableWidget, df: pl.DataFrame | None, max_rows=PREVIEW_ROWS):
    table.clear()
    if df is None:
        table.setRowCount(0)
        table.setColumnCount(0)
        return
    df = df.head(max_rows)
    table.setColumnCount(df.width)
    table.setRowCount(df.height)
    table.setHorizontalHeaderLabels([f"{c}\n{_short_type(t)}" for c, t in zip(df.columns, df.dtypes)])
    for r, row in enumerate(df.iter_rows()):
        for c, v in enumerate(row):
            it = QTableWidgetItem(fmt_value(v))
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            table.setItem(r, c, it)
    table.resizeColumnsToContents()
    for c in range(df.width):
        table.setColumnWidth(c, min(table.columnWidth(c), 260))


def _short_type(t) -> str:
    s = str(t)
    return "123" if s.startswith(("Int", "UInt")) else "1.2" if s.startswith(("Float", "Decimal")) else \
        "date" if s.startswith("Date") else "T/F" if s.startswith("Bool") else "abc"


def _preview_table():
    t = QTableWidget()
    t.setObjectName("PreviewTable")
    t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.verticalHeader().setDefaultSectionSize(22)
    t.horizontalHeader().setMinimumHeight(38)
    t.setAlternatingRowColors(True)
    return t


class _Bridge(QObject):
    done = Signal(int, object, object)


class _Base(QDialog):
    """Dialog with a preview that is read in a background thread, so the window never freezes."""

    def __init__(self, parent, title, ok_text="Load"):
        super().__init__(parent)
        self._gen = 0
        self._pending = {}
        self._bridge = _Bridge(self)
        self._bridge.done.connect(self._preview_done)
        self.setWindowTitle(tr(title))
        self.resize(980, 640)
        self.v = QVBoxLayout(self)
        self.bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.bb.button(QDialogButtonBox.Ok).setText(tr(ok_text))
        self.bb.button(QDialogButtonBox.Cancel).setText(tr("Cancel"))
        self.bb.accepted.connect(self.accept)
        self.bb.rejected.connect(self.reject)
        self.status = QLabel()
        self.status.setObjectName("FilterInfo")
        self.status.setWordWrap(True)

    def finish(self):
        h = QHBoxLayout()
        h.addWidget(self.status, 1)
        h.addWidget(self.bb)
        self.v.addLayout(h)

    def fail(self, e):
        self.status.setText(tr("Could not read the data: ") + str(e).split("\n\nThis error occurred")[0][:300])

    def run_preview(self, fn, on_ok, on_err=None):
        """Run fn() in a thread; on_ok(result) runs back in the window. Only the latest request counts."""
        self._gen += 1
        gen = self._gen
        self._pending = {gen: (on_ok, on_err)}
        self.status.setText(tr("Loading preview…"))
        bridge = self._bridge

        def work():
            try:
                res, err = fn(), None
            except Exception as e:  # noqa: BLE001
                res, err = None, e
            try:
                bridge.done.emit(gen, res, err)
            except RuntimeError:          # the dialog was closed meanwhile
                pass
        threading.Thread(target=work, daemon=True, name="gigarow-preview").start()

    def _preview_done(self, gen, res, err):
        cbs = self._pending.pop(gen, None)
        if cbs is None or gen != self._gen:
            return
        on_ok, on_err = cbs
        if err is not None:
            if on_err:
                on_err(err)
            else:
                fill_preview(self.table, None)
                self.fail(err)
            return
        on_ok(res)

    def preview_busy(self) -> bool:
        return bool(self._pending)


class CsvImportDialog(_Base):
    """From Text/CSV: preview with File origin, Delimiter and Data type detection, like Excel."""
    ENCODINGS = [("Automatic", None), ("UTF-8", "utf8-lossy"), ("Western European (Windows-1252)", "windows-1252"),
                 ("ISO-8859-1 (Latin-1)", "iso-8859-1"), ("UTF-16", "utf-16")]
    SEPS = [("Automatic", None), ("Comma  ,", ","), ("Semicolon  ;", ";"), ("Tab", "\t"), ("Pipe  |", "|"),
            ("Space", " "), ("Custom…", "custom")]

    def __init__(self, parent, path, opts: LoadOptions | None = None):
        super().__init__(parent, "Import text / CSV file")
        self.path = path
        opts = opts or LoadOptions()
        size = os.path.getsize(path)
        human = f"{size / 1e9:,.2f} GB" if size >= 1e9 else f"{size / 1e6:,.1f} MB" if size >= 1e5 else f"{size / 1e3:,.0f} KB"
        self.v.addWidget(QLabel(f"<b>{os.path.basename(path)}</b>  ·  {human}"))
        row = QHBoxLayout()
        self.enc = QComboBox()
        for name, _ in self.ENCODINGS:
            self.enc.addItem(tr(name))
        self.sep = QComboBox()
        for name, _ in self.SEPS:
            self.sep.addItem(tr(name))
        self.custom = QLineEdit()
        self.custom.setMaxLength(1)
        self.custom.setFixedWidth(40)
        self.custom.hide()
        self.types = QComboBox()
        self.types.addItems([tr("Based on the data"), tr("Do not detect data types (all text)")])
        self.header = QCheckBox(tr("First row has headers"))
        self.header.setChecked(opts.has_header)
        self.dec = QCheckBox(tr("Decimal comma (1.234,56)"))
        self.dec.setChecked(opts.decimal_comma)
        for lab, w in (("File origin:", self.enc), ("Delimiter:", self.sep)):
            row.addWidget(QLabel(tr(lab)))
            row.addWidget(w)
        row.addWidget(self.custom)
        row.addWidget(QLabel(tr("Data type detection:")))
        row.addWidget(self.types)
        row.addStretch(1)
        self.v.addLayout(row)
        r2 = QHBoxLayout()
        r2.addWidget(self.header)
        r2.addWidget(self.dec)
        r2.addStretch(1)
        self.v.addLayout(r2)
        self.table = _preview_table()
        self.v.addWidget(self.table, 1)
        self.finish()
        for i, (_, e) in enumerate(self.ENCODINGS):
            if e == opts.encoding:
                self.enc.setCurrentIndex(i)
        for i, (_, s) in enumerate(self.SEPS):
            if s == opts.separator:
                self.sep.setCurrentIndex(i)
        self.types.setCurrentIndex(1 if opts.all_text else 0)
        for w in (self.enc, self.sep, self.types):
            w.currentIndexChanged.connect(self.refresh)
        for w in (self.header, self.dec):
            w.toggled.connect(self.refresh)
        self.custom.textChanged.connect(self.refresh)
        self.refresh()

    def options(self) -> LoadOptions:
        sep = self.SEPS[self.sep.currentIndex()][1]
        if sep == "custom":
            sep = self.custom.text() or None
        return LoadOptions(separator=sep, has_header=self.header.isChecked(), all_text=self.types.currentIndex() == 1,
                           encoding=self.ENCODINGS[self.enc.currentIndex()][1], decimal_comma=self.dec.isChecked())

    def refresh(self, *_):
        self.custom.setVisible(self.SEPS[self.sep.currentIndex()][1] == "custom")
        path, opts = self.path, self.options()

        def shown(res):
            df, info = res
            fill_preview(self.table, df)
            sep = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe", " ": "space"}.get(info["separator"],
                                                                                             info["separator"])
            self.status.setText(tr(f"Preview of the first {df.height:,} rows · {df.width} columns · delimiter: {sep}"))
        self.run_preview(lambda: read_table(path, opts, n_rows=PREVIEW_ROWS), shown)


class NavigatorDialog(_Base):
    """Excel's Navigator: pick one or more tables / sheets on the left, see a preview on the right."""

    def __init__(self, parent, title, names, preview_fn, multi=True, sql_fn=None):
        super().__init__(parent, title)
        self.preview_fn, self.sql_fn = preview_fn, sql_fn
        split = QSplitter()
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Search"))
        self.search.setClearButtonEnabled(True)
        lv.addWidget(self.search)
        self.list = QListWidget()
        for n in names:
            it = QListWidgetItem(n)
            if multi:
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(Qt.Unchecked)
            self.list.addItem(it)
        lv.addWidget(self.list, 1)
        self.multi = multi
        split.addWidget(left)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.caption = QLabel()
        rv.addWidget(self.caption)
        self.table = _preview_table()
        rv.addWidget(self.table, 1)
        self.sql = None
        if sql_fn:
            rv.addWidget(QLabel(tr("Or write an SQL query (optional):")))
            self.sql = QPlainTextEdit()
            self.sql.setPlaceholderText("SELECT * FROM … WHERE …")
            self.sql.setMaximumHeight(90)
            rv.addWidget(self.sql)
            b = QPushButton(tr("Preview query"))
            b.clicked.connect(self._preview_sql)
            rv.addWidget(b, 0, Qt.AlignRight)
        split.addWidget(right)
        split.setSizes([280, 700])
        self.v.addWidget(split, 1)
        self.finish()
        self.list.currentItemChanged.connect(self._show)
        self.search.textChanged.connect(self._filter)
        if self.list.count():
            self.list.setCurrentRow(0)
            if multi:
                self.list.item(0).setCheckState(Qt.Checked)

    def _filter(self, t):
        for i in range(self.list.count()):
            self.list.item(i).setHidden(t.lower() not in self.list.item(i).text().lower())

    def _show(self, it, *_):
        if not it:
            return
        name = it.text()
        self.caption.setText(f"<b>{name}</b>")
        fn = self.preview_fn

        def shown(df):
            fill_preview(self.table, df)
            self.status.setText(tr(f"Preview of the first {min(df.height, PREVIEW_ROWS):,} rows · {df.width} columns"))
        self.run_preview(lambda: fn(name), shown)

    def _preview_sql(self):
        q_ = self.sql.toPlainText().strip()
        if not q_:
            return
        self.caption.setText(f"<b>{tr('Query')}</b>")
        fn = self.sql_fn

        def shown(df):
            fill_preview(self.table, df)
            self.status.setText(tr(f"Preview of the first {min(df.height, PREVIEW_ROWS):,} rows · {df.width} columns"))
        self.run_preview(lambda: fn(q_), shown)

    def query_text(self) -> str:
        return self.sql.toPlainText().strip() if self.sql is not None else ""

    def chosen(self) -> list[str]:
        if self.multi:
            out = [self.list.item(i).text() for i in range(self.list.count())
                   if self.list.item(i).checkState() == Qt.Checked]
            if out:
                return out
        it = self.list.currentItem()
        return [it.text()] if it else []


class FolderDialog(_Base):
    """From Folder: combine every file of a folder into one table (same columns stacked)."""

    def __init__(self, parent, folder):
        super().__init__(parent, "Combine files from a folder", "Combine && load")
        self.folder = folder
        self._files = None
        self._files_key = None
        self.v.addWidget(QLabel(f"<b>{folder}</b>"))
        row = QHBoxLayout()
        self.kind = QComboBox()
        self.kind.addItems([tr("Text / CSV files"), tr("Parquet files"), tr("Excel files (first sheet)"),
                            tr("JSON files")])
        self.rec = QCheckBox(tr("Include subfolders"))
        self.add_name = QCheckBox(tr("Add a column with the file name"))
        self.add_name.setChecked(True)
        self.match = QComboBox()
        self.match.addItems([tr("Match columns by name"), tr("Match columns by position")])
        row.addWidget(QLabel(tr("Files:")))
        row.addWidget(self.kind)
        row.addWidget(self.rec)
        row.addWidget(self.add_name)
        row.addWidget(self.match)
        row.addStretch(1)
        self.v.addLayout(row)
        r2 = QHBoxLayout()
        self.enc = QComboBox()
        for name, _ in CsvImportDialog.ENCODINGS:
            self.enc.addItem(tr(name))
        self.sep = QComboBox()
        for name, _ in CsvImportDialog.SEPS:
            self.sep.addItem(tr(name))
        self.custom = QLineEdit()
        self.custom.setMaxLength(1)
        self.custom.setFixedWidth(40)
        self.custom.hide()
        self.header = QCheckBox(tr("First row has headers"))
        self.header.setChecked(True)
        self.dec = QCheckBox(tr("Decimal comma (1.234,56)"))
        self.types = QComboBox()
        self.types.addItems([tr("Based on the data"), tr("Do not detect data types (all text)")])
        for lab, w in (("File origin:", self.enc), ("Delimiter:", self.sep)):
            r2.addWidget(QLabel(tr(lab)))
            r2.addWidget(w)
        r2.addWidget(self.custom)
        r2.addWidget(QLabel(tr("Data type detection:")))
        r2.addWidget(self.types)
        r2.addWidget(self.header)
        r2.addWidget(self.dec)
        r2.addStretch(1)
        self.v.addLayout(r2)
        self.csv_widgets = [self.enc, self.sep, self.custom, self.header, self.dec, self.types]
        split = QSplitter(Qt.Vertical)
        self.files = QListWidget()
        split.addWidget(self.files)
        self.table = _preview_table()
        split.addWidget(self.table)
        split.setSizes([150, 420])
        self.v.addWidget(split, 1)
        self.finish()
        for w in (self.kind.currentIndexChanged, self.rec.toggled, self.add_name.toggled, self.enc.currentIndexChanged,
                  self.sep.currentIndexChanged, self.types.currentIndexChanged, self.header.toggled, self.dec.toggled,
                  self.custom.textChanged, self.match.currentIndexChanged):
            w.connect(self.refresh)
        self.refresh()

    def options(self) -> LoadOptions:
        sep = CsvImportDialog.SEPS[self.sep.currentIndex()][1]
        if sep == "custom":
            sep = self.custom.text() or None
        return LoadOptions(separator=sep, has_header=self.header.isChecked(), all_text=self.types.currentIndex() == 1,
                           encoding=CsvImportDialog.ENCODINGS[self.enc.currentIndex()][1],
                           decimal_comma=self.dec.isChecked())

    def ftype(self):
        return ["csv", "parquet", "excel", "json"][self.kind.currentIndex()]

    def file_list(self):
        if self._files is not None and self._files_key == (self.ftype(), self.rec.isChecked()):
            return self._files
        return folder_files(self.folder, self.ftype(), self.rec.isChecked())

    def refresh(self, *_):
        folder, kind, rec, add = self.folder, self.ftype(), self.rec.isChecked(), self.add_name.isChecked()
        self.custom.setVisible(CsvImportDialog.SEPS[self.sep.currentIndex()][1] == "custom")
        for w in self.csv_widgets:
            if w is not self.custom:
                w.setEnabled(kind == "csv")
        opts = self.options()
        bypos = self.match.currentIndex() == 1
        self.match.setEnabled(kind == "csv")
        self._files = None
        self.files.clear()
        fill_preview(self.table, None)
        self.bb.button(QDialogButtonBox.Ok).setEnabled(False)

        def work():
            files = folder_files(folder, kind, rec)
            sizes = [os.path.getsize(f) for f in files]
            ropts = resolve_folder_opts(files, opts) if kind == "csv" else opts
            if not files:
                return files, sizes, None, ropts, {}
            lay = scan_layouts(files, kind, ropts) if kind in ("csv", "parquet") else {}
            # preview: the first files plus one file of every different column layout
            rep = list(files[:3])
            for fl in list(lay.values())[:20]:
                if fl[0] not in rep:
                    rep.append(fl[0])
            rep.sort(key=files.index)
            df = combine_folder(rep, kind, ropts, add, by_position=bypos, rows_per_file=30)
            return files, sizes, df.head(PREVIEW_ROWS * 3), ropts, lay

        def shown(res):
            files, sizes, df, ropts, lay = res
            self._ropts = ropts
            self._lay = lay
            self._files, self._files_key = files, (kind, rec)
            for f, sz in zip(files, sizes):
                self.files.addItem(f"{os.path.relpath(f, folder)}    ({sz / 1e6:,.1f} MB)")
            self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(files))
            if not files:
                self.status.setText(tr("No files of this type in the folder."))
                return
            fill_preview(self.table, df)
            sp = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe", " ": "space"}.get(ropts.separator,
                                                                                            ropts.separator)
            msg = (f"{len(files):,} files · {sum(sizes) / 1e6:,.1f} MB in total. {df.width} columns. "
                   f"Preview of the first rows." + (f" Delimiter: {sp}." if kind == "csv" and sp else ""))
            if len(lay) > 1:
                big = max(lay.values(), key=len)
                msg += (f"  ⚠ The files have {len(lay)} different column layouts ({len(files) - len(big):,} files differ"
                        f" from the most common one). By name, columns that are not in every file are added and left "
                        f"empty; use \u201cMatch columns by position\u201d if only the header names differ.")
            self.status.setText(tr(msg))

        def failed(e):
            # the files are still listed so the user can load them even if the preview fails
            try:
                files = folder_files(folder, kind, rec)
            except Exception:  # noqa: BLE001
                files = []
            self._files, self._files_key = files, (kind, rec)
            for f in files:
                self.files.addItem(os.path.relpath(f, folder))
            self.bb.button(QDialogButtonBox.Ok).setEnabled(bool(files))
            self.fail(e)
        self.run_preview(work, shown, failed)

    def spec(self):
        o = getattr(self, "_ropts", None) or self.options()
        return {"kind": "folder", "folder": self.folder, "ftype": self.ftype(), "recursive": self.rec.isChecked(),
                "add_name": self.add_name.isChecked(), "by_position": self.match.currentIndex() == 1,
                "opts": {k: getattr(o, k) for k in vars(LoadOptions())}}


class OdbcDialog(QDialog):
    """From Database (ODBC): SQL Server, MySQL, PostgreSQL, Oracle, Access… through Windows' ODBC drivers."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("From database (ODBC)"))
        self.resize(560, 360)
        f = QFormLayout(self)
        self.driver = QComboBox()
        drivers = odbc_drivers()
        self.driver.addItems(drivers or [tr("(no ODBC drivers found)")])
        for i, d in enumerate(drivers):
            if "sql server" in d.lower() and "odbc driver" in d.lower():
                self.driver.setCurrentIndex(i)
        self.server = QLineEdit()
        self.server.setPlaceholderText(tr("server name or address, e.g. localhost\\SQLEXPRESS or 10.0.0.5,1433"))
        self.database = QLineEdit()
        self.auth = QComboBox()
        self.auth.addItems([tr("Windows (current user)"), tr("User name and password")])
        self.user = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("Port=5432;TrustServerCertificate=yes")
        self.conn = QLineEdit()
        self.conn.setPlaceholderText(tr("…or a complete connection string / DSN=MyDataSource"))
        f.addRow(tr("Driver:"), self.driver)
        f.addRow(tr("Server:"), self.server)
        f.addRow(tr("Database:"), self.database)
        f.addRow(tr("Sign in with:"), self.auth)
        f.addRow(tr("User name:"), self.user)
        f.addRow(tr("Password:"), self.password)
        f.addRow(tr("More options:"), self.extra)
        f.addRow(tr("Connection string:"), self.conn)
        note = QLabel(tr("The password is used for this connection only and is never saved."))
        note.setObjectName("FilterInfo")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Connect"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.auth.currentIndexChanged.connect(self._auth)
        self._auth()
        if not drivers:
            f.insertRow(0, QLabel(tr("Install the ODBC driver of your database (for example “ODBC Driver 18 for SQL "
                                     "Server”, “MySQL ODBC” or “psqlODBC”) and try again.")))

    def _auth(self, *_):
        sql = self.auth.currentIndex() == 1
        self.user.setEnabled(sql)
        self.password.setEnabled(sql)

    def conn_parts(self):
        """(connection string without the password, password or None)."""
        if self.conn.text().strip():
            cs = self.conn.text().strip()
            m = re.search(r"(?i);?\s*(pwd|password)=([^;]*)", cs)
            pwd = m.group(2) if m else None
            return (cs[:m.start()] + cs[m.end():] if m else cs), pwd
        d = self.driver.currentText()
        parts = [f"DRIVER={{{d}}}", f"SERVER={self.server.text().strip()}"]
        if self.database.text().strip():
            parts.append(f"DATABASE={self.database.text().strip()}")
        pwd = None
        if self.auth.currentIndex() == 0:
            parts.append("Trusted_Connection=yes")
        else:
            parts.append(f"UID={self.user.text().strip()}")
            pwd = self.password.text()
        if self.extra.text().strip():
            parts.append(self.extra.text().strip().strip(";"))
        return ";".join(parts), pwd


class DbDialog(QDialog):
    """From database (built in): PostgreSQL, MySQL / MariaDB, SQL Server – no driver to install."""

    def __init__(self, parent, last=None):
        import dbsource
        super().__init__(parent)
        self.setWindowTitle(tr("From database"))
        self.resize(520, 330)
        f = QFormLayout(self)
        self.engine = QComboBox()
        self.engine.addItems(list(dbsource.ENGINES))
        self.host = QLineEdit()
        self.host.setPlaceholderText("localhost  or  db.example.com")
        self.port = QLineEdit()
        self.database = QLineEdit()
        self.user = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.ssl = QCheckBox(tr("Encrypted connection (SSL)"))
        f.addRow(tr("Database type:"), self.engine)
        f.addRow(tr("Server:"), self.host)
        f.addRow(tr("Port:"), self.port)
        f.addRow(tr("Database:"), self.database)
        f.addRow(tr("User name:"), self.user)
        f.addRow(tr("Password:"), self.password)
        f.addRow(self.ssl)
        note = QLabel(tr("No driver needed. Big results are read in batches straight to disk and open in large-file "
                         "mode. The password is used for this connection only and is never saved."))
        note.setWordWrap(True)
        note.setObjectName("FilterInfo")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("Connect"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.engine.currentIndexChanged.connect(self._port)
        if last:
            name = next((k for k, v in dbsource.ENGINES.items() if v[0] == last.get("engine")), None)
            if name:
                self.engine.setCurrentText(name)
            self.host.setText(last.get("host", ""))
            self.database.setText(last.get("database", ""))
            self.user.setText(last.get("user", ""))
            self.ssl.setChecked(bool(last.get("ssl")))
            self.port.setText(str(last.get("port", "")))
        else:
            self._port()

    def _port(self, *_):
        import dbsource
        self.port.setText(str(dbsource.ENGINES[self.engine.currentText()][1]))

    def params(self):
        import dbsource
        port = self.port.text().strip()
        return {"kind": "db", "engine": dbsource.ENGINES[self.engine.currentText()][0],
                "host": self.host.text().strip() or "localhost", "port": int(port) if port.isdigit() else 0,
                "database": self.database.text().strip(), "user": self.user.text().strip(),
                "ssl": self.ssl.isChecked()}


class WebDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr("From Web"))
        self.resize(620, 150)
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Address of a CSV, Excel, JSON or Parquet file, or of a web page with tables.\n"
                              "Google Drive, Dropbox and OneDrive share links work too, and cloud storage "
                              "(s3://…, gs://…, az://…) for CSV and Parquet files:")))
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://example.com/data.csv")
        v.addWidget(self.url)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)


# ================================================================== the Get Data flow (called by the main window)
class GetData:
    """Runs the dialogs and loads the result in the background through main.run_task."""

    def __init__(self, main):
        self.main = main

    # ---- helpers
    def _add_frames(self, frames, spec, path=None):
        m = self.main
        for title, df in frames:
            doc = Document(df, title=title)
            doc.path = path
            doc.query = spec
            doc.query_title = title          # which table of the source this sheet is (for Refresh)
            m.add_doc(doc)
        self._remember(spec)

    def _remember(self, spec):
        st = self.main.settings
        import json
        try:
            items = json.loads(st.value("recent_sources", "[]") or "[]")
        except ValueError:
            items = []
        items = [s for s in items if s != spec][:9]
        st.setValue("recent_sources", json.dumps([spec] + items))

    def recent(self) -> list[dict]:
        import json
        try:
            return json.loads(self.main.settings.value("recent_sources", "[]") or "[]")
        except ValueError:
            return []

    # ---- sources
    def text_csv(self, path=None):
        m = self.main
        if not path:
            path, _ = QFileDialog.getOpenFileName(m, tr("Import text / CSV file"), "",
                                                  tr("Text files (*.csv *.tsv *.txt *.tab *.dat);;All files (*)"))
        if not path:
            return
        d = CsvImportDialog(m, path)
        if d.exec():
            opts = d.options()
            spec = {"kind": "csv", "path": path, "opts": {k: getattr(opts, k) for k in vars(LoadOptions())}}
            self._remember(spec)

            def tag():
                s = m.sheet()
                if s:
                    s.doc.query = spec
            m.open_file(path, opts, then=tag)

    def workbook(self, path=None):
        m = self.main
        if not path:
            path, _ = QFileDialog.getOpenFileName(m, tr("Import Excel workbook"), "",
                                                  tr("Excel files (*.xlsx *.xlsm *.xls *.xlsb *.ods)"))
        if not path:
            return

        def listed(names):
            d = NavigatorDialog(m, "Navigator", names, lambda s: read_excel_sheet(path, s, PREVIEW_ROWS))
            ok = d.exec() and d.chosen()
            if not ok:
                forget_excel()
                return
            spec = {"kind": "excel", "path": path, "sheets": d.chosen()}

            def loaded(fr):
                forget_excel()
                self._add_frames(fr, spec)
            m.run_task(f"Reading {os.path.basename(path)}…", lambda: load(spec), loaded)
        m.run_task(f"Opening {os.path.basename(path)}…", lambda: excel_sheets(path), listed)

    def parquet(self):
        m = self.main
        path, _ = QFileDialog.getOpenFileName(m, tr("Import Parquet file"), "", tr("Parquet files (*.parquet *.pq)"))
        if path:
            m.open_file(path)

    def json_file(self, path=None):
        m = self.main
        if not path:
            path, _ = QFileDialog.getOpenFileName(m, tr("Import JSON file"), "",
                                                  tr("JSON files (*.json *.jsonl *.ndjson)"))
        if path:
            spec = {"kind": "json", "path": path}
            m.run_task(f"Reading {os.path.basename(path)}…", lambda: load(spec), lambda fr: self._add_frames(fr, spec))

    def folder(self):
        m = self.main
        folder = QFileDialog.getExistingDirectory(m, tr("Folder with the files to combine"))
        if not folder:
            return
        d = FolderDialog(m, folder)
        if d.exec():
            spec = d.spec()
            files = d.file_list()
            total = sum(os.path.getsize(f) for f in files) / 1e9
            try:
                import psutil
                free = psutil.virtual_memory().available / 1e9
            except Exception:  # noqa: BLE001
                free = 8.0
            if total * 2.5 > free * 0.6 and spec["ftype"] in ("csv", "parquet"):
                def opened(doc):
                    doc.title = os.path.basename(folder.rstrip("\\/")) + " (folder)"
                    doc.query = spec
                    m.add_doc(doc)
                    self._remember(spec)
                m.run_task(f"Combining {len(files):,} files (large-file mode)…",
                           lambda: combine_folder_large(files, spec["ftype"], spec["add_name"],
                                                LoadOptions(**spec.get("opts", {})), spec.get("by_position", False)), opened)
                return
            m.run_task(f"Combining {len(files):,} files…", lambda: load(spec),
                       lambda fr: self._add_frames(fr, spec))

    def web(self):
        m = self.main
        d = WebDialog(m)
        if not d.exec() or not d.url.text().strip():
            return
        import dbsource
        url = dbsource.direct_link(d.url.text().strip())
        if dbsource.is_cloud(url):
            spec = {"kind": "cloud", "url": url, "title": url.rstrip("/").split("/")[-1] or url}

            def opened(doc):
                doc.query, doc.query_title = spec, spec["title"]
                m.add_doc(doc)
                self._remember(spec)
            return m.run_task(f"Copying {url}…", lambda: self.cloud_doc(spec), opened, cancellable=True)

        def got(res):
            path, kind = res
            title = os.path.basename(urllib.parse.urlparse(url).path) or urllib.parse.urlparse(url).netloc
            if kind == "html":
                try:
                    tables = read_html_file(path)
                finally:
                    _rm(path)
                if not tables:
                    return m.error("That web page has no tables.")
                frames = dict(tables)
                nav = NavigatorDialog(m, "Navigator", list(frames), lambda n: frames[n], multi=True)
                if nav.exec():
                    for n in nav.chosen():
                        spec = {"kind": "web", "url": url, "table": n, "title": f"{title} – {n.split('  (')[0]}"}
                        self._add_frames([(spec["title"], frames[n])], spec)
                return
            spec = {"kind": "web", "url": url, "title": title}
            if kind in ("csv", "parquet"):        # may be huge: use the normal opening (large-file mode, preview)
                def tag():
                    s = m.sheet()
                    if s:
                        s.doc.query = spec
                        s.doc.path = None
                        s.doc.title = title
                        m.update_tab_title(s)
                self._remember(spec)
                return m.open_file(path, then=tag)
            try:
                frames = [(title, read_excel_sheet(path, excel_sheets(path)[0]) if kind == "excel"
                           else flatten(read_json(path)))]
            except Exception as e:  # noqa: BLE001
                return m.error(f"Cannot read that file:\n{e}")
            finally:
                _rm(path)
            self._add_frames(frames, spec)
        m.run_task(f"Downloading {url}…", lambda: fetch_url(url), got)

    @staticmethod
    def cloud_doc(spec):
        import dbsource
        local = dbsource.fetch_cloud(spec["url"])
        n = pl.scan_parquet(local).select(pl.len()).collect().item()
        return dbsource.open_result(local, n, spec["title"])

    def sqlite(self):
        m = self.main
        path, _ = QFileDialog.getOpenFileName(m, tr("SQLite database"), "",
                                              tr("SQLite databases (*.db *.sqlite *.sqlite3 *.db3);;All files (*)"))
        if not path:
            return
        m.run_task(f"Opening {os.path.basename(path)}…", lambda: sqlite_tables(path),
                   lambda names: self._sqlite_nav(path, names))

    def _sqlite_nav(self, path, names):
        m = self.main
        d = NavigatorDialog(m, "Navigator", names,
                            lambda t: read_sqlite(path, table_query(t, "sqlite") + f" LIMIT {PREVIEW_ROWS}"),
                            multi=True, sql_fn=lambda q_: read_sqlite(path, q_, PREVIEW_ROWS))
        if not d.exec():
            return
        q_ = d.query_text()
        specs = [{"kind": "sqlite", "path": path, "query": q_, "title": f"{os.path.basename(path)} – {tr('Query')}"}] \
            if q_ else [{"kind": "sqlite", "path": path, "query": table_query(t, "sqlite"),
                         "title": f"{os.path.basename(path)} – {t}"} for t in d.chosen()]
        for spec in specs:
            m.run_task(f"Reading {spec['title']}…", lambda spec=spec: load(spec),
                       lambda fr, spec=spec: self._add_frames(fr, spec))

    def odbc(self):
        m = self.main
        try:
            import pyodbc  # noqa: F401
        except ImportError:
            return m.error("Database connections need the 'pyodbc' library. Rebuild Gigarow with the current "
                           "requirements (build_exe_windows.bat installs it).")
        d = OdbcDialog(m)
        if not d.exec():
            return
        conn, pwd = d.conn_parts()
        full = conn + (f";PWD={pwd}" if pwd else "")
        dialect = odbc_dialect(conn)

        def listed(names):
            limit = "TOP 200 " if dialect == "mssql" else ""
            tail = "" if dialect == "mssql" else f" LIMIT {PREVIEW_ROWS}"
            nav = NavigatorDialog(
                m, "Navigator", names,
                lambda t: read_odbc(full, table_query(t, dialect).replace("SELECT ", "SELECT " + limit, 1) + tail,
                                    PREVIEW_ROWS),
                multi=True, sql_fn=lambda q_: read_odbc(full, q_, PREVIEW_ROWS))
            if not nav.exec():
                return
            q_ = nav.query_text()
            dbname = d.database.text().strip() or "ODBC"
            specs = [{"kind": "odbc", "conn": conn, "query": q_, "title": f"{dbname} – {tr('Query')}"}] if q_ else \
                [{"kind": "odbc", "conn": conn, "query": table_query(t, dialect), "title": f"{dbname} – {t}"}
                 for t in nav.chosen()]
            self._load_db_specs(specs, pwd)
        m.run_task("Connecting…", lambda: odbc_tables(full), listed)

    def database(self):
        """From database (built in): pick tables or write a query, then the rows stream to disk."""
        import json

        import dbsource
        m = self.main
        try:
            last = json.loads(m.settings.value("last_db", "") or "{}")
        except ValueError:
            last = {}
        d = DbDialog(m, last)
        if not d.exec():
            return
        p, pwd = d.params(), d.password.text()
        m.settings.setValue("last_db", json.dumps(p))
        eng = p["engine"]

        def listed(names):
            nav = NavigatorDialog(
                m, "Navigator", names,
                lambda t: dbsource.read(p, pwd, dbsource.table_query(t, eng), PREVIEW_ROWS),
                multi=True, sql_fn=lambda q_: dbsource.read(p, pwd, q_, PREVIEW_ROWS))
            if not nav.exec():
                return
            q_ = nav.query_text()
            name = p["database"] or p["host"]
            specs = [dict(p, query=q_, title=f"{name} – {tr('Query')}", incremental="")] if q_ else \
                [dict(p, query=dbsource.table_query(t, eng), title=f"{name} – {t}", incremental="")
                 for t in nav.chosen()]
            self._load_db_specs(specs, pwd)
        m.run_task("Connecting…", lambda: dbsource.tables(p, pwd), listed, cancellable=True)

    def _load_db_specs(self, specs, pwd):
        """Read each query into its own sheet, one after the other (rows stream to disk while they arrive)."""
        import dbsource
        m = self.main
        if not specs:
            return
        spec, rest = specs[0], specs[1:]

        def done(doc):
            m.add_doc(doc)
            self._remember(spec)
            if rest:
                QTimer.singleShot(0, lambda: self._load_db_specs(rest, pwd))
        m.run_task(f"Reading {spec['title']}…", lambda: dbsource.load_doc(spec, pwd), done, cancellable=True)

    def clipboard(self):
        from PySide6.QtWidgets import QApplication
        m = self.main
        try:
            df = parse_clipboard(QApplication.clipboard().text())
        except Exception as e:  # noqa: BLE001
            return m.error(f"The clipboard does not hold a table:\n{e}")
        doc = Document(df, title=tr("Clipboard"))
        m.add_doc(doc)

    # ---- refresh
    def refresh(self, sheet=None, then=None, quiet=False):
        """Data ▸ Refresh: load the source again and replay the applied steps (Power Query's Refresh)."""
        m = self.main
        s = sheet or m.sheet()
        if not s:
            return
        if not query.spec_of(s.doc):
            return m.error("This sheet was not loaded from a data source that can be refreshed.")
        if getattr(s.doc, "untracked", False) and not quiet and QMessageBox.question(
                m, tr("Refresh"), tr("Refreshing loads the source again and replaces the cells you changed by hand "
                                     "in this sheet (the recorded steps are kept). Continue?")) != QMessageBox.Yes:
            return
        self.rebuild(s, [dict(st) for st in getattr(s.doc, "recipe", [])], then=then, quiet=quiet)

    def ask_password(self, spec, title="Refresh"):
        """(ok, password) – asked again on every refresh, never saved."""
        import dbsource
        if not dbsource.needs_password(spec):
            return True, None
        from PySide6.QtWidgets import QInputDialog
        pwd, ok = QInputDialog.getText(self.main, tr(title), tr("Password for the database:") + "\n" +
                                       query.describe_source(spec), QLineEdit.Password)
        return ok, pwd

    def rebuild(self, s, steps, spec=None, pwd=None, then=None, quiet=False):
        """Rebuild sheet s from its source with `steps` (Refresh, or after the applied steps were edited)."""
        m = self.main
        spec = spec or query.spec_of(s.doc)
        if pwd is None:
            ok, pwd = self.ask_password(spec)
            if not ok:
                return
        keep = self._layout_snapshot(s)
        old = s.doc

        def work():                                   # in the background: load, then the steps in one pass
            return query.rebuild(old, steps, keep["order"], pwd, spec)

        def done(res):
            doc, skipped, rep = res
            if getattr(old, "large", False):
                old.close()
            s.doc = doc
            s.grid._page = None
            self._restore_view(s, keep, doc)
            m.after_change(s)
            msg = tr(f"Refreshed: {doc.n_rows:,} rows") + (f" – {len(steps)} steps" if steps else "")
            if rep["rows_before"] is not None and rep["rows_after"] != rep["rows_before"]:
                d = rep["rows_after"] - rep["rows_before"]
                msg += f" ({'+' if d > 0 else ''}{d:,} rows)"
            if skipped:
                msg += f" ({len(skipped)} skipped)"
            m.statusBar().showMessage(msg, 10000)
            m.last_report = rep
            notable = skipped or rep["missing_columns"] or rep["errors"]
            if notable and not quiet:
                QMessageBox.information(m, tr("Refresh"), tr("Refreshed. What changed:") + "\n\n" +
                                        query.report_text(rep))
            if then:
                then(doc)
        m.run_task(f"Refreshing {s.doc.title}…", work, done, background=old)

    # ---- what a refresh keeps (like the applied steps of a Power Query)
    def _layout_snapshot(self, s):
        g = s.grid
        return {"steps": [dict(st) for st in getattr(s.doc, "recipe", [])],
                "order": list(s.doc.columns), "hidden": set(g.hidden), "colw": dict(g.colw),
                "frozen_cols": g.frozen_cols, "frozen_rows": g.frozen_rows}

    def _replay_layout(self, doc, keep):
        import recipes
        skipped = recipes.apply_tolerant(doc, keep["steps"])
        # columns the source gained keep to the end; the others keep the order they had before the refresh
        now = list(doc.columns)
        known = [c for c in keep["order"] if c in now]
        target = known + [c for c in now if c not in known]
        if target != now and len(target) == len(now):
            n = len(doc.recipe)
            try:
                doc.move_columns(target, 0)
            except Exception:  # noqa: BLE001
                pass
            del doc.recipe[n:]
        doc.dirty = False
        return skipped

    def _restore_view(self, s, keep, doc):
        g = s.grid
        cols = set(doc.columns)
        g.hidden = {c for c in keep["hidden"] if c in cols}
        g.colw = {c: w for c, w in keep["colw"].items() if c in cols}
        g.frozen_cols, g.frozen_rows = keep["frozen_cols"], keep["frozen_rows"]

    def open_recent(self, spec):
        m = self.main
        if spec["kind"] == "csv":
            return m.open_file(spec["path"], LoadOptions(**spec.get("opts", {})))
        pwd = None
        import dbsource
        if dbsource.needs_password(spec):
            from PySide6.QtWidgets import QInputDialog
            pwd, ok = QInputDialog.getText(m, tr("Connect"), tr("Password for the database:"), QLineEdit.Password)
            if not ok:
                return
        if spec["kind"] in ("db", "odbc"):
            return self._load_db_specs([spec], pwd)
        if spec["kind"] == "cloud":
            def opened(doc):
                doc.query, doc.query_title = spec, spec["title"]
                m.add_doc(doc)
            return m.run_task(f"Copying {spec['url']}…", lambda: self.cloud_doc(spec), opened, cancellable=True)
        m.run_task(f"Loading {describe(spec)}…", lambda: load(spec, pwd), lambda fr: self._add_frames(fr, spec), cancellable=True)
