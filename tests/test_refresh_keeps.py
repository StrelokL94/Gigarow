"""Data > Refresh keeps what you did to the columns (like the applied steps of a Power Query)."""
import time

import polars as pl
from PySide6.QtCore import Qt

from test_gui import qapp, win  # noqa: F401


def _wait(qapp, n=60):
    for _ in range(n):
        qapp.processEvents()
        time.sleep(0.03)


def _open(win, qapp, path):
    win.open_file(str(path))
    for _ in range(100):
        _wait(qapp, 2)
        if win.sheet() is not None and win.sheet().doc.n_rows:
            break
    return win.sheet()


def _refresh(win, qapp):
    win.gd.refresh() if hasattr(win, "gd") else win.getdata.refresh()
    _wait(qapp, 60)


def test_rename_move_hide_survive_a_refresh(win, qapp, tmp_path):
    p = tmp_path / "data.csv"
    p.write_text("city,n,x\na,1,9\nb,2,8\nc,3,7\n")
    s = _open(win, qapp, p)
    s.doc.rename_column("n", "Amount")
    s.doc.move_column("x", 0)
    s.grid.hidden = {"city"}
    s.grid.colw["Amount"] = 222
    s.doc.dirty = False
    # the source gets new rows and a new column
    p.write_text("city,n,x,extra\na,1,9,q\nb,2,8,q\nc,3,7,q\nd,4,6,q\n")
    _refresh(win, qapp)
    s = win.sheet()
    assert s.doc.columns == ["x", "city", "Amount", "extra"], s.doc.columns
    assert s.doc.n_rows == 4
    assert s.grid.hidden == {"city"}
    assert s.grid.colw.get("Amount") == 222
    # a second refresh keeps working
    _refresh(win, qapp)
    assert win.sheet().doc.columns == ["x", "city", "Amount", "extra"]


def test_sort_filter_formula_column_survive(win, qapp, tmp_path):
    p = tmp_path / "d2.csv"
    p.write_text("a,b\n1,10\n2,20\n3,30\n")
    s = _open(win, qapp, p)
    s.doc.add_formula_column("c", "=[a]*2")
    s.doc.set_sort([("a", True)])
    s.doc.dirty = False
    p.write_text("a,b\n1,10\n2,20\n3,30\n4,40\n")
    _refresh(win, qapp)
    d = win.sheet().doc
    assert "c" in d.columns
    assert d.sort_spec == [("a", True)], d.sort_spec
    assert d.n_rows == 4 and d.base["c"].to_list()[-1] == 8 or 8 in d.base["c"].to_list()
    assert d.base["c"].to_list().count(None) == 0


def test_a_step_that_no_longer_fits_is_skipped(win, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a))
    p = tmp_path / "d3.csv"
    p.write_text("a,b,c\n1,2,3\n4,5,6\n")
    s = _open(win, qapp, p)
    s.doc.rename_column("b", "B2")
    s.doc.rename_column("c", "C2")
    s.doc.dirty = False
    p.write_text("a,b\n1,2\n4,5\n")                      # column c vanished
    _refresh(win, qapp)
    d = win.sheet().doc
    assert d.columns == ["a", "B2"], d.columns
    assert shown, "the skipped step should be reported"


def test_refresh_of_the_second_sheet_of_a_workbook(win, qapp, tmp_path):
    openpyxl = __import__("pytest").importorskip("openpyxl")
    p = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "One"
    wb.active.append(["a"]); wb.active.append([1])
    w2 = wb.create_sheet("Two")
    w2.append(["b"]); w2.append([2])
    wb.save(p)
    import getdata
    spec = {"kind": "excel", "path": str(p), "sheets": ["One", "Two"]}
    win.getdata._add_frames(getdata.load(spec), spec)
    _wait(qapp, 5)
    two = win.sheet()
    assert two.doc.columns == ["b"], two.doc.columns
    wb2 = openpyxl.Workbook()
    wb2.active.title = "One"; wb2.active.append(["a"]); wb2.active.append([1])
    t2 = wb2.create_sheet("Two"); t2.append(["b"]); t2.append([2]); t2.append([3])
    wb2.save(p)
    getdata.forget_excel()
    _refresh(win, qapp)
    assert win.sheet().doc.columns == ["b"] and win.sheet().doc.n_rows == 2


def test_refresh_keeps_the_project_file(win, qapp, tmp_path):
    p = tmp_path / "d9.csv"
    p.write_text("a,b\n1,10\n2,20\n")
    s = _open(win, qapp, p)
    s.doc.project_path = str(tmp_path / "my.gigarow")
    s.doc.dirty = False
    p.write_text("a,b\n1,10\n2,20\n3,30\n")
    _refresh(win, qapp)
    assert win.sheet().doc.n_rows == 3
    assert win.sheet().doc.project_path == str(tmp_path / "my.gigarow")


def test_refresh_of_a_large_file_stays_in_large_mode_and_keeps_steps(win, qapp, tmp_path):
    p = tmp_path / "big.csv"
    p.write_text("city,n,x\na,1,9\nb,2,8\nc,3,7\n")
    win.open_file(str(p), large=True)
    for _ in range(100):
        _wait(qapp, 2)
        if win.sheet() is not None and win.sheet().doc.n_rows:
            break
    s = win.sheet()
    assert getattr(s.doc, "large", False)
    s.doc.rename_column("n", "Amount")
    s.doc.add_formula_column("dbl", "=[Amount]*2")
    s.doc.dirty = False
    p.write_text("city,n,x\na,1,9\nb,2,8\nc,3,7\nd,4,6\n")
    _refresh(win, qapp)
    s = win.sheet()
    assert getattr(s.doc, "large", False), "a big file must not be loaded into memory by a refresh"
    assert s.doc.n_rows == 4
    assert s.doc.columns == ["city", "Amount", "x", "dbl"], s.doc.columns
    assert s.doc.cell_value(3, "dbl") == 8
