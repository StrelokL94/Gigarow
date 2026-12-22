"""Databases without installing drivers: PostgreSQL, MySQL / MariaDB and SQL Server.

The rows are read in batches and written to a Parquet file on disk as they arrive, so a table with hundreds of
millions of rows never has to fit in memory: a big result opens in large-file mode, a small one as a normal sheet.
Passwords are used for the connection only and are never saved (Refresh asks again).
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import tempfile

import polars as pl

ENGINES = {          # name shown -> (engine, default port)
    "PostgreSQL": ("postgres", 5432),
    "MySQL / MariaDB": ("mysql", 3306),
    "SQL Server": ("mssql", 1433),
}
BATCH = 100_000
LARGE_ROWS = 2_000_000          # results bigger than this (or than ~1/4 of the free memory) open in large-file mode


class DbError(RuntimeError):
    pass


def _need(module, engine):
    try:
        return __import__(module)
    except ImportError as e:
        raise DbError(f"The {engine} connector ('{module}') is not installed in this copy of Gigarow. "
                      f"Rebuild it with the current requirements.txt.") from e


def connect(p: dict, password: str | None = None, timeout=15):
    """p: {"engine", "host", "port", "database", "user", "ssl"}."""
    eng, host, port = p["engine"], (p.get("host") or "localhost").strip(), int(p.get("port") or 0)
    db, user = (p.get("database") or "").strip(), (p.get("user") or "").strip()
    try:
        if eng == "postgres":
            _need("pg8000.dbapi", "PostgreSQL")
            import pg8000.dbapi as pg
            kw = {"ssl_context": True} if p.get("ssl") else {}
            con = pg.connect(user=user, password=password, host=host, port=port or 5432,
                             database=db or None, timeout=timeout, **kw)
            sock = getattr(con, "_usock", None)
            if sock is not None:              # the limit is for connecting; a query may take longer than that
                sock.settimeout(None)
            return con
        if eng == "mysql":
            _need("pymysql", "MySQL")
            import pymysql
            kw = {"ssl": {"ssl": {}}} if p.get("ssl") else {}
            return pymysql.connect(host=host, port=port or 3306, user=user, password=password or "",
                                   database=db or None, connect_timeout=timeout, charset="utf8mb4", **kw)
        if eng == "mssql":
            _need("pytds", "SQL Server")
            import pytds
            return pytds.connect(dsn=host, port=port or 1433, database=db or None, user=user,
                                 password=password or "", login_timeout=timeout, autocommit=True)
    except DbError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DbError(_friendly(e, p)) from e
    raise DbError(f"Unknown database type {eng}")


def _friendly(e, p):
    msg = str(e).strip() or type(e).__name__
    low = msg.lower()
    if "password" in low or "authentication" in low or "access denied" in low or "login failed" in low:
        return f"The server refused the user name or password.\n\n{msg[:400]}"
    if "timed out" in low or "refused" in low or "getaddrinfo" in low or "name or service" in low or \
            "unreachable" in low or "could not connect" in low or "can't connect" in low:
        return (f"Cannot reach {p.get('host')}:{p.get('port')}. Check the server name, the port and that the "
                f"server accepts connections from this computer.\n\n{msg[:400]}")
    return msg[:800]


def dialect(engine):
    return {"mssql": "mssql", "mysql": "mysql"}.get(engine, "ansi")


def quote(name: str, engine: str, column=False) -> str:
    from getdata import quote_ident
    return quote_ident(name, engine, column)


def table_query(table: str, engine: str) -> str:
    return f"SELECT * FROM {quote(table, engine)}"


def clean(query: str) -> str:
    return re.sub(r"[;\s]+$", "", query.strip())


def tables(p: dict, password=None) -> list[str]:
    q = {"postgres": "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema NOT IN "
                     "('pg_catalog', 'information_schema') ORDER BY 1, 2",
         "mysql": "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema NOT IN "
                  "('mysql', 'information_schema', 'performance_schema', 'sys') ORDER BY 1, 2",
         "mssql": "SELECT TABLE_SCHEMA, TABLE_NAME FROM INFORMATION_SCHEMA.TABLES ORDER BY 1, 2"}[p["engine"]]
    con = connect(p, password)
    try:
        cur = con.cursor()
        cur.execute(q)
        rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        raise DbError(_friendly(e, p)) from e
    finally:
        con.close()
    db = (p.get("database") or "").strip()
    out = []
    for schema, name in rows:
        short = p["engine"] == "postgres" and schema == "public" or p["engine"] == "mysql" and schema == db or \
            p["engine"] == "mssql" and schema == "dbo"
        out.append(name if short else f"{schema}.{name}")
    return out


def read(p: dict, password, query: str, n_rows: int | None = None) -> pl.DataFrame:
    """A small result in memory (previews)."""
    from getdata import _frame
    con = connect(p, password)
    try:
        # only the first rows are asked for. The query itself stays as it is: inside another SELECT, some servers
        # refuse an ORDER BY, a WITH or two columns of the same name
        if n_rows and p["engine"] == "postgres":
            cols, batches = _batches(con, "postgres", query, n_rows)
            return _frame(cols, next(batches, []))
        cur = con.cursor()
        if n_rows:
            cur.execute(f"SET ROWCOUNT {int(n_rows)}" if p["engine"] == "mssql" else
                        f"SET SESSION sql_select_limit = {int(n_rows)}")
        cur.execute(clean(query))
        cols = [d[0] for d in cur.description or ()]
        if not cols:
            raise DbError("That query gives no table.")
        return _frame(cols, cur.fetchmany(n_rows) if n_rows else cur.fetchall())
    except DbError:
        raise
    except Exception as e:  # noqa: BLE001
        raise DbError(_friendly(e, p)) from e
    finally:
        con.close()


def _batches(con, engine, query, size=BATCH):
    """(column names, iterator of row batches) – rows are read from the server as they are needed."""
    q = clean(query)
    if engine == "postgres":                       # a server-side cursor: the server sends the rows in batches
        cur = con.cursor()
        cur.execute(f"DECLARE gigarow_cur NO SCROLL CURSOR FOR {q}")
        cur.execute(f"FETCH FORWARD {size} FROM gigarow_cur")
        first = cur.fetchall()
        cols = [d[0] for d in cur.description]

        def it():
            rows = first
            while rows:
                yield rows
                cur.execute(f"FETCH FORWARD {size} FROM gigarow_cur")
                rows = cur.fetchall()
            cur.execute("CLOSE gigarow_cur")
        return cols, it()
    if engine == "mysql":                          # unbuffered cursor: rows stream from the server
        import pymysql.cursors
        cur = con.cursor(pymysql.cursors.SSCursor)
    else:
        cur = con.cursor()
    cur.execute(q)
    cols = [d[0] for d in cur.description]

    def it():
        while True:
            rows = cur.fetchmany(size)
            if not rows:
                break
            yield rows
    return cols, it()


def stream_to_parquet(cols, batches, out_path, progress=None, cancelled=None) -> int:
    """Write row batches into one Parquet file (column types settled over all batches). Returns the row count."""
    from getdata import _frame
    from largefile import cache_dir
    parts, n = [], 0
    tmp_dir = tempfile.mkdtemp(prefix="gigarow-db-", dir=cache_dir())
    try:
        for rows in batches:
            if cancelled and cancelled():
                raise DbError("Cancelled.")
            df = _frame(cols, rows)
            p = os.path.join(tmp_dir, f"part-{len(parts):06d}.parquet")
            df.write_parquet(p)
            parts.append(p)
            n += df.height
            if progress:
                progress(n)
        if not parts:
            _frame(cols, []).write_parquet(out_path)
            return 0
        # different batches can have different types (a column that is empty in the first batch): relax them
        lf = pl.concat([pl.scan_parquet(p, glob=False) for p in parts], how="diagonal_relaxed")
        lf.sink_parquet(out_path)
        return n
    finally:
        for p in parts:
            try:
                os.remove(p)
            except OSError:
                pass
        try:
            os.rmdir(tmp_dir)
        except OSError:
            pass


def open_result(parquet_path, rows, title):
    """A normal sheet for a small result, large-file mode for a big one. The temporary file is removed."""
    from engine import Document
    from largefile import DiskDocument, available_ram_bytes
    try:
        size = os.path.getsize(parquet_path)
        if rows > LARGE_ROWS or size * 6 > available_ram_bytes() * 0.25:
            doc = DiskDocument.open(parquet_path)
            doc.path = None
        else:
            doc = Document(pl.read_parquet(parquet_path, glob=False), title=title)
        doc.title = title
        return doc
    finally:
        try:
            os.remove(parquet_path)
        except OSError:
            pass


def _result_path():
    from largefile import cache_dir
    fd, path = tempfile.mkstemp(prefix="gigarow-db-", suffix=".parquet", dir=cache_dir())
    os.close(fd)
    return path


def _raw_path(spec):
    """Where the rows of an incremental source are kept between refreshes (the password is not part of it)."""
    import hashlib
    import json
    from largefile import cache_dir
    key = {k: v for k, v in spec.items() if k not in ("title", "label")}
    h = hashlib.sha1(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:20]
    return os.path.join(cache_dir(), f"dbraw-{h}.parquet")


def _sql_literal(v, engine=""):
    """A value for a query. Moments keep the parts of a second: without them the newest rows would come again."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, _dt.datetime):
        if engine == "mssql":                 # (its old datetime type does not take a text with 6 decimals)
            return f"CAST('{v.isoformat()}' AS {'datetimeoffset' if v.tzinfo else 'datetime2'})"
        if engine == "odbc":                  # what every ODBC driver understands
            return "{ts '" + v.replace(tzinfo=None).isoformat(" ", "milliseconds") + "'}"
        return "'" + v.isoformat(" ") + "'"
    if isinstance(v, _dt.date):
        return f"CAST('{v.isoformat()}' AS date)" if engine == "mssql" else \
            "{d '" + v.isoformat() + "'}" if engine == "odbc" else "'" + v.isoformat() + "'"
    text = str(v).replace("'", "''")
    return "'" + (text.replace("\\", "\\\\") if engine == "mysql" else text) + "'"


