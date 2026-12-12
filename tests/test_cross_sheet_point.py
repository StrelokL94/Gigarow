"""Typing a formula, switching to another sheet and picking a column / cell there (Excel's cross-sheet point mode)."""
import os
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from test_gui import qapp, win  # noqa: E402,F401
from engine import Document  # noqa: E402


def _two(win, qapp):
    win.error = lambda *a, **k: (_ for _ in ()).throw(AssertionError(a))
    s2 = win.add_doc(Document(pl.DataFrame({"city": ["x", "y", "x", "z", "y"], "n": [1, 2, 3, 4, 5]}), title="Data"))
    s1 = win.add_doc(Document(pl.DataFrame({"A": [None] * 8, "B": [None] * 8}), title="Main"))
    win.tabs.setCurrentWidget(s1)
    qapp.processEvents()
    return s1, s2


def _wait(qapp, n=30):
    for _ in range(n):
        qapp.processEvents()
        time.sleep(0.02)


def test_unique_with_column_picked_on_other_sheet(win, qapp):
    s1, s2 = _two(win, qapp)
    g1 = s1.grid
    g1.set_selection((0, 0))
    g1.start_edit("+unique(")
    assert g1.editor.isVisible()
    win.step_sheet(-1)                                  # Ctrl+PgUp: to the Data sheet
    qapp.processEvents()
    assert win.sheet() is s2 and win.edit_sheet is s1
    g2 = s2.grid
    g2.setFocus()
    QTest.keyClick(g2, Qt.Key_Space, Qt.ControlModifier)    # Ctrl+Space: select the column
    qapp.processEvents()
    assert g1.editor.text() == "+unique(Data!A:A", g1.editor.text()
    QTest.keyClick(g2, Qt.Key_Right)                    # point mode keeps moving the reference
    QTest.keyClick(g2, Qt.Key_Return)                   # Enter: entered into the cell of the first sheet
    _wait(qapp)
    assert win.sheet() is s1 and win.edit_sheet is None
    f = s1.doc.formula_at(s1.doc.rid_at(0), "A")
    assert f and "Data!B1" in f and f.endswith(")"), f          # the missing ) was added, like Excel


def test_unique_column_enter_fills_list(win, qapp):
    s1, s2 = _two(win, qapp)
    g1, g2 = s1.grid, s2.grid
    g1.set_selection((0, 0))
    g1.start_edit("+unique(")
    win.step_sheet(-1)
    g2.setFocus()
    QTest.keyClick(g2, Qt.Key_Space, Qt.ControlModifier)
    QTest.keyClick(g2, Qt.Key_Return)
    _wait(qapp)
    assert win.sheet() is s1
    assert s1.doc.base["A"].to_list()[:4] == ["x", "y", "z", None]


def test_click_cell_and_escape(win, qapp):
    s1, s2 = _two(win, qapp)
    g1, g2 = s1.grid, s2.grid
    g1.set_selection((0, 1))
    g1.start_edit("=SUM(")
    win.step_sheet(-1)
    qapp.processEvents()
    pt = g2.viewport().mapFromGlobal(g2.viewport().mapToGlobal(g2.cell_rect(1, 1).center()))
    QTest.mouseClick(g2.viewport(), Qt.LeftButton, Qt.NoModifier, pt)
    assert g1.editor.text() == "=SUM(Data!B2", g1.editor.text()
    QTest.keyClick(g2, Qt.Key_Escape)
    qapp.processEvents()
    assert win.sheet() is s1 and win.edit_sheet is None and not g1.editor.isVisible()


def test_typing_continues_the_formula(win, qapp):
    s1, s2 = _two(win, qapp)
    g1 = s1.grid
    g1.set_selection((0, 1))
    s2.grid.set_selection((0, 1))
    g1.start_edit("=SUM(")
    win.step_sheet(-1)
    s2.grid.setFocus()
    QTest.keyClick(s2.grid, Qt.Key_Space, Qt.ControlModifier)
    QTest.keyClicks(s2.grid, ")")
    qapp.processEvents()
    assert win.sheet() is s2 and g1.editor.text().endswith(")")      # typing keeps us on the other sheet
    QTest.keyClick(s2.grid, Qt.Key_Return)
    _wait(qapp)
    assert win.sheet() is s1
    assert s1.doc.base["B"].to_list()[0] == 15


