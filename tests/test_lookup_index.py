import time

import polars as pl

import formula
import lookupindex
from engine import Document


def _setup(monkeypatch, n=200_000):
    other = Document(pl.DataFrame({"id": [f"K{i}" for i in range(n)], "val": list(range(n))}), title="other")
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda name: other if name.lower() == "other" else None)
    here = Document(pl.DataFrame({"k": ["K5", "k7", "K9", "nope"], "r": pl.Series([None] * 4, dtype=pl.Int64)}),
                    title="here")
    return other, here


def test_index_is_reused_and_follows_changes(monkeypatch):
    lookupindex.clear()
    other, here = _setup(monkeypatch)
    f = "=XLOOKUP(A1,'other'!A:A,'other'!B:B)"
    here.set_cells([(0, "r", f)])
    b0 = lookupindex.STATS["builds"]
    here.set_cells([(1, "r", f.replace("A1", "A2")), (2, "r", f.replace("A1", "A3"))])
    assert lookupindex.STATS["builds"] == b0                     # same table: no new index
    assert here.base["r"].to_list()[:3] == [5, 7, 9]
    other.set_cells([(7, "val", "700")])                          # the other sheet changes: index rebuilt
    other.commit()
    here.set_cells([(1, "r", f.replace("A1", "A2"))])
    assert here.base["r"][1] == 700
    other.undo()
    other.set_cells([(7, "val", "-1")])                           # same version number, different data
    other.commit()
    here.set_cells([(1, "r", f.replace("A1", "A2"))])
    assert here.base["r"][1] == -1


def test_match_and_same_sheet(monkeypatch):
    lookupindex.clear()
    other, here = _setup(monkeypatch, 1000)
    here.set_cells([(0, "r", "=MATCH(\"K9\",'other'!A:A,0)"), (1, "r", "=XMATCH(\"K3\",'other'!A:A)")])
    assert here.base["r"].to_list()[:2] == [10, 4]
    d = Document(pl.DataFrame({"a": ["x", "y"], "b": [1, 2], "c": pl.Series([None, None], dtype=pl.Int64)}), title="s")
    d.set_cells([(0, "c", "=XLOOKUP(\"y\",A:A,B:B)")])
    d.set_cells([(1, "b", "5")])
    d.commit()
    d.set_cells([(0, "c", "=XLOOKUP(\"y\",A:A,B:B)")])
    assert d.base["c"][0] == 5


def test_many_lookups_are_fast(monkeypatch):
    lookupindex.clear()
    other, here = _setup(monkeypatch, 2_000_000)
    f = "=XLOOKUP(A{r},'other'!A:A,'other'!B:B)"
    t = time.time()
    here.set_cells([(0, "r", f.format(r=1))])
    first = time.time() - t
    t = time.time()
    for i in range(1, 4):
        here.set_cells([(i, "r", f.format(r=i + 1))])
    rest = (time.time() - t) / 3
    assert here.base["r"].to_list()[:3] == [5, 7, 9]
    assert rest < max(first / 3, 0.05), (first, rest)


def test_large_file_single_cell_lookups(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from engine import LoadOptions
    from largefile import DiskDocument
    lookupindex.clear()
    n = 300_000
    pl.DataFrame({"id": [f"K{i}" for i in range(n)], "val": list(range(n))}).write_csv(tmp_path / "o.csv")
    other = DiskDocument.open(str(tmp_path / "o.csv"), LoadOptions())
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda name: other if name.lower() == "o" else None)
    pl.DataFrame({"k": [f"K{i * 7}" for i in range(n)], "r": [""] * n}).write_csv(tmp_path / "h.csv")
    here = DiskDocument.open(str(tmp_path / "h.csv"), LoadOptions())
    for i in range(6):
        here.set_cells([(i, "r", f"=XLOOKUP(A{i + 1},'o'!A:A,'o'!B:B)")])
    here.set_cells([(10, "k", "K99")])        # an edit: the formulas are written into the file with F9 / save
    here.commit()
    got = here.values_at("r", pl.Series(range(6), dtype=pl.UInt32)).to_list()
    assert [int(x) for x in got] == [i * 7 for i in range(6)]
    assert here.formula_at(3, "r") == "=XLOOKUP(A4,'o'!A:A,'o'!B:B)"
    here.close()
    other.close()
