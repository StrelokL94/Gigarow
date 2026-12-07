import polars as pl

import project
from engine import Document


def test_roundtrip_memory(tmp_path):
    d = Document(pl.DataFrame({"A": [1.0, 2.0, 3.0], "B": [10.0, 20.0, 30.0], "C": pl.Series([None] * 3, dtype=pl.Float64)}),
                 title="t")
    d.set_cells([(0, "C", "=A1+B1")])
    d.add_formula_column("D", "=[A]*2")
    d.set_sort([("A", True)])
    d.col_filters = {}
    state = {"widths": {"A": 80}, "formats": {"B": {"kind": "number", "dec": 1}}, "cond": [{"col": "A"}]}
    p = tmp_path / "x.gigarow"
    project.save(str(p), [(d, state)])
    (d2, st2), = project.load(str(p))
    assert d2.columns == ["A", "B", "C", "D"] and d2.formulas == {"D": "=[A]*2"}
    assert d2.formula_at(0, "C") == "=A1+B1" and d2.sort_spec == [("A", True)]
    assert st2["widths"] == {"A": 80} and d2.col_formats["B"]["dec"] == 1 and not d2.dirty
    d2.clear_view()
    d2.set_cells([(0, "A", "100")])
    d2.commit()
    assert d2.base["C"][0] == 110.0 and d2.base["D"][0] == 200.0      # formulas live again


def test_roundtrip_large(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    src = tmp_path / "s.csv"
    pl.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]}).write_csv(src)
    d = DiskDocument.open(str(src))
    try:
        d.add_formula_column("c", "=[a]*10")
        d.set_filter("=[a]>1")
        p = tmp_path / "y.gigarow"
        project.save(str(p), [(d, {})])
    finally:
        d.close()
    (d2, _), = project.load(str(p))
    try:
        assert d2.large and d2.n_rows == 2 and d2.formulas == {"c": "=[a]*10"}
        assert d2.get_block(0, 2)[0][0] == ["2", "y", "20"]
    finally:
        d2.close()