def test_sumifs_across_sheets_stays_on_the_other_sheet(win, qapp):
    s1, s2 = _two(win, qapp)
    g1, g2 = s1.grid, s2.grid
    g1.set_selection((0, 0))
    g1.start_edit("=sumifs(")
    win.step_sheet(-1)
    g2.setFocus()
    g2.set_selection((0, 1))
    QTest.keyClick(g2, Qt.Key_Space, Qt.ControlModifier)        # n column
    QTest.keyClicks(g2, ",")                                    # typing keeps us on the Data sheet
    assert win.sheet() is s2 and win.edit_sheet is s1
    g2.set_selection((0, 0))
    QTest.keyClick(g2, Qt.Key_Space, Qt.ControlModifier)        # city column
    QTest.keyClicks(g2, ',"x")')
    assert g1.editor.text() == '=sumifs(Data!B:B,Data!A:A,"x")', g1.editor.text()
    QTest.keyClick(g2, Qt.Key_Return)
    _wait(qapp)
    assert win.sheet() is s1 and win.edit_sheet is None
    assert s1.doc.base["A"].to_list()[0] == 4.0


def test_real_shortcuts_without_manual_focus(win, qapp):
    """Ctrl+PgUp typed inside the cell editor, then Ctrl+Space on whatever widget has the focus."""
    s1, s2 = _two(win, qapp)
    win.show()
    g1 = s1.grid
    g1.set_selection((0, 0))
    g1.start_edit("=sumifs(")
    _wait(qapp, 5)
    QTest.keyClick(qapp.focusWidget(), Qt.Key_PageUp, Qt.ControlModifier)
    _wait(qapp, 10)
    assert win.sheet() is s2, win.sheet().doc.title
    fw = qapp.focusWidget()
    assert fw is s2.grid or s2.grid.isAncestorOf(fw) or fw is s2.grid.viewport(), fw
    QTest.keyClick(fw, Qt.Key_Space, Qt.ControlModifier)
    assert g1.editor.text() == "=sumifs(Data!A:A", g1.editor.text()
    QTest.keyClicks(qapp.focusWidget(), ",")
    QTest.keyClick(qapp.focusWidget(), Qt.Key_PageDown, Qt.ControlModifier)      # back to the formula sheet
    _wait(qapp, 10)
    assert win.sheet() is s1 and g1.editor.isVisible()
    assert g1.editor.text() == "=sumifs(Data!A:A,"


def test_formula_bar_cross_sheet(win, qapp):
    s1, s2 = _two(win, qapp)
    win.show()
    s1.grid.set_selection((0, 0))
    fb = win.formula_bar
    fb.setFocus()
    fb.setText("=sum(")
    fb.setCursorPosition(5)
    _wait(qapp, 5)
    QTest.keyClick(fb, Qt.Key_PageUp, Qt.ControlModifier)
    _wait(qapp, 10)
    assert win.sheet() is s2 and win.edit_sheet is s1
    s2.grid.set_selection((0, 1))
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Space, Qt.ControlModifier)
    assert fb.text() == "=sum(Data!B:B", fb.text()
    QTest.keyClicks(qapp.focusWidget(), ")")
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Return)
    _wait(qapp)
    assert win.sheet() is s1
    assert s1.doc.base["A"].to_list()[0] == 15


# (typed before switching, what is typed after the column was picked on the other sheet, expected value of the cell)
CASES = [
    ("=SUM(", ")", 15), ("+sum(", ")", 15), ("=AVERAGE(", ")", 3), ("=COUNT(", ")", 5), ("=COUNTA(", ")", 5),
    ("=MAX(", ")", 5), ("=MIN(", ")", 1), ("=MEDIAN(", ")", 3), ("=PRODUCT(", ")", 120),
    ("=SUMIFS(", ',Data!A:A,"x")', 4), ("=COUNTIFS(", ',">2")', 3), ("=AVERAGEIFS(", ',Data!A:A,"y")', 3.5),
    ("=COUNTIF(", ',">2")', 3), ("=SUMIF(", ',">2")', 12),
    ("=SUMPRODUCT(", ",Data!B:B)", 55), ("=LARGE(", ",2)", 4), ("=SMALL(", ",2)", 2),
    ("=INDEX(", ",3)", 3), ("=MATCH(4,", ",0)", 4), ("=VLOOKUP(3,", ",1,FALSE)", 3),
    ("=XLOOKUP(4,", ",Data!B:B)", 4), ("=XMATCH(2,", ")", 2), ("=ROWS(", ")", 5),
    ("=TEXTJOIN(\"-\",TRUE,", ")", "1-2-3-4-5"), ("=IF(SUM(", ")>10,1,0)", 1), ("=ROUND(AVERAGE(", "),1)", 3),
    ("=STDEV.P(", ")", 2 ** 0.5), ("=PERCENTILE(", ",0.5)", 3), ("=RANK(3,", ")", 3),
    ("=COUNTBLANK(", ")", 0), ("=CORREL(", ",Data!B:B)", 1.0), ("=LOOKUP(3,", ")", 3),
]


