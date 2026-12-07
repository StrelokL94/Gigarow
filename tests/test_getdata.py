import json
import sqlite3

import polars as pl

import getdata as G


def test_html_tables():
    html = """<html><body><table><caption>Sales</caption>
      <tr><th>City</th><th>Units</th></tr><tr><td>Madrid</td><td>12</td></tr>
      <tr><td>Paris <br>Centre</td><td>7</td></tr></table>
      <table><tr><td>only one row</td></tr></table></body></html>"""
    tables = G.html_tables(html)
    assert len(tables) == 1
    name, df = tables[0]
    assert name.startswith("Sales")
    assert df.columns == ["City", "Units"] and df["Units"].to_list() == [12, 7]
    assert df["City"][1] == "Paris Centre"


def test_clipboard_tsv():
    df = G.parse_clipboard("a\tb\r\n1\tx\r\n2\ty\r\n")
    assert df.shape == (2, 2) and df["a"].to_list() == [1, 2]


def test_folder_combine(tmp_path):
    pl.DataFrame({"id": [1, 2], "v": [1.5, 2.5]}).write_csv(tmp_path / "jan.csv")
    pl.DataFrame({"id": [3], "v": [9.0], "extra": ["x"]}).write_csv(tmp_path / "feb.csv")
    (tmp_path / "notes.md").write_text("ignore me")
    files = G.folder_files(str(tmp_path), "csv")
    assert [f.split("/")[-1].split("\\")[-1] for f in files] == ["feb.csv", "jan.csv"]
    df = G.combine_folder(files, "csv")
    assert df.height == 3 and df.columns[0] == "Source.Name" and "extra" in df.columns
    spec = {"kind": "folder", "folder": str(tmp_path), "ftype": "csv", "add_name": False}
    (title, df2), = G.load(spec)
    assert df2.height == 3 and "Source.Name" not in df2.columns


def test_json_records_and_nested(tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps({"data": [{"a": 1, "b": {"c": "x"}}, {"a": 2, "b": {"c": "y"}}]}))
    (title, df), = G.load({"kind": "json", "path": str(p)})
    assert df.columns == ["a", "b.c"] and df.height == 2
    p2 = tmp_path / "d.ndjson"
    p2.write_text('{"a": 1, "l": [1, 2]}\n{"a": 2, "l": []}\n')
    df = G.flatten(G.read_json(str(p2)))
    assert df.dtypes[1] == pl.String


def test_sqlite(tmp_path):
    db = tmp_path / "x.db"
    con = sqlite3.connect(db)
    con.execute("create table sales (city text, amount real)")
    con.executemany("insert into sales values (?, ?)", [("Madrid", 1.5), ("Paris", None)])
    con.execute("create view big as select * from sales where amount > 1")
    con.commit()
    con.close()
    assert G.sqlite_tables(str(db)) == ["big", "sales"]
    df = G.read_sqlite(str(db), G.table_query("sales", "sqlite"))
    assert df.shape == (2, 2) and df["amount"].to_list() == [1.5, None]
    (title, df), = G.load({"kind": "sqlite", "path": str(db), "query": "SELECT * FROM big", "title": "t"})
    assert df.height == 1


def test_excel_navigator_source(tmp_path):
    import xlsxwriter
    p = tmp_path / "w.xlsx"
    wb = xlsxwriter.Workbook(p)
    wb.add_worksheet("Ventas").write_row(0, 0, ["a", "b"])
    wb.get_worksheet_by_name("Ventas").write_row(1, 0, [1, "x"])
    wb.add_worksheet("Otra").write_row(0, 0, ["z"])
    wb.get_worksheet_by_name("Otra").write_row(1, 0, [5])
    wb.close()
    assert G.excel_sheets(str(p)) == ["Ventas", "Otra"]
    frames = G.load({"kind": "excel", "path": str(p), "sheets": ["Otra"]})
    assert frames[0][0].endswith("Otra") and frames[0][1]["z"].to_list() == [5]


def test_quoting_and_description():
    assert G.quote_ident("dbo.My Table", "mssql") == "[dbo].[My Table]"
    assert G.table_query("t", "mysql") == "SELECT * FROM `t`"
    assert "***" in G.describe({"kind": "odbc", "conn": "DRIVER={x};UID=a;PWD=secret"})


def test_folder_combine_large(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    d = tmp_path / "f"
    d.mkdir()
    pl.DataFrame({"id": [1, 2], "v": [1.5, 2.5]}).write_csv(d / "a.csv")
    pl.DataFrame({"id": [3], "w": ["x"]}).write_csv(d / "b.csv")
    doc = G.combine_folder_large(G.folder_files(str(d), "csv"), "csv", True)
    try:
        assert doc.large and doc.total_rows == 3 and doc.columns == ["Source.Name", "id", "v", "w"]
    finally:
        doc.close()