def _incremental(spec, con, engine, path, progress, cancelled):
    """Only the rows whose `incremental` column is above the largest value read last time are fetched; they are
    added to the rows kept from before. (Rows changed in place are seen by a full refresh: clear the column.)"""
    col = spec["incremental"].strip()
    raw = _raw_path(spec)
    old = pl.scan_parquet(raw, glob=False) if os.path.exists(raw) else None
    q = clean(spec["query"])
    last = None
    if old is not None and col in old.collect_schema().names():
        last = old.select(pl.col(col).max()).collect().item()
    if last is not None:
        from getdata import odbc_dialect
        qc = quote(col, engine, True) if engine != "odbc" else col if re.fullmatch(r"\w+", col) else \
            quote(col, odbc_dialect(spec["conn"]), True)
        q = f"SELECT * FROM ({q}) gigarow_new WHERE {qc} > {_sql_literal(last, engine)}"
    cols, it = _batches(con, engine, q)
    new_part = _result_path()
    try:
        n_new = stream_to_parquet(cols, it, new_part, progress, cancelled)
        new = pl.scan_parquet(new_part, glob=False)
        if isinstance(last, _dt.date) and new.collect_schema().get(col) == old.collect_schema()[col]:
            # the server can keep moments more finely than they are sent: the rows of `last` itself come again
            new = new.filter((pl.col(col) > last).fill_null(True))
            n_new = new.select(pl.len()).collect().item()
        parts = ([old] if old is not None else []) + [new]
        pl.concat(parts, how="diagonal_relaxed").sink_parquet(path)
    finally:
        try:
            os.remove(new_part)
        except OSError:
            pass
    import shutil
    tmp = raw + ".tmp"
    shutil.copyfile(path, tmp)
    os.replace(tmp, raw)
    rows = pl.scan_parquet(path, glob=False).select(pl.len()).collect().item()
    return rows, n_new


