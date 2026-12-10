import os

import polars as pl
import pytest
from PySide6.QtCore import Qt

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cellstyle  # noqa: E402
from engine import Document  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def doc():
    return Document(pl.DataFrame({"a": [1, 2, 3, 4], "b": ["x", "y", "z", "w"]}), title="S")


def test_apply_toggle_clear_and_page_styles():
    d = doc()
    cellstyle.apply(d, (0, 0, 1, 1), "cells", {"bold": True, "fg": "#ff0000"})
    st = cellstyle.page_styles(d, d.rids_range(0, 3).to_list())
    assert st[(0, 0)] == {"bold": True, "fg": "#ff0000"} and (2, 0) not in st
    cellstyle.apply(d, (0, 1, 0, 1), "cols", {"bg": "#00ff00"})
    st = cellstyle.page_styles(d, d.rids_range(0, 3).to_list())
    assert st[(3, 1)] == {"bg": "#00ff00"}
    cellstyle.apply(d, (0, 0, 1, 0), "cells", {"bold": None})
    assert "bold" not in cellstyle.effective(d, 0, "a")
    cellstyle.clear(d, (0, 0, 3, 1), "all")
    assert not cellstyle.has_styles(d)


def test_styles_follow_rows_when_sorting_and_state_roundtrip():
    d = doc()
    cellstyle.apply(d, (0, 0, 0, 0), "cells", {"bold": True})        # row with a=1
    d.set_sort([("a", True)])
    assert cellstyle.page_styles(d, d.rids_range(0, 3).to_list()).get((3, 0)) == {"bold": True}
    d2 = doc()
    cellstyle.from_state(d2, cellstyle.to_state(d))
    assert cellstyle.effective(d2, 0, "a") == {"bold": True}


def test_too_many_cells():
    d = Document(pl.DataFrame({"a": list(range(500_000))}))
    with pytest.raises(ValueError):
        cellstyle.apply(d, (0, 0, 499_999, 0), "cells", {"bold": True})
    cellstyle.apply(d, (0, 0, 0, 0), "cols", {"bold": True})            # whole column is fine


def test_gui_buttons_shortcuts_and_paint(win, qapp):
    win.add_doc(doc())
    g = win.sheet().grid
    g.set_selection((0, 0), (1, 1))
    win.actions["fmt_bold"].trigger()
    assert cellstyle.effective(win.sheet().doc, 0, "a").get("bold")
    win.actions["fmt_bold"].trigger()                                  # toggles off
    assert not cellstyle.effective(win.sheet().doc, 0, "a").get("bold")
    win.apply_format({"bg": "#ffff00", "italic": True, "underline": True, "align": "center", "fg": "#c00000"})
    g.grab()
    g.set_selection((0, 0), (3, 1))
    g.grab()
    win.clear_formatting()
    assert not cellstyle.has_styles(win.sheet().doc)
    assert win.actions["fmt_bold"].shortcut().toString() == "Ctrl+B"


def test_excel_export_keeps_formatting(tmp_path):
    pytest.importorskip("openpyxl")
    from openpyxl import load_workbook
    d = doc()
    cellstyle.apply(d, (1, 0, 1, 0), "cells", {"bold": True, "bg": "#ffff00"})
    cellstyle.apply(d, (0, 1, 0, 1), "cols", {"fg": "#ff0000", "italic": True})
    p = tmp_path / "o.xlsx"
    d.save(str(p))
    ws = load_workbook(p).active
    assert ws["A3"].font.b is True and ws["A3"].fill.fgColor.rgb.endswith("FFFF00")
    assert ws["B2"].font.i is True and ws["B2"].font.color.rgb.endswith("FF0000")
    assert not ws["A2"].font.b


def test_ctrl_click_multi_selection(win, qapp):
    from PySide6.QtCore import QEvent, QPoint, QPointF
    from PySide6.QtGui import QMouseEvent
    d = Document(pl.DataFrame({"a": [1, 2, 3, 4, 5], "b": [10, 20, 30, 40, 50]}), title="M")
    win.add_doc(d)
    g = win.sheet().grid

    def click(pos, mods=Qt.NoModifier):
        e = QMouseEvent(QEvent.MouseButtonPress, QPointF(pos), QPointF(pos), Qt.LeftButton, Qt.LeftButton, mods)
        g._press(e)
        g._release(QMouseEvent(QEvent.MouseButtonRelease, QPointF(pos), QPointF(pos), Qt.LeftButton, Qt.NoButton, mods))

    def center(r, c):
        rc = g.cell_rect(r, c)
        return QPoint(rc.center().x(), rc.center().y())
    click(center(0, 0))
    click(center(2, 1), Qt.ControlModifier)
    click(center(4, 0), Qt.ControlModifier)
    assert g.active == (4, 0) and len(g.extra) == 2
    win._update_selection_stats()
    assert "Sum" in win.lbl_sel.text() and "36" in win.lbl_sel.text()           # 1 + 30 + 5
    win.apply_format({"bold": True})
    for rid, col in ((0, "a"), (2, "b"), (4, "a")):
        assert cellstyle.effective(d, rid, col).get("bold")
    assert not cellstyle.effective(d, 1, "a").get("bold")
    g.grab()
    click(center(1, 1))
    assert g.extra == []


def test_format_undo_redo(win, qapp):
    import cellstyle
    from test_gui import _doc
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 0), (1, 1))
    win.apply_format({"bold": True})
    assert cellstyle.effective(s.doc, s.doc.rid_at(0), "A").get("bold")
    win.actions["undo"].trigger()
    qapp.processEvents()
    assert not cellstyle.effective(s.doc, s.doc.rid_at(0), "A").get("bold")
    win.actions["redo"].trigger()
    qapp.processEvents()
    assert cellstyle.effective(s.doc, s.doc.rid_at(0), "A").get("bold")
    win.clear_formatting()
    assert not cellstyle.effective(s.doc, s.doc.rid_at(0), "A")
    win.actions["undo"].trigger()
    assert cellstyle.effective(s.doc, s.doc.rid_at(0), "A").get("bold")
