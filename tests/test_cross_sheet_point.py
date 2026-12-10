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


def test_typing_returns_to_the_formula(win, qapp):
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
    assert win.sheet() is s1 and g1.editor.text().endswith(")")
    g1.editor.finished.emit(g1.editor.text(), "down")
    _wait(qapp)
    assert s1.doc.base["B"].to_list()[0] == 15
