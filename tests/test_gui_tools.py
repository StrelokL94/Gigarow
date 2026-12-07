"""GUI-level checks of the newer tools (offscreen)."""
import os
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from test_gui import _wait, qapp, win  # noqa: F401,E402


def _doc():
    from engine import Document
    return Document(pl.DataFrame({"id": [1, 2, 3, 4], "city": [" Madrid", "madrid", "Paris", None],
                                  "n": [5.0, 7.0, 1.0, 9.0]}), title="t")


def test_cf_freeze_hide_pdf(win, qapp, tmp_path):
    s = win.add_doc(_doc())
    g = s.grid
    g.set_selection((0, 2))
    win.cf_quick({"type": "bars", "colors": ["#638ec6"]})
    t = time.time()
    while g._cf is None and time.time() - t < 10:
        qapp.processEvents()
    g.viewport().repaint()
    assert g._page_styles(g.page())[(0, 2)]["bar"][0] == pytest.approx(0.5)
    win.freeze(1)
    g.set_selection((0, 1))
    win.hide_columns()
    assert "city" in g.hidden and g.col_width(1) == 0
    g.viewport().repaint()
    win.unhide_columns()
    assert not g.hidden
    from extras import export_pdf
    n = export_pdf(str(tmp_path / "x.pdf"), s.doc, g)
    assert n >= 1 and os.path.getsize(tmp_path / "x.pdf") > 1000


def test_clean_compare_sql_pivot(win, qapp):
    s = win.add_doc(_doc())
    s.grid.set_selection((0, 1))
    win.clean("trim")
    _wait(win, qapp)
    win.clean("proper")
    _wait(win, qapp)
    assert s.doc.base["city"].to_list()[:2] == ["Madrid", "Madrid"]
    import analysis
    s2 = win.add_doc(_doc())
    df = analysis.compare(s.doc, s2.doc, ["id"])
    assert set(df["Status"].to_list()) == {"Changed"}
    r = analysis.run_sql("SELECT COUNT(*) AS n FROM t", {"t": s.doc})
    assert r["n"][0] == 4
    sh = win._new_sheet_from(analysis.pivot(s.doc, ["city"], [], [("n", "Sum")]), "p")
    assert sh.doc.n_rows == 4      # Madrid, Paris, (blank), Grand total


def test_project_save_and_open(win, qapp, tmp_path):
    s = win.add_doc(_doc())
    s.grid.colw["n"] = 222
    s.doc.cond_formats = [{"col": "n", "type": "gt", "a": "4", "style": {"bg": "#ffc7ce"}}]
    p = str(tmp_path / "w.gigarow")
    win.save_project(p)
    _wait(win, qapp)
    assert s.doc.project_path == p and not s.doc.dirty
    n = win.tabs.count()
    win.open_project(p)
    _wait(win, qapp)
    sh = win.tabs.widget(win.tabs.count() - 1)
    assert win.tabs.count() > n and sh.grid.colw["n"] == 222 and sh.doc.cond_formats[0]["type"] == "gt"


def test_shortcuts_and_tour(win, qapp):
    from extras import ShortcutsDialog, TourDialog
    d = ShortcutsDialog(win)
    assert d.table.rowCount() > 50
    from PySide6.QtGui import QKeySequence
    d.edits["sql"].setKeySequence(QKeySequence("Ctrl+Alt+K"))
    d.save()
    assert win.actions["sql"].shortcut().toString() == "Ctrl+Alt+K"
    win.settings.remove("shortcuts")
    win.apply_custom_shortcuts()
    t = TourDialog(win)
    for _ in range(10):
        t.go(1)
    assert t.result() == 1
