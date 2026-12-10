import os
import polars as pl
import xlsxwriter
import xltables as X
from test_gui import win, qapp, _doc, _wait
from engine import Document


def _book(tmp_path):
    p = str(tmp_path / "t.xlsx")
    wb = xlsxwriter.Workbook(p)
    ws = wb.add_worksheet("Data")
    ws.write(0, 0, "junk title")
    rows = [["Name", "Qty", "Price"], ["a", 1, 2.5], ["b", 2, 3.5], ["c", 3, 4.5]]
    for i, r in enumerate(rows):
        ws.write_row(3 + i, 1, r)
    ws.add_table(3, 1, 6, 3, {"name": "Sales", "columns": [{"header": h} for h in rows[0]]})
    ws2 = wb.add_worksheet("Other")
    ws2.write_row(0, 0, ["x", "y"])
    ws2.write_row(1, 0, [1, 2])
    wb.close()
    return p


def test_find_and_read(tmp_path):
    p = _book(tmp_path)
    ts = X.find_tables(p)
    assert [t["name"] for t in ts] == ["Sales"]
    df = X.read_table(p, ts[0])
    assert df.columns == ["Name", "Qty", "Price"] and df.height == 3
    assert X.find_tables(str(tmp_path / "nope.xlsx")) == []


def test_names():
    assert X.valid_name("Sales_2") is None
    assert X.valid_name("A1") and X.valid_name("my table") and X.valid_name("")
    assert X.clean_name("my file.xlsx", []) == "my_file.xlsx"
    assert X.clean_name("1abc", []) .startswith("T_")


def test_export_table_roundtrip(tmp_path):
    d = Document(pl.DataFrame({"Name": ["a", "b"], "Qty": [1, 2]}))
    d.table = X.make("Orders", "TableStyleMedium3", True)
    p = str(tmp_path / "o.xlsx")
    d.save(p)
    ts = X.find_tables(p)
    assert len(ts) == 1 and ts[0]["name"] == "Orders" and ts[0]["style"] == "TableStyleMedium3"
    assert X.read_table(p, ts[0]).height == 2
    d.table = None
    d.save(p)
    assert X.find_tables(p) == []
    d.table = X.make("bad name")                       # an invalid name is skipped instead of writing a broken file
    d.save(p)
    assert X.find_tables(p) == []


def test_open_tables_and_ui(win, qapp, tmp_path, monkeypatch):
    p = _book(tmp_path)
    monkeypatch.setattr(win, "_ask_open_tables", lambda t: True)
    n0 = win.tabs.count()
    win.open_file(p)
    for _ in range(50):
        qapp.processEvents()
        if win.tabs.count() > n0:
            break
        _wait(win, qapp)
    s = win.sheet()
    assert win.tabs.count() == n0 + 1 and s.doc.table["name"] == "Sales" and s.doc.n_rows == 3
    # structured reference
    s.doc.add_formula_column("Total", "=Sales[Qty]*Sales[Price]")
    assert [r[3] for r in s.doc.get_block(0, 3)[0]] in (["2.5", "7", "13.5"], ["2.5", "7.0", "13.5"])
    s.doc.add_formula_column("Sum", "=SUM(Sales[Qty])")
    assert s.doc.get_block(0, 1)[0][0][4] in ("6", "6.0")
    win.actions["table_banded"].trigger()
    assert s.doc.table["banded"] is False
    win.format_table("TableStyleMedium7")
    assert s.doc.table["style"] == "TableStyleMedium7"
    win.table_remove()
    assert s.doc.table is None


def test_project_keeps_table(win, qapp, tmp_path):
    import project
    s = win.add_doc(_doc())
    s.doc.table = X.make("Mine")
    st = project.sheet_state(s)
    assert st["table"]["name"] == "Mine"


def _names(doc, n=3):
    return [r[0] for r in doc.get_block(0, n)[0]]


def test_table_undo_redo(win, qapp):
    s = win.add_doc(_doc())
    win.format_table(None)
    assert s.doc.table
    win.actions["undo"].trigger()
    qapp.processEvents()
    assert not s.doc.table
    win.actions["redo"].trigger()
    qapp.processEvents()
    assert s.doc.table
    win.table_toggle_banded()
    assert s.doc.table["banded"] is False
    win.actions["undo"].trigger()
    assert s.doc.table["banded"] is True
    win.table_remove()
    assert not s.doc.table
    win.actions["undo"].trigger()
    assert s.doc.table


def test_table_only_on_selection_and_export(win, qapp, tmp_path):
    import cellstyle
    s = win.add_doc(Document(pl.DataFrame({"A": ["h", "a", "b", "c", "d", "e"], "B": ["k", "1", "2", "3", "4", "5"],
                                           "C": ["x"] * 6})))
    s.grid.set_selection((1, 0), (4, 1))              # rows 2-5, columns A:B → header is row 2
    win.format_table("TableStyleMedium3")
    reg = s.doc.table["range"]
    assert reg and reg["cols"] == ["A", "B"] and reg["hdr"] == 1 and reg["rid1"] == 4
    win.grab()                                        # paints without errors
    p = str(tmp_path / "r.xlsx")
    s.doc.save(p)
    ts = X.find_tables(p)
    assert len(ts) == 1 and ts[0]["ref"] == "A3:B6"   # sheet row 1 = column names, so data row 2 is sheet row 3
    # rename a column of the table keeps the range
    s.doc.rename_column("A", "Z")
    assert s.doc.table["range"]["cols"] == ["Z", "B"]
    win.actions["undo"].trigger()
    # a sorted sheet exports without the table object (no wrong placement)
    s.doc.set_sort([("B", True)])
    s.doc.save(p)
    assert X.find_tables(p) == []
    # selecting one cell turns it into a whole-sheet table
    s.doc.set_sort([])
    s.grid.set_selection((0, 0))
    win.format_table(None)
    assert s.doc.table["range"] is None
    d = project_roundtrip(s)
    assert d["table"]["range"] is None


def project_roundtrip(s):
    import json
    import project
    return json.loads(json.dumps(project.sheet_state(s)))