@pytest.mark.parametrize("pre,post,want", CASES)
def test_many_functions_pick_columns_on_another_sheet(win, qapp, pre, post, want):
    s1, s2 = _two(win, qapp)
    g1, g2 = s1.grid, s2.grid
    g2.set_selection((0, 1))                                   # Data!B is the active column of the other sheet
    g1.set_selection((0, 0))
    g1.start_edit(pre)
    win.step_sheet(-1)                                         # Ctrl+PgUp
    qapp.processEvents()
    assert win.sheet() is s2 and g1.editor.text() == pre + "Data!B1", g1.editor.text()     # picked at once
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Space, Qt.ControlModifier)
    assert g1.editor.text() == pre + "Data!B:B", g1.editor.text()
    QTest.keyClicks(qapp.focusWidget(), post)
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Return)
    _wait(qapp)
    assert win.sheet() is s1 and win.edit_sheet is None
    v = s1.doc.base["A"].to_list()[0]
    if isinstance(want, str):
        assert str(v) == want, v
    else:
        assert v is not None and not isinstance(v, str) and abs(float(v) - want) < 1e-9, (v, g1.editor.text())


def test_new_sheets_are_numbered(win, qapp):
    n0 = win.tabs.count()
    for _ in range(3):
        win.new_sheet()
    names = [win.tabs.tabText(i) for i in range(n0, win.tabs.count())]
    assert names == ["Sheet1", "Sheet2", "Sheet3"], names


def test_switching_twice_replaces_the_reference(win, qapp):
    s1, s2 = _two(win, qapp)
    s3 = win.add_doc(Document(pl.DataFrame({"z": [9, 8]}), title="Third"))
    win.tabs.setCurrentWidget(s1)
    g1 = s1.grid
    g1.set_selection((0, 0))
    g1.start_edit("=SUM(")
    win.step_sheet(1)
    assert win.sheet() is s3 and g1.editor.text() == "=SUM(Third!A1", g1.editor.text()
    win.step_sheet(-1)                                   # back on the formula's own sheet
    win.step_sheet(-1)                                   # to Data
    assert win.sheet() is s2 and g1.editor.text() == "=SUM(Data!A1", g1.editor.text()


def test_ctrl_space_again_turns_a_cell_reference_into_the_column(win, qapp):
    s1, s2 = _two(win, qapp)
    g1, g2 = s1.grid, s2.grid
    g1.set_selection((0, 0))
    g1.start_edit("=SUM(")
    win.step_sheet(-1)
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Space, Qt.ControlModifier)
    QTest.keyClicks(qapp.focusWidget(), ",")
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Right)                       # a cell reference while the column stays selected
    assert g1.editor.text() == "=SUM(Data!A:A,Data!B1", g1.editor.text()
    QTest.keyClick(qapp.focusWidget(), Qt.Key_Space, Qt.ControlModifier)
    assert g1.editor.text() == "=SUM(Data!A:A,Data!B:B", g1.editor.text()


def test_unique_on_a_new_sheet_adds_the_rows_it_needs(win, qapp):
    n = 4321
    src = win.add_doc(Document(pl.DataFrame({"city": [f"c{i}" for i in range(n)]}), title="Data"))
    win.new_sheet()
    s = win.sheet()
    assert s.doc.n_rows == 1000
    g = s.grid
    g.set_selection((2, 0))
    text = "=UNIQUE(Data!A:A)"
    g.start_edit(text)
    g.editor.finished.emit(text, "stay")
    _wait(qapp, 40)
    assert s.doc.n_rows >= 2 + n, s.doc.n_rows
    col = s.doc.base[s.doc.columns[0]]
    assert col[2] == "c0" and col[2 + n - 1] == f"c{n - 1}"
    win.undo() if hasattr(win, "undo") else None
