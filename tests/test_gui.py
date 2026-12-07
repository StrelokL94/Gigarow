"""GUI behaviour of the grid (runs without a display: Qt 'offscreen' platform)."""
import os
import tempfile
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="tg-gui-")
QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, _TMP)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    import app as A
    A.apply_theme(app, "light")
    return app


@pytest.fixture
def win(qapp):
    import app as A
    w = A.MainWindow()
    w.resize(1300, 800)
    w.show()
    qapp.processEvents()
    yield w
    for i in range(w.tabs.count()):
        w.tabs.widget(i).doc.dirty = False
    w.close()


def _doc():
    from engine import Document
    return Document(pl.DataFrame({"A": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], "B": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
                                  "C": pl.Series([None] * 6, dtype=pl.Float64),
                                  "D": pl.Series([None] * 6, dtype=pl.String)}))


def _wait(w, qapp):
    t = time.time()
    while w._busy and time.time() - t < 60:
        qapp.processEvents()
    qapp.processEvents()


def _center(g, r, c):
    return g.cell_rect(r, c).center()


def test_ribbon_and_layout(win):
    assert win.ribbon.bar.count() == 6
    assert not win.actions["copy"].isEnabled()          # nothing open yet
    s = win.add_doc(_doc())
    assert win.actions["copy"].isEnabled()
    assert s.grid.doc.n_cols == 4


def test_type_value_and_enter_moves_down(win, qapp):
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 3))
    QTest.keyClicks(g, "hello")
    assert g.editor.isVisible()
    QTest.keyClick(g.editor, Qt.Key_Return)
    qapp.processEvents()
    assert g.active == (1, 3)
    assert g.cell_text(0, 3) == "hello"
    assert win.lbl_mode.text() == "Ready"


def test_point_mode_formula_and_fill_handle_double_click(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.set_selection((0, 2))
    QTest.keyClicks(g, "=")
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, _center(g, 0, 0))
    QTest.keyClicks(g.editor, "+")
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, _center(g, 0, 1))
    assert g.editor.text() == "=A1+B1"
    assert win.formula_bar.text() == "=A1+B1"
    QTest.keyClick(g.editor, Qt.Key_Return)
    qapp.processEvents()
    assert d.formula_at(0, "C") == "=A1+B1"
    g.set_selection((0, 2))
    QTest.mouseDClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, g.handle_rect().center())
    _wait(win, qapp)
    assert d.formulas.get("C") == "=A1+B1"            # filled to the end -> live formula column
    assert d.formula_at(5, "C") == "=A6+B6"
    assert g.cell_text(5, 2) == "66"
    assert g.block() == (0, 2, 5, 2)


