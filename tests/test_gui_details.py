"""Details of the window: numbers in cells, the fill handle, clearing blocks, the style sheet, the user's own ribbon tabs."""
import json
import os
import tempfile
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication, QInputDialog, QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    import app as A
    A.apply_theme(app, "light")
    return app


@pytest.fixture
def win(qapp, monkeypatch):
    import app as A
    monkeypatch.setattr(A.QMessageBox, "question", staticmethod(lambda *a, **k: A.QMessageBox.Yes))
    w = A.MainWindow()
    w.show()
    qapp.processEvents()
    yield w
    for i in range(w.tabs.count()):
        w.tabs.widget(i).doc.dirty = False
    w.close()


def _wait(w, qapp):
    t = time.time()
    while w._busy and time.time() - t < 60:
        qapp.processEvents()
    qapp.processEvents()


# ------------------------------------------------------------------ numbers in cells
def test_numbers_are_rounded_half_up_and_long_ones_stay_exact():
    from grid import format_number
    fmt = {"kind": "number", "dec": 0}
    assert [format_number(x, fmt) for x in ("0.5", "1.5", "2.5", "-2.5")] == ["1", "2", "3", "-3"]
    assert format_number("1.005", {"kind": "number", "dec": 2}) == "1.01"
    assert format_number("1234567890123456789", {"kind": "number", "dec": 0}).replace(",", "") == "1234567890123456789"
    assert format_number("some text", fmt) == "some text"


def test_a_number_that_does_not_fit_is_never_cut(win, qapp):
    from engine import Document
    g = win.add_doc(Document(pl.DataFrame({"A": [1234567890123]}))).grid
    for bold in (False, True):
        font = g.font()
        font.setBold(bold)
        assert set(g._fitted("1234567890123", 40, font, True)) == {"#"}
        assert g._fitted("12", 200, font, True) == "12"
        assert g._fitted("a text that is too long", 40, font, False).endswith("…")
    assert g._fitted("two\nlines", 500, g.font(), False) == "two lines"


# ------------------------------------------------------------------ fill handle and clearing
def test_double_click_on_the_fill_handle_stops_where_the_data_beside_ends(win, qapp):
    from engine import Document
    new = win.add_doc(Document.blank(rows=100, cols=3))
    new.doc.set_cells([(r, "A", str(r)) for r in range(6)])
    new.doc.commit()
    assert new.grid._fill_end(0, 1, 1) == 5
    assert new.grid._fill_end(0, 2, 2) == 0                       # nothing beside it: nothing to fill
    file = win.add_doc(Document(pl.DataFrame({"A": list(range(50)), "B": [None] * 50})))
    assert file.grid._fill_end(0, 1, 1) == 49


def test_delete_clears_every_marked_block_in_one_step(win, qapp):
    from engine import Document
    d = win.add_doc(Document(pl.DataFrame({"A": [1, 2, 3, 4], "B": [5, 6, 7, 8], "C": [9, 10, 11, 12]}))).doc
    g = win.sheet().grid
    g.set_selection((0, 0), (1, 0))
    g.extra = [((3, 2, 3, 2), "cells")]                            # (Ctrl+click on C4)
    win.clear_cells()
    _wait(win, qapp)
    d.commit()
    assert d.base["A"].to_list() == [None, None, 3, 4]
    assert d.base["C"].to_list() == [9, 10, 11, None]
    d.undo()
    assert d.base["A"].to_list() == [1, 2, 3, 4] and d.base["C"].to_list() == [9, 10, 11, 12]


# ------------------------------------------------------------------ look
def test_the_style_works_with_any_user_name(qapp, tmp_path, monkeypatch):
    import ui_kit
    folder = tmp_path / "Ann (x) O'Neil"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(folder))
    sheet = ui_kit.stylesheet()
    assert "O'Neil" in sheet and 'url("' in sheet
    said = []
    from PySide6.QtCore import qInstallMessageHandler
    old = qInstallMessageHandler(lambda kind, ctx, msg: said.append(msg))
    try:
        w = QWidget()
        w.setStyleSheet(sheet)
        w.ensurePolished()
    finally:
        qInstallMessageHandler(old)
    assert not [m for m in said if "parse" in m.lower()]


