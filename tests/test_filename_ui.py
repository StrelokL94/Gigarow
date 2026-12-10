import os

import polars as pl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import Document  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def test_file_name_in_title_and_status(win, qapp, tmp_path):
    p = tmp_path / "sales_2024.csv"
    p.write_text("a,b\n1,2\n3,4\n")
    d = Document(pl.DataFrame({"a": [1, 3], "b": [2, 4]}), path=str(p), title="My sheet")
    win.add_doc(d)
    win.update_status()
    assert "sales_2024.csv" in win.windowTitle() and "My sheet" in win.windowTitle()
    assert "sales_2024.csv" in win.lbl_file.text()
    assert str(p) in win.tabs.tabToolTip(win.tabs.currentIndex())


def test_cross_sheet_sumifs_in_formula_dialog(win, qapp):
    import formula
    a = Document(pl.DataFrame({"k": ["x", "y", "x"], "v": [1, 2, 3]}), title="Data")
    b = Document(pl.DataFrame({"k": ["x", "y", "q"]}), title="Keys")
    win.add_doc(a)
    win.add_doc(b)
    assert formula.SHEET_LOOKUP is not None
    b.add_formula_column("t", "=SUMIFS(Data![v], Data![k], [k])")
    assert b.base["t"].to_list() == [4.0, 2.0, 0.0]


def test_other_sheet_change_recalculates_dependents(win, qapp):
    a = Document(pl.DataFrame({"k": ["x", "y", "x"], "v": [1, 2, 3]}), title="Data")
    b = Document(pl.DataFrame({"k": ["x", "y"]}), title="Keys")
    win.add_doc(a)
    win.add_doc(b)
    b.add_formula_column("t", "=SUMIFS(Data![v], Data![k], [k])")
    assert b.base["t"].to_list() == [4.0, 2.0]
    win._check_cross_sheet()                      # first look: remember the state of every sheet
    a.set_cells([(0, "v", "10")])
    a.commit()
    win._check_cross_sheet()
    for _ in range(100):
        qapp.processEvents()
        if b.base["t"].to_list() == [13.0, 2.0]:
            break
        import time
        time.sleep(0.05)
    assert b.base["t"].to_list() == [13.0, 2.0]