def test_fill_handle_drag_numbers_series(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.set_selection((0, 3))
    QTest.keyClicks(g, "Item 1")
    QTest.keyClick(g.editor, Qt.Key_Return)
    g.set_selection((0, 3))
    QTest.mousePress(g.viewport(), Qt.LeftButton, Qt.NoModifier, g.handle_rect().center())
    QTest.mouseMove(g.viewport(), _center(g, 3, 3))
    assert g.fill_to == (0, 3, 3, 3)
    QTest.mouseRelease(g.viewport(), Qt.LeftButton, Qt.NoModifier, _center(g, 3, 3))
    _wait(win, qapp)
    assert [g.cell_text(r, 3) for r in range(5)] == ["Item 1", "Item 2", "Item 3", "Item 4", ""]
    d.undo()
    g.invalidate()
    assert g.cell_text(2, 3) == ""


def test_ctrl_d_and_ctrl_enter(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    d.set_cells([(0, "C", "=A1*2")])
    g.set_selection((0, 2), (3, 2))
    win.fill_down()
    _wait(win, qapp)
    assert d.formula_at(3, "C") == "=A4*2"
    assert g.cell_text(3, 2) == "8"
    g.set_selection((0, 3), (2, 3))
    QTest.keyClicks(g, "x")
    QTest.keyClick(g.editor, Qt.Key_Return, Qt.ControlModifier)
    _wait(win, qapp)
    assert [g.cell_text(r, 3) for r in range(4)] == ["x", "x", "x", ""]


def test_copy_paste_shifts_formula(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    d.set_cells([(0, "C", "=A1+B1")])
    win.after_change(s)
    g.set_selection((0, 2))
    win.copy()
    assert g.copy_block == (0, 2, 0, 2)
    g.set_selection((3, 2))
    win.paste()
    _wait(win, qapp)
    assert d.formula_at(3, "C") == "=A4+B4"
    assert g.cell_text(3, 2) == "44"


def test_delete_clears_block_and_undo(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.set_selection((0, 0), (1, 1))
    QTest.keyClick(g, Qt.Key_Delete)
    _wait(win, qapp)
    assert g.cell_text(0, 0) == "" and g.cell_text(1, 1) == ""
    win.undo()
    assert g.cell_text(1, 1) == "20"


def test_keyboard_selection(win, qapp):
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 0))
    QTest.keyClick(g, Qt.Key_Down, Qt.ShiftModifier)
    QTest.keyClick(g, Qt.Key_Right, Qt.ShiftModifier)
    assert g.block() == (0, 0, 1, 1) and g.active == (0, 0)
    QTest.keyClick(g, Qt.Key_Down, Qt.ControlModifier)
    assert g.active == (5, 0)
    QTest.keyClick(g, Qt.Key_Space, Qt.ControlModifier)
    assert g.mode == "cols" and s.full_columns_selected() == [0]
    QTest.keyClick(g, Qt.Key_A, Qt.ControlModifier)
    assert g.mode == "all"


def test_autosum_and_name_box(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.set_selection((0, 0), (3, 1))
    win.autosum("SUM")
    _wait(win, qapp)
    assert d.formula_at(4, "A") == "=SUM(A1:A4)"
    assert g.cell_text(4, 1) == "100"
    win.name_box.setText("B3")
    win.goto_from_box()
    assert g.active == (2, 1)


def test_insert_function_starts_entry(win, qapp):
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 2))
    win.insert_function("ROUND")
    assert g.editor.isVisible() and g.editor.text() == "=ROUND("
    g.cancel_edit()
    assert not g.editor.isVisible()


def test_format_zoom_theme(win, qapp):
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 1))
    win.set_format({"kind": "currency", "dec": 2, "sym": "$"})
    from grid import format_number
    assert format_number("1234.5", g.formats["B"]) == "$1,234.50"
    win.change_decimals(-1)
    assert g.formats["B"]["dec"] == 1
    win.set_zoom(1.5)
    assert g.zoom == 1.5 and g.rh > 22
    win.toggle_dark(True)
    from ui_kit import THEME
    assert THEME["name"] == "dark"
    win.toggle_dark(False)
    win.set_zoom(1.0)


def test_large_file_mode_fill(win, qapp, tmp_path):
    from largefile import DiskDocument
    os.environ["GR_CACHE_DIR"] = str(tmp_path / "cache")
    p = tmp_path / "x.csv"
    pl.DataFrame({"a": list(range(1, 51)), "b": [float(i) for i in range(50)]}).write_csv(p)
    d = DiskDocument.open(str(p))
    try:
        s = win.add_doc(d)
        g = s.grid
        g.set_selection((0, 1))
        QTest.keyClicks(g, "=A1*10")
        QTest.keyClick(g.editor, Qt.Key_Return)
        _wait(win, qapp)
        g.set_selection((0, 1))
        win.do_fill((0, 1, 0, 1), (0, 1, 9, 1))
        _wait(win, qapp)
        assert d.formula_at(9, "b") == "=A10*10"
        g.invalidate()
        assert g.cell_text(9, 1) == "100"
    finally:
        d.dirty = False
        win.close_tab(win.tabs.indexOf(s))
        d.close()


def test_f4_toggles_absolute_reference(qapp):
    from PySide6.QtWidgets import QLineEdit
    from grid import toggle_absolute
    e = QLineEdit("=A1+B2")
    e.setCursorPosition(2)
    toggle_absolute(e)
    assert e.text() == "=$A$1+B2"
    toggle_absolute(e)
    assert e.text() == "=A$1+B2"


def test_autofilter_popup(win, qapp):
    from engine import Document
    d = Document(pl.DataFrame({"City": ["Madrid", "Paris", "Berlin", "Paris"], "N": [1, 2, 3, 4]}))
    s = win.add_doc(d)
    g = s.grid
    assert win.autofilter and g.filter_button_rect(0) is not None
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, g.filter_button_rect(0).center())
    pop = [w for w in QApplication.topLevelWidgets() if w.objectName() == "FilterPopup" and w.isVisible()][0]
    t = time.time()
    while pop.data is None and time.time() - t < 20:
        qapp.processEvents()
    texts = [pop.list.item(i).text() for i in range(pop.list.count())]
    assert texts[1:] == ["Berlin", "Madrid", "Paris"]
    pop.list.item(3).setCheckState(Qt.Unchecked)            # untick Paris
    assert pop.all_item.checkState() == Qt.PartiallyChecked
    pop._apply()
    _wait(win, qapp)
    assert d.n_rows == 2 and "City" in d.col_filters
    win.clear_view()
    _wait(win, qapp)
    assert d.n_rows == 4 and not d.col_filters