def test_removing_an_own_tab_leaves_no_dead_buttons(win, qapp):
    import ribbon_custom
    keys = [k for k in ("bold", "copy", "paste") if k in win.actions]
    ribbon_custom.apply(win, {"qat": [], "hidden": [], "tabs": [{"title": "Mine", "groups": [{"title": "G", "items": keys}]}]})
    ribbon_custom.apply(win, ribbon_custom.default())
    qapp.processEvents()
    qapp.sendPostedEvents(None, 52)                                # (deleteLater of the tab)
    for k in keys:
        win.actions[k].setEnabled(not win.actions[k].isEnabled())
        win.actions[k].setEnabled(not win.actions[k].isEnabled())


# ------------------------------------------------------------------ the user's own ribbon
@pytest.fixture
def dialog(win, monkeypatch):
    import ribbon_custom
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("New", True)))
    dlg = ribbon_custom.CustomizeDialog(win)
    dlg.cfg = {"qat": ["save"], "hidden": [], "tabs": [{"title": "T", "groups": [{"title": "G1", "items": []}, {"title": "G2", "items": []}]}]}
    dlg._fill_tree()
    yield dlg
    dlg.close()


def _choose(dlg, *keys):
    dlg.cmds.clearSelection()
    for i in range(dlg.cmds.count()):
        if dlg.cmds.item(i).data(dlg.ROLE) in keys:
            dlg.cmds.item(i).setSelected(True)


def test_commands_go_to_the_marked_group_and_it_stays_marked(dialog):
    d = dialog
    d._fill_tree([1, 0])
    for k in ("copy", "paste", "cut"):
        _choose(d, k)
        d.add()
    g1, g2 = d.cfg["tabs"][0]["groups"]
    assert g1["items"] == ["copy", "paste", "cut"] and g2["items"] == []
    d._fill_tree([1, 0, 2])
    d.move(-1)
    d.move(-1)
    assert g1["items"] == ["cut", "copy", "paste"]
    d.remove()
    assert g1["items"] == ["copy", "paste"]


def test_new_group_next_to_a_quick_access_command(dialog):
    dialog._fill_tree([0, 0])
    dialog.new_group()                                              # (no groups there: nothing happens)
    assert len(dialog.cfg["tabs"][0]["groups"]) == 2
    dialog._fill_tree([1, 1])
    dialog.new_group()
    dialog.rename()
    assert [g["title"] for g in dialog.cfg["tabs"][0]["groups"]] == ["G1", "G2", "New"]


@pytest.mark.parametrize("text", ["", "no json", "[]", '{"tabs": 5}', '{"tabs": [1, {"groups": [2, {"items": null}]}], "qat": "x", "hidden": null}'])
def test_a_damaged_ribbon_setting_does_no_harm(text, tmp_path):
    import ribbon_custom
    s = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    s.setValue(ribbon_custom.KEY, text)
    cfg = ribbon_custom.load(s)
    assert isinstance(cfg["qat"], list) and isinstance(cfg["hidden"], list) and isinstance(cfg["tabs"], list)
    json.dumps(cfg)


# ------------------------------------------------------------------ messages
def test_messages_have_no_technical_names():
    from app import error_text
    from dbsource import DbError
    assert error_text(ValueError("Type the wanted result first.")) == "Type the wanted result first."
    assert error_text(DbError("No such server")) == "No such server"
    assert error_text(KeyError("x")) == "KeyError: 'x'"
    odbc = Exception("08001", "[08001] [Microsoft][ODBC Driver 17 for SQL Server]Login timeout expired (0) (SQLDriverConnect); [08001] [Microsoft]More")
    assert error_text(odbc) == "Login timeout expired"