def load_doc(spec: dict, password=None, progress=None, cancelled=None):
    """Run a saved database source (Get Data / Refresh) into a sheet. spec kind "db" or "odbc"."""
    path = _result_path()
    new_rows = None
    try:
        if spec["kind"] == "odbc":
            import pyodbc
            from getdata import with_password
            con = pyodbc.connect(with_password(spec["conn"], password), timeout=15, autocommit=True)
            engine = "odbc"
        else:
            con = connect(spec, password)
            engine = spec["engine"]
        try:
            try:
                if (spec.get("incremental") or "").strip():
                    rows, new_rows = _incremental(spec, con, engine, path, progress, cancelled)
                else:
                    cols, it = _batches(con, engine, spec["query"])
                    rows = stream_to_parquet(cols, it, path, progress, cancelled)
            except DbError:
                raise
            except Exception as e:  # noqa: BLE001
                raise DbError(_friendly(e, spec)) from e
        finally:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass
        doc = open_result(path, rows, spec["title"])
    except BaseException:
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    doc.query = spec
    doc.query_title = spec["title"]
    doc.new_rows = new_rows
    return doc


def describe(spec: dict) -> str:
    eng = next((k for k, v in ENGINES.items() if v[0] == spec.get("engine")), spec.get("engine", ""))
    return f"{eng}: {spec.get('user', '')}@{spec.get('host', '')}:{spec.get('port', '')}/{spec.get('database', '')}"


