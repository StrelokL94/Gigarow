"""Get Data: nothing of a source may get lost or change on its way in."""
import datetime as dt
import json
import os
import sqlite3
import time
import uuid
from decimal import Decimal as D

import polars as pl
import pytest

import dbsource
import getdata as G
from engine import Document, LoadOptions, read_table
from largefile import DiskDocument
from test_gui import qapp, win  # noqa: F401


@pytest.fixture(autouse=True)
def _cache(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))


def _both(path, opts=None):
    """The file read in both modes: must be the same. Returns (table, note)."""
    df, info = read_table(str(path), opts)
    big = DiskDocument.open(str(path), opts)
    try:
        other = big._plan().collect().select(df.columns)
        assert other.schema == df.schema and other.equals(df) and big.load_note == info["note"]
        assert [c for c in big.columns] == df.columns
    finally:
        big.close()
    return df, info["note"]


# ------------------------------------------------------------------ rows longer than the header
@pytest.mark.parametrize("text, columns, last, noted", [
    ("a,b\n1,2\n3,4,5\n6,7,8,9\n10\n", ["a", "b", "Column3", "Column4"], (10, None, None, None), True),
    ("a,b\n1,2,\n3,4,\n", ["a", "b"], (3, 4), False),                             # only a comma at the end of the lines
    ('a,"b\nc"\r\n1,2\r\n3,4,x\r\n', ["a", "b\nc", "Column3"], (3, 4, "x"), True),
    ("Column3,b\n1,2,9\n", ["Column3", "b", "Column4"], (1, 2, 9), True),
    ("a,b\n" + "1,2\n" * 60_000 + "x,3,4\n", ["a", "b", "Column3"], ("x", 3, 4), True),    # far down the file
    ("a;b\né;2\nç;3;ü\n", ["a", "b", "Column3"], ("ç", 3, "ü"), True),
])
def test_long_rows_are_kept(tmp_path, text, columns, last, noted):
    p = tmp_path / "f.csv"
    for enc in ("utf-8", "cp1252"):
        p.write_bytes(text.encode(enc))
        df, note = _both(p)
        assert df.columns == columns and df.row(-1) == last
        assert ("more values" in note) == noted


