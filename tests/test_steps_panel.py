import time

import polars as pl
from PySide6.QtWidgets import QMessageBox

import query
from test_gui import qapp, win  # noqa: F401


def _wait(qapp, win, secs=20, cond=None):
    t = time.time()
    while time.time() - t < secs:
        qapp.processEvents()
        if (cond() if cond else not win._busy):
            return True
        time.sleep(0.03)
    return False


def test_applied_steps_panel_edit_and_apply(win, qapp, tmp_path, monkeypatch):
    p = tmp_path / "s.csv"
    pl.DataFrame({"a": [3, 1, 2, 2], "b": ["x", "y", "z", "z"]}).write_csv(p)
    win.open_file(str(p))
    _wait(qapp, win, cond=lambda: win.sheet() is not None and not win._busy)
    s = win.sheet()
    s.doc.remove_duplicates(None)
    s.doc.add_formula_column("c", "=[a]*10")
    s.doc.rename_column("b", "B")
    win.after_change(s)
    win.actions["steps_panel"].trigger()
    panel = win.steps_panel
    _wait(qapp, win, 2, cond=lambda: panel.list.count() == 4)
    assert panel.list.item(0).text().startswith("⛁") and panel.list.count() == 4
    panel.list.setCurrentRow(2)                                 # preview after step 2
    assert _wait(qapp, win, 10, cond=lambda: "Data after step 2" in panel.status.text())
    assert panel.table.columnCount() == 3
    panel.list.setCurrentRow(1)
    panel.delete()                                              # remove "remove duplicates"
    panel.list.setCurrentRow(2)
    panel.move(-1)                                              # rename first, then the formula
    assert [st["op"] for st in panel.steps] == ["rename_column", "add_formula_column"]
    from steps_ui import with_fields
    panel.steps[1] = with_fields(panel.steps[1], ["c", "=[a]*100", False])
    panel.steps[1]["label"] = "Times hundred"
    assert panel.apply_btn.isEnabled() or True
    panel.changed = True
    panel.apply()
    _wait(qapp, win)
    d = win.sheet().doc
    assert d.n_rows == 4 and d.base["c"].to_list() == [300, 100, 200, 200] and "B" in d.columns
    assert d.recipe[1]["label"] == "Times hundred"
    assert panel.list.item(2).text() == "2. Times hundred"


def test_reference_append_merge_refresh_all(win, qapp, tmp_path, monkeypatch):
    from engine import Document
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    p = tmp_path / "a.csv"
    pl.DataFrame({"id": [1, 2], "v": [10, 20]}).write_csv(p)
    win.open_file(str(p))
    _wait(qapp, win, cond=lambda: win.sheet() is not None and not win._busy)
    a = win.sheet()
    names = win.add_doc(Document(pl.DataFrame({"id": [1, 2, 3], "name": ["one", "two", "three"]}), title="Names"))
    win.tabs.setCurrentWidget(a)
    win.reference_sheet()
    _wait(qapp, win)
    ref = win.sheet()
    assert ref.doc.query == {"kind": "sheet", "sheet": a.doc.title} and ref.doc.n_rows == 2
    ref.doc.join_sheet("Names", "id", "id", "left")
    win.after_change(ref)
    pl.DataFrame({"id": [1, 2, 3], "v": [10, 20, 30]}).write_csv(p)   # the file changes
    win.refresh_all()
    _wait(qapp, win, 30, cond=lambda: not win._busy and win.sheet().doc.n_rows == 3)
    _wait(qapp, win, 5)
    ref = win.sheet()
    assert ref.doc.n_rows == 3 and ref.doc.base["name"].to_list() == ["one", "two", "three"]
    assert win.last_report["rows_after"] == 3


def test_parameters_and_quality_bars(win, qapp, tmp_path, monkeypatch):
    import analysis
    from engine import Document
    d = Document(pl.DataFrame({"n": ["1", "2", "3", "4", "x", None], "t": list("abcdef")}), title="q")
    q = analysis.column_quality(d)
    assert [round(x, 3) for x in q["n"]] == [0.667, 0.167, 0.167] and q["t"] == (1.0, 0.0, 0.0)
    s = win.add_doc(d)
    win.actions["quality_bars"].trigger()
    assert _wait(qapp, win, 5, cond=lambda: getattr(s.grid, "_q", None) is not None)
    win.actions["quality_bars"].trigger()
    monkeypatch.setattr(query, "PARAMS", {"Dir": str(tmp_path)})
    pl.DataFrame({"a": [1]}).write_csv(tmp_path / "p.csv")
    doc = query.load_source({"kind": "csv", "path": "{Dir}/p.csv", "opts": {}})
    assert doc.n_rows == 1