def needs_password(spec: dict) -> bool:
    if spec.get("kind") == "odbc":
        if "asks" in spec:
            return bool(spec["asks"])
        c = spec["conn"].lower()
        return "trusted_connection=yes" not in c and "dsn=" not in c
    return spec.get("kind") == "db"


# ------------------------------------------------------------------ cloud storage and share links
CLOUD = ("s3://", "gs://", "gcs://", "az://", "abfs://", "abfss://", "azure://")


def direct_link(url: str) -> str:
    """Share links of Google Drive / Dropbox / OneDrive -> a link that downloads the file itself."""
    u = url.strip()
    m = re.search(r"drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:[^#]*&)?id=)([\w-]{10,})", u)
    if m:
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t"
    m = re.search(r"docs\.google\.com/spreadsheets/d/([\w-]{10,})", u)
    if m:
        gid = re.search(r"[#&?]gid=(\d+)", u)
        return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv" + \
            (f"&gid={gid.group(1)}" if gid else "")
    if re.search(r"(?:www\.)?dropbox\.com/", u):
        u = re.sub(r"([?&])dl=0", r"\1dl=1", u)
        if "dl=1" not in u and "raw=1" not in u:
            u += ("&" if "?" in u else "?") + "dl=1"
        return u
    if re.search(r"(1drv\.ms|onedrive\.live\.com)/", u) and "download=1" not in u:
        return u + ("&" if "?" in u else "?") + "download=1"
    return u


def is_cloud(url: str) -> bool:
    return url.strip().lower().startswith(CLOUD)


def cloud_options(url: str) -> dict:
    """Credentials come from the usual environment variables; a public S3 bucket works without any."""
    u = url.lower()
    if u.startswith("s3://") and not (os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_PROFILE")):
        return {"aws_skip_signature": "true", "aws_region": os.environ.get("AWS_REGION", "us-east-1")}
    return {}


def fetch_cloud(url: str, progress=None) -> str:
    """Copy a CSV / Parquet file (or a folder of them, with *) from cloud storage into a local Parquet file,
    streaming (never all in memory). Returns the local path."""
    u = url.strip()
    low = u.lower().split("?")[0]
    opts = cloud_options(u)
    out = _result_path()
    try:
        if low.endswith((".parquet", ".pq")) or low.endswith("/*") or low.endswith("*.parquet"):
            lf = pl.scan_parquet(u, storage_options=opts or None)
        elif low.endswith((".csv", ".tsv", ".txt", ".csv.gz")):
            sep = "\t" if low.endswith(".tsv") else ","
            lf = None
            kw = dict(separator=sep, storage_options=opts or None)
            schema = dict(pl.scan_csv(u, infer_schema_length=10000, **kw).collect_schema())
        else:
            raise DbError("Give the address of a .csv, .tsv or .parquet file (or a folder of Parquet files "
                          "ending in /*.parquet).")
        if lf is None:
            from engine import read_exact
            read_exact(lambda s: pl.scan_csv(u, schema=s, **kw), schema, lambda x: x.sink_parquet(out))
        else:
            lf.sink_parquet(out)
    except DbError:
        os.remove(out)
        raise
    except Exception as e:  # noqa: BLE001
        os.remove(out)
        msg = str(e).strip()
        if "credential" in msg.lower() or "403" in msg or "401" in msg or "access denied" in msg.lower():
            msg = ("The storage refused access. For a private bucket set the usual environment variables before "
                   "starting Gigarow (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_REGION, "
                   "GOOGLE_APPLICATION_CREDENTIALS, or AZURE_STORAGE_ACCOUNT_NAME / AZURE_STORAGE_ACCOUNT_KEY)."
                   "\n\n" + msg[:400])
        raise DbError(msg[:1200]) from e
    return out