def test_long_rows_without_header_and_as_text(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("a,b\n" + "1,2\n" * 60_000 + "x,3,4\n")
    df, _note = _both(p, LoadOptions(has_header=False))
    assert df.width == 3 and df.row(-1)[2] in (4, "4")
    p.write_text("a,b\n01,2\n1,2,3\n")
    df, _note = _both(p, LoadOptions(all_text=True))
    assert df.rows() == [("01", "2", None), ("1", "2", "3")]


# ------------------------------------------------------------------ folders
def _folder(tmp_path, **files):
    d = tmp_path / "Data [2024] #1"
    d.mkdir()
    for n, text in files.items():
        (d / f"{n}.csv").write_text(text)
    return d


def _combined(d, **kw):
    files = G.folder_files(str(d), "csv")
    df = G.combine_folder(files, "csv", None, False, **kw)
    big = G.combine_folder_large(files, "csv", False, **kw)
    try:
        other = big._plan().collect().select(df.columns)
        assert other.schema == df.schema and other.equals(df)
    finally:
        big.close()
    return df


def test_folder_with_brackets_and_open_workbooks(tmp_path):
    d = _folder(tmp_path, a="x\n1\n")
    (d / "~$book.xlsx").write_bytes(b"x")
    (d / "book.xlsx").write_bytes(b"x")
    (d / "sub").mkdir()
    (d / "sub" / "b.csv").write_text("x\n2\n")
    assert [os.path.basename(f) for f in G.folder_files(str(d), "excel")] == ["book.xlsx"]
    assert [os.path.basename(f) for f in G.folder_files(str(d), "csv")] == ["a.csv"]
    assert len(G.folder_files(str(d), "csv", True)) == 2


def test_folder_dates_are_read_the_same_way_in_all_files(tmp_path):
    d = _folder(tmp_path, a="d,v\n03/04/2024,1\n", b="d,v\n03/14/2024,2\n")
    assert _combined(d)["d"].to_list() == [dt.date(2024, 3, 4), dt.date(2024, 3, 14)]
    (d / "b.csv").write_text("d,v\n14/03/2024,22\n")
    assert _combined(d)["d"].to_list() == [dt.date(2024, 4, 3), dt.date(2024, 3, 14)]


def test_folder_types(tmp_path):
    # empty in one file: the type of the other; text in one file: as written in all of them
    d = _folder(tmp_path, a="v,p,e\n,1.50,\n", b="v,p,e\n5,n/a,\n", c="v,p,e\n6,2.00,\n")
    df = _combined(d)
    assert df["v"].to_list() == [None, 5, 6]
    assert df["p"].to_list() == ["1.50", "n/a", "2.00"]
    assert df["e"].dtype == pl.String and df["e"].null_count() == 3


def test_folder_by_position_with_the_names_in_another_order(tmp_path):
    d = _folder(tmp_path, a="a,b\n1,2\n", b="x,y,a\n3,4,5\n")
    df = _combined(d, by_position=True)
    assert df.columns == ["a", "b", "a_2"] and df.rows() == [(1, 2, None), (3, 4, 5)]


# ------------------------------------------------------------------ JSON
@pytest.mark.parametrize("first, late, value", [
    ({"a": 1}, {"a": 2, "b": "late"}, (2, "late")), ({"a": 1}, {"a": 2.5}, (2.5,)), ({"a": 1}, {"a": "x"}, ("x",)),
    ({"a": None}, {"a": 5}, (5,)), ({"a": 1}, {"a": {"y": 2}}, ('{"y": 2}',)),
])
def test_json_values_far_down_the_file(tmp_path, first, late, value):
    rows = [first] * 500 + [late]
    p, q = tmp_path / "a.json", tmp_path / "a.jsonl"
    p.write_text(json.dumps(rows))
    q.write_text("\n".join(json.dumps(r) for r in rows))
    for f in (p, q):
        df = G.flatten(G.read_json(str(f)))
        assert df.height == 501 and df.row(-1) == value


# ------------------------------------------------------------------ databases
def test_sqlite_file_and_table_names(tmp_path):
    f = str(tmp_path / "100% #1?.db".replace("?", ""))
    con = sqlite3.connect(f)
    con.execute('create table "sales.2024" (a, b)')
    con.executemany('insert into "sales.2024" values (?, ?)', [(1, "x"), ("t", None), (2.5, "y")])
    con.commit()
    con.close()
    assert G.sqlite_tables(f) == ["sales.2024"]
    df = G.read_sqlite(f, G.table_query("sales.2024", "sqlite"))
    assert df.rows() == [("1", "x"), ("t", None), ("2.5", "y")]
    assert not [n for n in os.listdir(tmp_path) if n not in (os.path.basename(f), "cache")]
    df = G.read_sqlite(f, 'select a, a, b as a from "sales.2024"')
    assert df.columns == ["a", "a_1", "a_2"]


@pytest.mark.parametrize("vals, dtype, want", [
    ([D("1234567890123456789"), None], pl.Int64, [1234567890123456789, None]),
    ([D("12345678901234567890"), D(1)], pl.String, ["12345678901234567890", "1"]),
    ([D("0.10"), D(2)], pl.Float64, [0.1, 2.0]),
    ([2 ** 70, 1], pl.String, [str(2 ** 70), "1"]),
    ([dt.datetime(2024, 1, 1), "x"], pl.String, ["2024-01-01 00:00:00", "x"]),
    ([b"abc", None], pl.String, ["abc", None]), ([b"\xff\x00"], pl.String, ["0xff00"]),
    ([uuid.UUID(int=5)], pl.String, ["00000000-0000-0000-0000-000000000005"]),
    ([dt.timedelta(hours=5, minutes=3)], pl.Time, [dt.time(5, 3)]),
    ([dt.timedelta(hours=30), dt.timedelta(seconds=-5)], pl.String, ["30:00:00", "-00:00:05"]),
    ([[1, 2], None], pl.String, ["[1, 2]", None]), ([{"a": "é"}], pl.String, ['{"a": "é"}']),
    ([True, None], pl.Boolean, [True, None]), ([1, 2.5], pl.Float64, [1.0, 2.5]),
])
def test_database_values(vals, dtype, want):
    s = G._frame(["v"], [(v,) for v in vals])["v"]
    assert s.dtype == dtype and s.to_list() == want


class _Cursor:
    def __init__(self, con):
        self.con, self.description = con, None

    def execute(self, q, args=None):
        self.con.log.append(q)
        self.rows, self.description = [], None
        if "SELECT " in q or q.startswith("FETCH"):
            self.description = [("id",), ("id",)]
            self.rows = [(i, i) for i in range(3)] if not self.con.sent else []
            self.con.sent = not q.startswith("DECLARE")

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def fetchmany(self, n):
        rows, self.rows = self.rows[:n], self.rows[n:]
        return rows


class _Con:
    def __init__(self):
        self.log, self.sent = [], False

    def cursor(self, *_):
        return _Cursor(self)

    def close(self):
        pass


@pytest.mark.parametrize("engine", ["postgres", "mysql", "mssql"])
def test_a_preview_runs_the_query_as_it_is(monkeypatch, engine):
    con = _Con()
    monkeypatch.setattr(dbsource, "connect", lambda *a, **k: con)
    q = "WITH t AS (SELECT 1) SELECT a.id, b.id FROM a, b ORDER BY 1"
    df = dbsource.read({"engine": engine}, "", q + " ;\n", 3)
    assert df.columns == ["id", "id_1"] and df.height == 3
    assert any(line.endswith(q) for line in con.log) and not any(f"({q}" in line for line in con.log)
    assert any("3" in line for line in con.log)                      # the server is told how many rows are wanted


def test_a_query_may_take_longer_than_connecting(monkeypatch):
    import pg8000.dbapi as pg
    limits = []
    con = type("C", (), {"_usock": type("S", (), {"settimeout": lambda self, t: limits.append(t)})()})()
    monkeypatch.setattr(pg, "connect", lambda **k: con)
    assert dbsource.connect({"engine": "postgres", "host": "x"}, "") is con and limits == [None]


def test_only_new_rows_with_parts_of_a_second(tmp_path, monkeypatch):
    first = [(1, dt.datetime(2024, 1, 1, 5, 0, 0, 100)), (2, dt.datetime(2024, 1, 1, 5, 0, 0, 123456))]
    queries = []

    def batches(rows):
        def run(con, engine, q, size=0):
            queries.append(q)
            return ["id", "at"], iter([rows] if rows else [])
        return run
    monkeypatch.setattr(dbsource, "connect", lambda *a, **k: _Con())
    spec = {"kind": "db", "engine": "postgres", "query": "select * from t", "title": "t", "incremental": "at"}
    monkeypatch.setattr(dbsource, "_batches", batches(first))
    assert dbsource.load_doc(spec, "").n_rows == 2
    # the newest row comes again (kept more finely by the server) together with a new one
    monkeypatch.setattr(dbsource, "_batches", batches([first[1], (3, dt.datetime(2024, 1, 1, 5, 0, 0, 123457))]))
    doc = dbsource.load_doc(spec, "")
    assert doc.base["id"].to_list() == [1, 2, 3] and doc.new_rows == 1
    assert queries[1].endswith("""WHERE "at" > '2024-01-01 05:00:00.123456'""")
    at = first[1][1]
    assert dbsource._sql_literal(at, "mssql") == "CAST('2024-01-01T05:00:00.123456' AS datetime2)"
    assert dbsource._sql_literal(at, "odbc") == "{ts '2024-01-01 05:00:00.123'}"
    assert dbsource._sql_literal("O'Neil\\", "mysql") == "'O''Neil\\\\'"


def test_connection_strings():
    assert G.with_password("DSN=x", "a;b}") == "DSN=x;PWD={a;b}}}" and G.with_password("DSN=x", "") == "DSN=x"
    assert G.with_password("DSN=x", "p@ss!") == "DSN=x;PWD=p@ss!"
    assert not dbsource.needs_password({"kind": "odbc", "conn": "DRIVER={Microsoft Access Driver}", "asks": False})
    assert dbsource.needs_password({"kind": "odbc", "conn": "DSN=x", "asks": True})
    assert G.quote_ident("a.b", "postgres") == '"a"."b"' and G.quote_ident("a.b", "postgres", True) == '"a.b"'


# ------------------------------------------------------------------ web pages and the clipboard
def test_web_tables():
    (n1, a), (n2, b), (n3, c) = G.html_tables("""
      <table><tr><th>City<th>Code<th>Day<tr><td rowspan=2>Paris<td>01<td>31/01/24<tr><td>02<td>01/02/24</table>
      <table><caption>T</caption><tr><td>x</td><td>y<script>var a = 1;</script></td></tr>
        <tr><td colspan="2">1</td></tr></table>
      <table><caption>T</caption><tr><th>k</th></tr><tr><td>5</td></tr>""")
    assert a.columns == ["City", "Code", "Day"]
    assert a.rows() == [("Paris", "01", dt.date(2024, 1, 31)), ("Paris", "02", dt.date(2024, 2, 1))]
    assert b.columns == ["x", "y"] and b.rows() == [(1, None)]
    assert n2.startswith("T  (") and n3.startswith("T (3)") and c.rows() == [(5,)]


def test_refresh_of_a_web_table_that_grew(monkeypatch, tmp_path):
    def page(rows):
        p = tmp_path / "page.html"
        p.write_text("<table><tr><th>a</th></tr><tr><td>1</td></tr></table><table><tr><th>b</th></tr>" +
                     "<tr><td>2</td></tr>" * rows + "</table>")
        return str(p), "html"
    name = G.read_html_file(page(1)[0])[1][0]
    monkeypatch.setattr(G, "fetch_url", lambda u: page(3))
    (_t, df), = G.load({"kind": "web", "url": "x", "table": name, "title": "t"})
    assert df.columns == ["b"] and df.height == 3
    with pytest.raises(ValueError, match="no longer"):
        G.load({"kind": "web", "url": "x", "table": "Prices  (1 × 1)", "title": "t"})


def test_kind_of_a_download(monkeypatch):
    import io
    for data, ctype, url, want in [
            (b"a,b\n1,2\n", "application/vnd.ms-excel", "http://x/data.csv", "csv"),
            (b"PK\x03\x04zip", "application/octet-stream", "http://x/get?id=5", "excel"),
            (b"PAR1....", "application/octet-stream", "http://x/get", "parquet"),
            (b"  <!doctype html><p>", "text/html", "http://x/", "html"),
            (b"<html>sign in", "text/html", "http://x/data.csv", "html"),
            (b"[1]", "application/json; charset=utf-8", "http://x/api", "json"),
            (b"a\tb\n", "text/plain", "http://x/raw", "csv")]:
        r = io.BytesIO(data)
        r.headers, r.geturl = {"Content-Type": ctype}, lambda u=url: u
        monkeypatch.setattr(G.urllib.request, "urlopen", lambda *a, **k: r)
        path, kind = G.fetch_url(url)
        with open(path, "rb") as f:
            assert f.read() == data and kind == want, url
        os.remove(path)


def test_clipboard_with_long_rows_and_dates():
    df = G.parse_clipboard("day\tn\r\n31/01/24\t1\r\n01/02/24\t2\t3\r\n")
    assert df.rows() == [(dt.date(2024, 1, 31), 1, None), (dt.date(2024, 2, 1), 2, 3)]


# ------------------------------------------------------------------ the window
def _wait(win, qapp):
    end = time.time() + 20
    quiet = 0
    while time.time() < end and quiet < 8:
        qapp.processEvents()
        quiet = 0 if win._busy else quiet + 1
        time.sleep(0.01)


def test_navigator_loads_the_table_that_is_shown(win, qapp):  # noqa: F811
    d = G.NavigatorDialog(win, "Navigator", ["a", "b", "c"], lambda n: pl.DataFrame({n: [1]}))
    d.list.setCurrentRow(1)
    assert d.chosen() == ["b"]
    d.list.item(2).setCheckState(G.Qt.Checked)
    assert d.chosen() == ["c"]
    d.close()


def test_several_sqlite_tables_are_all_loaded(win, qapp, tmp_path, monkeypatch):  # noqa: F811
    db = str(tmp_path / "d.db")
    con = sqlite3.connect(db)
    for t in "abc":
        con.execute(f"create table {t}(x)")
        con.execute(f"insert into {t} values ('{t}')")
    con.commit()
    con.close()
    monkeypatch.setattr(G.NavigatorDialog, "exec", lambda self: 1)
    monkeypatch.setattr(G.NavigatorDialog, "chosen", lambda self: ["a", "b", "c"])
    n = win.tabs.count()
    win.getdata._sqlite_nav(db, ["a", "b", "c"])
    _wait(win, qapp)
    assert win.tabs.count() == n + 3


def test_editing_a_step_with_commas_in_column_names():
    from steps_ui import _from_text, _to_text
    for v in (["a", "b c"], ["Last, First", "Age"], [" a"], [""], ["[x]", "y"], []):
        assert _from_text(_to_text(v), v) == v
    assert _from_text("a, b", ["Last, First"]) == ["a", "b"] and _from_text("9007199254740993", 1) == 9007199254740993
