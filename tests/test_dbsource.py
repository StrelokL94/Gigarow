"""Built-in database connectors. The live tests run only when test servers are reachable
(GIGAROW_TEST_PG = host:port:user:password:database, GIGAROW_TEST_MYSQL = same)."""
import os

import polars as pl
import pytest

import dbsource as D
from test_gui import qapp, win  # noqa: F401


def _params(var, engine):
    v = os.environ.get(var)
    if not v:
        pytest.skip(f"{var} not set")
    host, port, user, pw, db = v.split(":")
    return {"kind": "db", "engine": engine, "host": host, "port": int(port), "user": user, "database": db}, pw


def test_direct_links():
    assert D.direct_link("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOp/view?usp=sharing") == \
        "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOp&export=download&confirm=t"
    assert D.direct_link("https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKl/edit#gid=42").endswith(
        "/export?format=csv&gid=42")
    assert D.direct_link("https://www.dropbox.com/s/abc/data.csv?dl=0").endswith("data.csv?dl=1")
    assert D.direct_link("https://example.com/a.csv") == "https://example.com/a.csv"
    assert D.is_cloud("s3://bucket/x.parquet") and not D.is_cloud("https://x")


def test_stream_to_parquet_relaxes_types(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    out = str(tmp_path / "r.parquet")
    batches = [[(1, None), (2, None)], [(3, "x"), (4, 2.5)]]
    n = D.stream_to_parquet(["a", "b"], iter(batches), out)
    df = pl.read_parquet(out)
    assert n == 4 and df["a"].to_list() == [1, 2, 3, 4] and df["b"].cast(pl.String).to_list()[2] == "x"


def test_open_result_large_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    p = str(tmp_path / "r.parquet")
    pl.DataFrame({"a": range(10)}).write_parquet(p)
    monkeypatch.setattr(D, "LARGE_ROWS", 5)
    doc = D.open_result(p, 10, "t")
    assert doc.large and doc.n_rows == 10 and doc.title == "t" and not os.path.exists(p)
    doc.close()


def test_postgres_live(tmp_path, monkeypatch):
    p, pw = _params("GIGAROW_TEST_PG", "postgres")
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    assert "sales" in D.tables(p, pw)
    prev = D.read(p, pw, D.table_query("sales", "postgres"), 5)
    assert prev.height == 5 and prev.columns == ["id", "name", "amount", "day"]
    spec = dict(p, query="select * from sales where id <= 250000;", title="pg sales")
    monkeypatch.setattr(D, "BATCH", 50_000)
    doc = D.load_doc(spec, pw)
    assert doc.n_rows == 250000 and doc.query["query"].startswith("select") and "password" not in doc.query
    monkeypatch.setattr(D, "LARGE_ROWS", 100_000)
    big = D.load_doc(spec, pw)
    assert big.large and big.n_rows == 250000
    big.close()
    with pytest.raises(D.DbError, match="refused the user name or password"):
        D.tables(p, "wrong")


def test_mysql_live(tmp_path, monkeypatch):
    p, pw = _params("GIGAROW_TEST_MYSQL", "mysql")
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    assert "items" in D.tables(p, pw)
    doc = D.load_doc(dict(p, query=D.table_query("items", "mysql"), title="items"), pw)
    assert doc.n_rows == 3 and doc.base["price"].to_list() == [1.5, 2.25, None]
    assert D.read(p, pw, "select * from items", 2).height == 2


def test_window_flow_and_refresh(tmp_path, monkeypatch, qapp, win):
    """Get Data ▸ From database, then Refresh (asks the password again), against a live PostgreSQL."""
    import time

    from PySide6.QtWidgets import QInputDialog
    import getdata
    p, pw = _params("GIGAROW_TEST_PG", "postgres")
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))

    class FakeDb:
        password = type("P", (), {"text": lambda self: pw})()
        def __init__(self, *a): pass
        def exec(self): return True
        def params(self): return dict(p, ssl=False)

    class FakeNav:
        def __init__(self, parent, title, names, preview, multi=True, sql_fn=None):
            assert "sales" in names
            assert preview("sales").height > 0
        def exec(self): return True
        def query_text(self): return "select id, amount from sales where id <= 1000"
        def chosen(self): return []
    monkeypatch.setattr(getdata, "DbDialog", FakeDb)
    monkeypatch.setattr(getdata, "NavigatorDialog", FakeNav)

    def wait():
        t = time.time()
        while time.time() - t < 30:
            qapp.processEvents()
            if not win._busy:
                return
            time.sleep(0.03)
    win.actions["gd_db"].trigger()
    wait()
    wait()
    s = win.sheet()
    assert s.doc.n_rows == 1000 and s.doc.query["kind"] == "db" and s.doc.columns == ["id", "amount"]
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (pw, True))
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    win.getdata.refresh()
    wait()
    assert win.sheet().doc.n_rows == 1000 and win.sheet().doc.query["kind"] == "db"


def test_fetch_cloud_local_and_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    src = tmp_path / "d.csv"
    pl.DataFrame({"a": [1, 2, 3]}).write_csv(src)
    out = D.fetch_cloud(str(src))             # same code path as s3:// … (Polars reads both)
    assert pl.read_parquet(out)["a"].to_list() == [1, 2, 3]
    with pytest.raises(D.DbError, match="csv"):
        D.fetch_cloud("s3://bucket/file.xlsx")
    assert D.cloud_options("s3://b/x.csv").get("aws_skip_signature") == "true" or os.environ.get("AWS_ACCESS_KEY_ID")


def test_postgres_incremental(tmp_path, monkeypatch):
    p, pw = _params("GIGAROW_TEST_PG", "postgres")
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    import pg8000.dbapi as pg
    con = pg.connect(user=p["user"], password=pw, host=p["host"], port=p["port"], database=p["database"])
    cur = con.cursor()
    cur.execute("drop table if exists inc; create table inc(id int, d date)")
    cur.execute("insert into inc select g, date '2026-01-01' + g from generate_series(1, 100) g")
    con.commit()
    spec = dict(p, query="select * from inc", title="inc", incremental="id")
    d1 = D.load_doc(spec, pw)
    assert d1.n_rows == 100 and d1.new_rows == 100
    cur.execute("insert into inc select g, date '2026-01-01' + g from generate_series(101, 130) g")
    con.commit()
    d2 = D.load_doc(spec, pw)
    assert d2.n_rows == 130 and d2.new_rows == 30 and sorted(d2.base["id"].to_list()) == list(range(1, 131))
    d3 = D.load_doc(dict(spec, incremental="d"), pw)            # a date column works too (own history)
    assert d3.n_rows == 130
    cur.execute("drop table inc")
    con.commit()
    con.close()
