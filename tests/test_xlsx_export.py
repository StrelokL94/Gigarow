import polars as pl
import pytest

from engine import Document
import excel_io

openpyxl = pytest.importorskip("openpyxl")


def _doc():
    d = Document(pl.DataFrame({"price": [10.0, 20.0, 30.0], "qty": [1, 2, 3], "name": ["a", "b", "c"]}), title="t")
    d.add_formula_column("total", "=[price]*[qty]")
    d.add_formula_column("sum_all", "=SUM([price])")
    d.add_formula_column("look", "=XLOOKUP([name],[name],[price])")
    return d


def test_formula_translation():
    cols = ["price", "qty", "name"]
    assert excel_io.xlsx_formula("=[price]*[qty]", cols) == "=A{r}*B{r}"
    assert excel_io.xlsx_formula('=IF([qty]>1,"x y","z")', cols) == '=IF(B{r}>1,"x y","z")'
    assert excel_io.xlsx_formula("=SUM(A:A)", cols) is None            # ranges are not row-wise
    assert excel_io.xlsx_formula("=[nope]+1", cols) is None
    assert excel_io.xlsx_formula("=A1+1", cols) is None
    assert excel_io.xlsx_formula("=XLOOKUP([name],[name],[price])", cols) is None
    assert excel_io.xlsx_formula("=Data!A1", cols) is None


def test_export_writes_live_formulas_hidden_columns_and_widths(tmp_path):
    d = _doc()
    d.xlsx_view = {"hidden": {"qty"}, "colw": {"price": 140}, "frozen": (0, 1)}
    p = tmp_path / "o.xlsx"
    d.export_excel(str(p))
    wb = openpyxl.load_workbook(p)
    ws = wb.active
    hdr = [c.value for c in ws[1]]
    assert hdr == ["price", "qty", "name", "total", "sum_all", "look"], hdr
    assert ws["D2"].value == "=A2*B2" and ws["D4"].value == "=A4*B4"
    assert ws["E2"].value == 60 or ws["E2"].value == 60.0        # aggregate stays a value
    assert not str(ws["F2"].value).startswith("=")                # lookups stay values
    assert ws.column_dimensions["B"].hidden is True
    assert abs(ws.column_dimensions["A"].width - 20) < 1.5
    assert ws.freeze_panes == "B2"
    cached = openpyxl.load_workbook(p, data_only=True).active
    assert cached["D3"].value == 40


def test_export_all_sheets_in_one_workbook(tmp_path):
    a = _doc()
    b = Document(pl.DataFrame({"k": [1, 2], "v": ["x", "y"]}), title="Other: sheet?")
    c = Document(pl.DataFrame({"z": [5]}), title="Other: sheet?")
    extra = []
    for d in (b, c):
        cols, total, chunk = d._export_source(False)
        extra.append((d.title, cols, total, chunk))
    a.xlsx_extra = extra
    p = tmp_path / "all.xlsx"
    a.export_excel(str(p))
    wb = openpyxl.load_workbook(p)
    assert len(wb.sheetnames) == 3, wb.sheetnames
    assert len({n.lower() for n in wb.sheetnames}) == 3
    assert all(ch not in n for n in wb.sheetnames for ch in ':?*[]/\\')
    assert [c.value for c in wb[wb.sheetnames[1]][1]] == ["k", "v"]
    assert wb[wb.sheetnames[1]]["B3"].value == "y"


def test_sorted_export_keeps_values_not_formulas(tmp_path):
    d = _doc()
    d.set_sort([("price", True)])
    p = tmp_path / "s.xlsx"
    d.export_excel(str(p))
    ws = openpyxl.load_workbook(p).active
    assert not str(ws["D2"].value).startswith("=")
    assert ws["A2"].value == 30


def test_export_workbook_action(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time
    from PySide6.QtWidgets import QApplication, QFileDialog
    import app as A
    qa = QApplication.instance() or QApplication([])
    win = A.MainWindow()
    s1 = win.add_doc(Document(pl.DataFrame({"a": [1, 2]}), title="One"))
    win.add_doc(Document(pl.DataFrame({"b": ["x", "y", "z"]}), title="Two"))
    p = tmp_path / "wb.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(p), ""))
    win.tabs.setCurrentWidget(s1)
    win.export_workbook()
    for _ in range(100):
        qa.processEvents()
        time.sleep(0.03)
        if p.exists():
            break
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames == ["One", "Two"], wb.sheetnames
    assert wb["Two"]["A4"].value == "z"
