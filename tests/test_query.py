import os

import polars as pl
import pytest

import query
import recipes
from test_gui import qapp, win  # noqa: F401
from engine import Document


@pytest.fixture
def sheets(monkeypatch):
    open_ = {}
    monkeypatch.setattr(query, "SHEET_LOOKUP", lambda t: open_.get(t))
    monkeypatch.setattr(query, "PARAMS", {})
    return open_


def test_parameters_fill_sources(tmp_path, sheets):
    (tmp_path / "2026").mkdir()
    pl.DataFrame({"a": [1, 2]}).write_csv(tmp_path / "2026" / "x.csv")
    query.PARAMS.update({"Folder": str(tmp_path), "Year": "2026"})
    spec = {"kind": "csv", "path": "{Folder}/{Year}/x.csv", "opts": {}}
    assert query.params_used(spec) == {"Folder", "Year"}
    d = query.load_source(spec)
    assert d.base["a"].to_list() == [1, 2] and d.query["path"] == "{Folder}/{Year}/x.csv"
    assert query.resolve({"q": "{Nope} {Year}"})["q"] == "{Nope} 2026"


def test_sheet_reference_append_and_merge_steps(tmp_path, sheets):
    a = Document(pl.DataFrame({"id": [1, 2, 3], "v": [10, 20, 30]}), title="A")
    b = Document(pl.DataFrame({"id": [4], "v": [40], "w": ["x"]}), title="B")
    names = Document(pl.DataFrame({"id": [1, 3], "name": ["one", "three"]}), title="Names")
    sheets.update(A=a, B=b, Names=names)
    a.set_filter("=[v]>10")                      # a reference sees what the sheet shows
    ref = query.load_source({"kind": "sheet", "sheet": "A"}, title="Ref")
    assert ref.base["id"].to_list() == [2, 3] and ref.title == "Ref"
    app = query.load_source({"kind": "append", "sheets": ["A", "B"]})
    assert app.base["id"].to_list() == [2, 3, 4] and app.columns == ["id", "v", "w"]
    app.join_sheet("Names", "id", "id", "left")
    assert app.base["name"].to_list() == [None, "three", None]
    assert app.recipe[-1]["op"] == "join_sheet" and recipes.describe(app.recipe[-1]).startswith("Merge with sheet")
    assert query.depends_on(app) == {"A", "B", "Names"}
    order = query.refresh_order([app, a, names, b])
    assert order.index(a) < order.index(app) and order.index(names) < order.index(app)
    # refresh after the source sheet changed
    a.set_filter("")
    new, skipped, rep = query.rebuild(app, app.recipe, list(app.columns))
    assert not skipped and new.base["id"].to_list() == [1, 2, 3, 4] and new.base["name"].to_list()[0] == "one"
    assert rep["rows_before"] == 3 and rep["rows_after"] == 4
    assert "Rows: 3 → 4 (+1)" in query.report_text(rep)


def test_rebuild_large_and_change_report(tmp_path, sheets, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    from engine import LoadOptions
    p = tmp_path / "s.csv"
    pl.DataFrame({"k": ["a", "b", "b", "x1"], "n": ["1", "2", "2", "oops"]}).write_csv(p)
    d = DiskDocument.open(str(p), LoadOptions())
    d.query = {"kind": "csv", "path": str(p), "opts": {}}
    d.remove_duplicates(None)
    d.cast_column("n", "Integer")
    assert d.error_rows[-1]["count"] == 1 and d.error_rows[-1]["rows"]["n"].to_list() == ["oops"]
    pl.DataFrame({"k": ["a", "b", "z", "y"], "n": ["1", "2", "3", "bad"], "m": [1, 2, 3, 4]}).write_csv(p)
    new, skipped, rep = query.rebuild(d, d.recipe, list(d.columns))
    assert new.large and new.total_rows == 4 and rep["new_columns"] == ["m"] and not skipped
    assert rep["errors"][0]["count"] == 1
    text = query.report_text(rep)
    assert "New columns: m" in text and "could not be converted" in text
    new.close()
    d.close()


def test_preview_of_steps(tmp_path, sheets):
    p = tmp_path / "p.csv"
    pl.DataFrame({"a": list(range(1000)), "b": ["x"] * 1000}).write_csv(p)
    spec = {"kind": "csv", "path": str(p), "opts": {}}
    steps = [{"op": "delete_columns", "args": [["b"]], "kwargs": {}},
             {"op": "add_formula_column", "args": ["c", "=[a]*2"], "kwargs": {}},
             {"op": "rename_column", "args": ["zz", "y"], "kwargs": {}}]
    doc, skipped = query.preview(spec, steps[:2], n=50)
    assert doc.n_rows == 50 and doc.columns == ["a", "c"] and doc.base["c"][3] == 6
    _, skipped = query.preview(spec, steps, n=10)
    assert len(skipped) == 1 and skipped[0][0] == 3


def test_folder_large_is_single_pass_and_owned(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    f = tmp_path / "f"
    f.mkdir()
    for i in range(3):
        pl.DataFrame({"a": [i] * 5}).write_csv(f / f"p{i}.csv")
    d = query.load_source({"kind": "folder", "folder": str(f), "ftype": "csv", "add_name": True}, large=True)
    assert d.large and d.total_rows == 15 and d.columns[0] == "Source.Name"
    src = d.src_cache
    d.close()
    assert not os.path.exists(src)


def test_folder_refresh_reads_only_new_files(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    import largefile
    f = tmp_path / "f"
    f.mkdir()
    for i in range(3):
        pl.DataFrame({"a": [i] * 5}).write_csv(f / f"p{i}.csv")
    spec = {"kind": "folder", "folder": str(f), "ftype": "csv", "add_name": True}
    d = query.load_source(spec, large=True)
    read = []
    real = largefile._convert_to_cache

    def spy(path, opts=None):
        out, info = real(path, opts)
        if not info.get("_cached"):
            read.append(os.path.basename(path))
        return out, info
    monkeypatch.setattr(largefile, "_convert_to_cache", spy)
    pl.DataFrame({"a": [9] * 5}).write_csv(f / "p3.csv")
    new, skipped, rep = query.rebuild(d, [], list(d.columns))
    assert read == ["p3.csv"] and new.total_rows == 20 and rep["rows_after"] - rep["rows_before"] == 5
    new.close()
    d.close()


def test_auto_refresh_on_file_change(tmp_path, qapp, win, monkeypatch):
    import time
    p = tmp_path / "w.csv"
    pl.DataFrame({"a": [1]}).write_csv(p)
    win.open_file(str(p))
    t = time.time()
    while (win._busy or win.sheet() is None) and time.time() - t < 10:
        qapp.processEvents()
    s = win.sheet()
    s.doc.auto_refresh = {"on_change": True, "minutes": 0}
    win.auto_refresh.update()
    assert os.path.abspath(str(p)) in win.auto_refresh.watcher.files()
    pl.DataFrame({"a": [1, 2, 3]}).write_csv(p)
    win.auto_refresh._changed(str(p))
    win.auto_refresh.pending[os.path.abspath(str(p))] -= 10        # the file stopped changing
    win.auto_refresh._tick()
    t = time.time()
    while time.time() - t < 10 and win.sheet().doc.n_rows != 3:
        qapp.processEvents()
        time.sleep(0.02)
    assert win.sheet().doc.n_rows == 3 and win.sheet().doc.auto_refresh["on_change"]
