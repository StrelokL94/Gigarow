import os
import time

import polars as pl

import project
from engine import Document
from test_gui import qapp, win  # noqa: F401
from test_refresh_keeps import _open, _wait


def _csv(tmp_path, n=2000):
    p = tmp_path / "src.csv"
    pl.DataFrame({"city": [f"c{i % 7}" for i in range(n)], "n": list(range(n)), "x": [i * 2 for i in range(n)]}).write_csv(p)
    return p


def test_light_project_is_small_and_replays_the_steps(win, qapp, tmp_path):
    p = _csv(tmp_path)
    s = _open(win, qapp, p)
    s.doc.rename_column("n", "Amount")
    s.doc.add_formula_column("dbl", "=[Amount]*2")
    s.doc.set_sort([("Amount", True)])
    s.doc.move_column("x", 0)
    full, light = str(tmp_path / "full.gigarow"), str(tmp_path / "light.gigarow")
    project.save(full, [(s.doc, project.sheet_state(s))])
    project.save(light, [(s.doc, project.sheet_state(s))], light=True)
    assert os.path.getsize(light) < os.path.getsize(full) / 3
    (doc, _), = project.load(light)
    assert doc.columns == ["x", "city", "Amount", "dbl"], doc.columns
    assert doc.sort_spec == [("Amount", True)]
    assert doc.cell_value(5, "Amount") == 5 and doc.cell_value(5, "dbl") == 10
    assert doc.query["path"] == str(p)


def test_edited_sheet_is_embedded_not_linked(win, qapp, tmp_path):
    p = _csv(tmp_path)
    s = _open(win, qapp, p)
    s.doc.set_cell(0, "city", "EDITED")
    out = str(tmp_path / "e.gigarow")
    project.save(out, [(s.doc, project.sheet_state(s))], light=True)
    (doc, _), = project.load(out)
    assert doc.cell_value(0, "city") == "EDITED", "a hand-edited sheet keeps its data inside the project"


def test_light_project_with_missing_source_says_so(win, qapp, tmp_path):
    p = _csv(tmp_path)
    s = _open(win, qapp, p)
    out = str(tmp_path / "m.gigarow")
    project.save(out, [(s.doc, project.sheet_state(s))], light=True)
    os.remove(p)
    try:
        project.load(out)
    except ValueError as e:
        assert "was not found" in str(e)
    else:
        raise AssertionError("expected an error")


def test_large_sheet_light_project_roundtrip_through_the_window(win, qapp, tmp_path):
    p = _csv(tmp_path)
    win.open_file(str(p), large=True)
    for _ in range(100):
        _wait(qapp, 2)
        if win.sheet() is not None and win.sheet().doc.n_rows:
            break
    s = win.sheet()
    assert s.doc.large
    s.doc.rename_column("n", "Amount")
    win.settings.setValue("project_light", "true")
    out = str(tmp_path / "L.gigarow")
    win.save_project(out)
    _wait(qapp, 60)
    assert os.path.getsize(out) < 20_000, "a link + steps only"
    while win.tabs.count():
        win.tabs.removeTab(0)
    win.open_project(out)
    _wait(qapp, 80)
    d = win.sheet().doc
    assert d.large and d.columns == ["city", "Amount", "x"] and d.n_rows == 2000
    assert d.project_path == out
    win.settings.setValue("project_light", "false")
