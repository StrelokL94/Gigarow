import os
import time

import polars as pl
from PySide6.QtWidgets import QApplication, QInputDialog

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import Document  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def _paste(win, qapp, text):
    QApplication.clipboard().setText(text)
    win._clip = None
    win.paste()
    _wait(win, qapp)


def test_paste_past_the_end_grows_a_new_sheet(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    assert d.n_rows == 1000
    n = 5000
    text = "\r\n".join(f"{i}\tname {i}\t{i * 1.5}" for i in range(n)) + "\r\n"
    _paste(win, qapp, text)
    assert d.n_rows == n
    assert d.base["A"][n - 1] == n - 1 and d.base["C"][n - 1] == (n - 1) * 1.5       # typed as numbers
    assert d.base["B"][0] == "name 0"


def test_paste_500k_rows_from_excel(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    n = 500_000
    text = "\r\n".join(f"{i}\tS{i % 97}\t{i % 1000},5\t2024-01-01" for i in range(n)) + "\r\n"
    t = time.time()
    _paste(win, qapp, text)
    secs = time.time() - t
    assert d.n_rows == n and d.n_cols == 26
    assert d.base["A"][n - 1] == n - 1
    assert secs < 60, secs


def test_paste_adds_columns_and_keeps_quoted_cells(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    row = "\t".join(f"v{j}" for j in range(30))
    _paste(win, qapp, row + "\n" + '"line one\nline two"\t"a\ttab"\t"say ""hi"""\n')
    d.commit()
    assert d.n_cols == 30 and d.columns[26] == "AA"
    assert d.base["A"][1] == "line one\nline two" and d.base["B"][1] == "a\ttab" and d.base["C"][1] == 'say "hi"'
    assert d.base["AD"][0] == "v29"


def test_rename_sheet(win, qapp, monkeypatch):
    win.new_sheet()
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("Prices", True)))
    win.rename_sheet(win.tabs.currentIndex())
    assert win.sheet().doc.title == "Prices" and win.tabs.tabText(win.tabs.currentIndex()).endswith("Prices")
    assert win.find_sheet_doc("prices") is win.sheet().doc          # formulas can use the new name


def test_new_sheet_keeps_growing_when_you_work_down(win, qapp):
    win.new_sheet()
    g = win.sheet().grid
    d = win.sheet().doc
    g.set_selection((d.n_rows - 2, 0))
    g.ensure_visible(d.n_rows - 2, 0)
    assert d.n_rows >= 2000


def test_copy_large_block_and_quotes(win, qapp):
    n = 120_000
    df = pl.DataFrame({"a": list(range(n)), "b": ["x"] * n, "c": ['q"t\tab'] + ["y"] * (n - 1)})
    win.add_doc(Document(df))
    s = win.sheet()
    s.grid.set_selection((0, 0), (n - 1, 2), mode="cells")
    win.copy()
    _wait(win, qapp)
    text = QApplication.clipboard().text()
    lines = text.split("\n")
    assert lines[0].startswith('0\tx\t"q""t\tab"') and len(lines) == n


def test_text_numbers_in_formulas_and_paste(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    _paste(win, qapp, "Num\tPct\n1.234,56\t12%\n2.000,00\t5%\n3,5\t7%\n")
    d.set_cells([(10, "C", "=SUM(A:A)"), (11, "C", "=SUM(B:B)")])
    d.commit()
    out = [r[2] for r in d.get_block(10, 2)[0]]
    assert out == ["3238.06", "0.24"] or float(out[0]) == 3238.06


def test_new_sheet_saves_only_used_rows(tmp_path):
    from engine import Document
    d = Document.blank()
    d.set_cells([(0, "A", "x"), (1, "B", "5"), (3, "A", "y")])
    d.commit()
    p = str(tmp_path / "out.csv")
    d.save(p)
    assert open(p).read().count("\n") == 5            # header + 4 used rows


def test_first_row_as_headers(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    _paste(win, qapp, "Name\tAmount\tDay\n" "ana\t1.234,56\t31/12/2024\n" "luis\t2.000,00\t01/01/2025\n")
    win.first_row_as_headers()
    _wait(win, qapp)
    assert d.columns == ["Name", "Amount", "Day"] and d.n_rows == 2
    assert d.schema["Amount"] == pl.Float64 and d.base["Amount"].to_list() == [1234.56, 2000.0]
    assert d.schema["Day"] == pl.Date