def test_paint_survives_column_changes_behind_its_back(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.viewport().repaint()
    d.add_column("E")                 # like a background task: the grid is not told yet
    g.viewport().repaint()
    d.delete_columns(["A", "B"])
    win._busy = True                  # a task is still running: the old page is painted
    try:
        g.viewport().repaint()
        g.cell_rect(0, 5)
        g.col_at(5000)
    finally:
        win._busy = False
    win.after_change(s)
    g.viewport().repaint()
    assert len(g.cum) == d.n_cols + 1


def test_drag_header_moves_columns(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    d.set_cells([(0, "C", "=A1+B1")])
    win.after_change(s)
    hdr = lambda c: g.cell_rect(g.top, c).center() - __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(0, g.rh)
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, hdr(0))          # select column A
    assert g.mode == "cols" and g.block()[1] == 0
    QTest.mousePress(g.viewport(), Qt.LeftButton, Qt.NoModifier, hdr(0))
    end = g.cell_rect(g.top, 2)
    target = end.topRight() + __import__("PySide6.QtCore", fromlist=["QPoint"]).QPoint(-3, -g.rh + 5)
    QTest.mouseMove(g.viewport(), hdr(1))
    QTest.mouseMove(g.viewport(), target)
    assert g.drag == "movecol" and g.move_gap == 3
    QTest.mouseRelease(g.viewport(), Qt.LeftButton, Qt.NoModifier, target)
    _wait(win, qapp)
    assert d.columns == ["B", "C", "A", "D"]
    assert d.formula_at(0, "C") == "=C1+A1"          # references follow the moved column
    assert g.block()[1] == 2 and g.mode == "cols"
    win.move_column(-1)                                # Ctrl+Shift+Left
    _wait(win, qapp)
    assert d.columns == ["B", "A", "C", "D"]


def test_fx_button_opens_insert_function(win, qapp, monkeypatch):
    import formula_ui
    s = win.add_doc(_doc())
    s.grid.set_selection((0, 2))
    monkeypatch.setattr(formula_ui.InsertFunctionDialog, "exec", lambda self: 1)
    import app as A
    monkeypatch.setattr(A.InsertFunctionDialog, "exec", lambda self: 1)
    win.fb_fx.click()
    assert s.grid.editor.isVisible() and s.grid.editor.text() == "=SUM("
    s.grid.cancel_edit()


def test_plus_minus_start_formulas_and_undo_while_editing(win, qapp):
    s = win.add_doc(_doc())
    g, d = s.grid, s.doc
    g.set_selection((0, 2))
    QTest.keyClicks(g, "+")
    QTest.mouseClick(g.viewport(), Qt.LeftButton, Qt.NoModifier, _center(g, 0, 0))   # point mode works with +
    QTest.keyClicks(g.editor, "*2")
    assert g.editor.text() == "+A1*2"
    QTest.keyClick(g.editor, Qt.Key_Return)
    _wait(win, qapp)
    assert d.formula_at(0, "C") == "=+A1*2" and g.cell_text(0, 2) == "2"
    g.set_selection((1, 3))
    QTest.keyClicks(g, "-abc")
    QTest.keyClick(g.editor, Qt.Key_Return)
    _wait(win, qapp)
    assert g.cell_text(1, 3) == "-abc" and d.formula_at(1, "D") is None     # not a formula: kept as text
    g.set_selection((2, 3))
    QTest.keyClicks(g, "x")
    QTest.keyClick(g.editor, Qt.Key_Z, Qt.ControlModifier)     # used to recurse forever
    QTest.keyClick(g.editor, Qt.Key_Z, Qt.ControlModifier)
    g.cancel_edit()
    QTest.keyClick(g, Qt.Key_Z, Qt.ControlModifier)             # undo the -abc entry
    _wait(win, qapp)
    assert g.cell_text(1, 3) == ""
