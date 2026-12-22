"""Cut and paste, exact copies, hidden rows and replace-all in the window (Qt 'offscreen' platform)."""
import os
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

INT = pl.Int64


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


def _sheet(w, data, **types):
    from engine import Document
    return w.add_doc(Document(pl.DataFrame(data, schema_overrides=types)))


def _wait(w, qapp):
    t = time.time()
    while w._busy and time.time() - t < 60:
        qapp.processEvents()
    qapp.processEvents()


def _vals(d, c):
    d.commit()
    return d.base[c].to_list()


def test_cut_and_paste_onto_itself_moves_the_cells_in_one_undo_step(win, qapp):
    s = _sheet(win, {"A": [1, 2, 3, 4, 5, 6]})
    s.grid.set_selection((0, 0), (3, 0))
    win.cut()
    s.grid.set_selection((1, 0))
    win.paste()
    _wait(win, qapp)
    assert _vals(s.doc, "A") == [None, 1, 2, 3, 4, 6]
    win.undo()
    _wait(win, qapp)
    assert _vals(s.doc, "A") == [1, 2, 3, 4, 5, 6]


def test_cut_formula_keeps_its_references(win, qapp):
    s = _sheet(win, {"A": [1, 2, 3], "B": [None] * 3, "C": [None] * 3}, B=INT, C=INT)
    s.doc.set_cell(0, "B", "=SUM(A1:A3)")
    win.after_change(s)
    s.grid.set_selection((0, 1))
    win.cut()
    s.grid.set_selection((1, 2))
    win.paste()
    _wait(win, qapp)
    assert s.doc.formula_at(1, "C") == "=SUM(A1:A3)"
    assert _vals(s.doc, "B") == [None] * 3 and _vals(s.doc, "C") == [None, 6, None]


def test_copy_and_paste_keeps_every_digit(win, qapp):
    s = _sheet(win, {"A": [123456789.123456, 1 / 3], "B": [None, None]}, B=pl.Float64)
    s.grid.set_selection((0, 0), (1, 0))
    win.copy()
    s.grid.set_selection((0, 1))
    win.paste()
    _wait(win, qapp)
    assert _vals(s.doc, "B") == [123456789.123456, 1 / 3]


def test_hidden_row_stays_hidden_when_rows_above_are_deleted(win, qapp, tmp_path):
    import project
    s = _sheet(win, {"A": [1, 2, 3, 4, 5, 6]})

    def shown():
        return [r[0] for r in s.doc.get_block(0, 9)[0]]
    s.grid.set_selection((3, 0))
    win.hide_rows()
    _wait(win, qapp)
    s.grid.set_selection((0, 0), (0, 0), mode="rows")
    win.delete_rows()
    _wait(win, qapp)
    assert shown() == ["2", "3", "5", "6"]
    win.undo()
    _wait(win, qapp)
    assert shown() == ["1", "2", "3", "5", "6"]

    p = str(tmp_path / "x.gigarow")                             # saved, opened again: the rows can be shown again
    project.save(p, [(s.doc, project.sheet_state(s))])
    d = project.load(p)[0][0]
    win.add_doc(d)
    assert d.n_rows == 5
    win.unhide_all_rows()
    _wait(win, qapp)
    assert d.n_rows == 6


def test_replace_all_in_a_filtered_sheet_says_what_it_did(win, qapp):
    import app as A
    s = _sheet(win, {"k": ["a", "b"], "t": ["foo", "foo"]})
    s.doc.set_filter('=[k]="a"')
    dlg = A.FindDialog(win)
    dlg.find.setText("foo")
    dlg.repl.setText("bar")
    dlg.replace_all()
    _wait(win, qapp)
    assert "1" in dlg.status.text() and "filter" in dlg.status.text()
    assert _vals(s.doc, "t") == ["bar", "foo"]
