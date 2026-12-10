import os

import polars as pl
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtCore import QEvent

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import Document  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def _key(win, k, mods=Qt.NoModifier, text=""):
    e = QKeyEvent(QEvent.KeyPress, k, mods, text)
    win.sheet().grid.keyPressEvent(e)


def test_ctrl_arrow_jumps_like_excel(win, qapp):
    vals = ["a", "b", "c", None, None, "d", "e", None, "f"]
    d = Document(pl.DataFrame({"x": vals, "y": ["1"] * 9, "z": [None] * 9}), title="T")
    win.add_doc(d)
    g = win.sheet().grid
    g.set_selection((0, 0))
    _key(win, Qt.Key_Down, Qt.ControlModifier)
    assert g.active == (2, 0)                     # end of the first block
    _key(win, Qt.Key_Down, Qt.ControlModifier)
    assert g.active == (5, 0)                     # next filled cell
    _key(win, Qt.Key_Down, Qt.ControlModifier)
    assert g.active == (6, 0)
    _key(win, Qt.Key_Down, Qt.ControlModifier)
    assert g.active == (8, 0)
    _key(win, Qt.Key_Up, Qt.ControlModifier)
    assert g.active == (7 - 1, 0) or g.active == (6, 0)
    g.set_selection((0, 0))
    _key(win, Qt.Key_Right, Qt.ControlModifier)
    assert g.active == (0, 1)
    _key(win, Qt.Key_Right, Qt.ControlModifier)
    assert g.active == (0, 2)                     # nothing after y: sheet edge
    g.set_selection((0, 0))
    _key(win, Qt.Key_Down, Qt.ControlModifier | Qt.ShiftModifier)
    assert g.active == (0, 0) and g.ext == (2, 0)


def test_goto_and_sheet_switch(win, qapp):
    win.add_doc(Document(pl.DataFrame({"a": list(range(50))}), title="One"))
    win.add_doc(Document(pl.DataFrame({"a": [1]}), title="Two"))
    assert win.tabs.currentIndex() == 1
    win.step_sheet(-1)
    assert win.tabs.currentIndex() == 0
    win.step_sheet(1)
    assert win.tabs.currentIndex() == 1
    assert win.actions["hide_cols"].shortcut().toString() == "Ctrl+0"
    assert win.actions["move_left"].shortcut().toString() == "Ctrl+Alt+Left"


def test_ctrl_semicolon_inserts_date(win, qapp):
    win.new_sheet()
    g = win.sheet().grid
    g.set_selection((0, 0))
    _key(win, Qt.Key_Semicolon, Qt.ControlModifier, ";")
    _wait(win, qapp)
    import datetime
    win.sheet().doc.commit()
    assert str(win.sheet().doc.base["A"][0]).startswith(datetime.date.today().isoformat())


def test_new_sheet_grows_columns_like_excel(win, qapp):
    win.new_sheet()
    d = win.sheet().doc
    g = win.sheet().grid
    assert d.n_cols == 26
    g.set_selection((0, 24))
    for _ in range(40):
        _key(win, Qt.Key_Right)
    assert d.n_cols > 40 and g.active[1] == 24 + 40
    assert d.columns[26] == "AA" and d.columns[51] == "AZ"
    _key(win, Qt.Key_Right, Qt.ControlModifier)
    g.set_selection((0, d.n_cols - 1))
    g.start_edit("x")
    g.editor.finished.emit("hello", "stay")
    _wait(win, qapp)
    assert d.n_cols > 66


def test_blank_sheet_saves_only_used_columns(tmp_path):
    d = Document.blank()
    d.set_cells([(0, "A", "x"), (0, "C", "y"), (1, "A", "1")])
    d.commit()
    p = tmp_path / "o.csv"
    d.save(str(p))
    assert p.read_text().splitlines()[0].strip() in ("A,B,C", "x,,y") or p.read_text().startswith(("A,B,C", "x,,y"))
    assert "D" not in p.read_text().splitlines()[0]


def test_freeze_panes_rows_and_columns(win, qapp):
    d = Document(pl.DataFrame({"a": list(range(200)), "b": list(range(200)), "c": list(range(200))}), title="F")
    win.add_doc(d)
    g = win.sheet().grid
    g.set_selection((2, 1))
    win.freeze_panes("both")
    assert g.frozen_rows == 2 and g.frozen_cols == 1
    pg = g.page()
    assert [r[0] for r in pg[2][:4]] == ["0", "1", "2", "3"]
    g.verticalScrollBar().setValue(50)
    qapp.processEvents()
    pg = g.page()
    assert [r[0] for r in pg[2][:5]] == ["0", "1", "52", "53", "54"]        # first two rows stay, the rest scrolled
    assert g.row_at(g.hh + 1 * g.rh + 2) == 1 and g.row_at(g.hh + 2 * g.rh + 2) == 52
    assert g.slot_of(1) == 1 and g.slot_of(52) == 2 and g.slot_of(10) is None
    assert g.cell_rect(52, 0).y() == g.hh + 2 * g.rh
    assert g.cell_text(1, 0) == "1" and g.cell_text(53, 0) == "53"
    g.set_selection((60, 1))
    g.grab()                                                                  # paint without errors
    g.set_selection((0, 0), (80, 1))
    g.grab()
    g.set_selection((1, 1))
    _key(win, Qt.Key_Down)
    assert g.active == (2, 1)
    g.ensure_visible(2, 1)
    assert g.top <= 0 or g.stop <= 2 + 1                                       # a row below the frozen ones scrolls into view
    win.freeze_panes("none")
    assert g.frozen_rows == 0 and g.frozen_cols == 0
    assert g.page()[2][0][0] == str(g.top)


def test_freeze_top_row_is_saved_in_project(win, qapp):
    import project
    d = Document(pl.DataFrame({"a": list(range(30))}), title="F")
    win.add_doc(d)
    win.freeze_panes("top")
    assert project.sheet_state(win.sheet())["frozen_rows"] == 1
