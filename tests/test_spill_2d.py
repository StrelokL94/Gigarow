import polars as pl
import pytest

from engine import Document, LoadOptions
from formula import FormulaError


def _doc(extra=6, n=10):
    data = {"a": ["x", "y", "X", "z"] + [None] * (n - 4), "b": [1, 2, 1, 3] + [None] * (n - 4)}
    for i in range(extra):
        data[f"e{i}"] = [None] * n
    return Document(pl.DataFrame(data), title="t")


def _col(d, c, k=None):
    v = d.base.get_column(c).to_list()
    return v[:k] if k else v


def test_unique_two_columns_spills_right_and_clears():
    d = _doc()
    d.set_cells([(0, "e0", "=UNIQUE(A1:B4)")])
    assert _col(d, "e0", 4) == ["x", "y", "z", None]
    assert _col(d, "e1", 4) == [1, 2, 3, None]
    assert d.formula_at(0, "e1") == "=UNIQUE(A1:B4)"
    d.set_cells([(0, "e0", "")])
    assert _col(d, "e1", 4) == [None] * 4 and not d.regions and not d.formulas


def test_recalc_when_the_source_changes():
    d = _doc()
    d.set_cells([(0, "e0", "=UNIQUE(A:B)")])
    d.set_cells([(1, "a", "w")])
    d.commit()
    assert _col(d, "e0", 4) == ["x", "w", "z", None]
    assert _col(d, "e1", 3) == [1, 2, 3]


@pytest.mark.parametrize("f,cols", [
    ("=TRANSPOSE(B1:B4)", {"e0": [1], "e1": [2], "e2": [1], "e3": [3]}),
    ("=CHOOSECOLS(A1:B4,2,1)", {"e0": [1, 2, 1, 3], "e1": ["x", "y", "X", "z"]}),
    ("=CHOOSECOLS(A1:B4,-1)", {"e0": [1, 2, 1, 3]}),
    ("=CHOOSEROWS(A1:B4,2,-1)", {"e0": ["y", "z"], "e1": [2, 3]}),
    ("=HSTACK(B1:B2,A1:A3)", {"e0": [1, 2, None], "e1": ["x", "y", "X"]}),
    ("=VSTACK(B1:B2,B3:B4)", {"e0": [1, 2, 1, 3]}),
    ("=SORT(A1:B4,2,-1)", {"e0": ["z", "y", "x", "X"], "e1": [3, 2, 1, 1]}),
    ("=FILTER(A1:B4,B1:B4>1)", {"e0": ["y", "z"], "e1": [2, 3]}),
    ("=SORTBY(A1:B4,B1:B4,-1)", {"e0": ["z", "y", "x", "X"], "e1": [3, 2, 1, 1]}),
    ("=TAKE(A1:B4,2,-1)", {"e0": [1, 2]}),
    ("=DROP(A1:B4,3)", {"e0": ["z"], "e1": [3]}),
    ("=SEQUENCE(2,3)", {"e0": [1, 4], "e1": [2, 5], "e2": [3, 6]}),
    ("=UNIQUE(A1:B4,FALSE,TRUE)", {"e0": ["y", "z"], "e1": [2, 3]}),
])
def test_2d_functions(f, cols):
    d = _doc()
    d.set_cells([(0, "e0", f)])
    for c, want in cols.items():
        assert _col(d, c, len(want)) == want, (f, c)
    nxt = f"e{len(cols)}"
    assert d.formula_at(0, nxt) is None


def test_single_column_lists_still_work():
    d = _doc()
    d.set_cells([(0, "e0", "=UNIQUE(A:A)"), (0, "e1", "=SORT(B1:B4)")])
    assert _col(d, "e0", 4) == ["x", "y", "z", None] and _col(d, "e1", 4) == [1, 1, 2, 3]


def test_spill_errors():
    d = _doc(extra=2)
    with pytest.raises(FormulaError, match="SPILL"):
        d.set_cells([(0, "e1", "=UNIQUE(A1:B4)")])            # no room to the right
    d = _doc()
    d.set_cells([(0, "e1", "busy")])
    with pytest.raises(FormulaError, match="SPILL"):
        d.set_cells([(0, "e0", "=UNIQUE(A1:B4)")])
    with pytest.raises(FormulaError, match="limit"):
        Document(pl.DataFrame({"a": list(range(2000)), "b": [None] * 2000}), title="x") \
            .set_cells([(0, "b", "=TRANSPOSE(A:A)")])


def test_retyping_the_same_formula_is_allowed():
    d = _doc()
    d.set_cells([(0, "e0", "=UNIQUE(A1:B4)")])
    d.set_cells([(0, "e0", "=UNIQUE(A1:B4)")])
    assert _col(d, "e1", 3) == [1, 2, 3]
    d.undo()
    d.undo()
    assert _col(d, "e1", 3) == [None] * 3


def test_large_document(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    n = 3000
    pl.DataFrame({"a": [f"k{i % 7}" for i in range(n)], "b": [i % 7 for i in range(n)], "c": [""] * n,
                  "d": [""] * n, "e": [""] * n}).write_csv(tmp_path / "big.csv")
    d = DiskDocument.open(str(tmp_path / "big.csv"), LoadOptions())
    d.set_cells([(0, "c", "=SORT(UNIQUE(A:B),2,-1)")])
    d.commit()
    vals_c = d.values_at("c", pl.Series(range(8), dtype=pl.UInt32)).to_list()
    vals_d = d.values_at("d", pl.Series(range(8), dtype=pl.UInt32)).to_list()
    assert vals_c[:7] == [f"k{i}" for i in range(6, -1, -1)]
    assert [str(x) for x in vals_d[:7]] == [str(i) for i in range(6, -1, -1)]
    assert d.formula_at(0, "d") == "=SORT(UNIQUE(A:B),2,-1)"
    d.close()


def test_large_document_clear_and_other_sheet(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    import formula
    from largefile import DiskDocument
    n = 500
    pl.DataFrame({"a": [f"k{i % 3}" for i in range(n)], "b": [i % 3 for i in range(n)], "c": [""] * n,
                  "d": [""] * n}).write_csv(tmp_path / "big.csv")
    d = DiskDocument.open(str(tmp_path / "big.csv"), LoadOptions())
    d.set_cells([(0, "c", "=UNIQUE(A:B)")])
    d.commit()
    d.set_cells([(0, "c", "")])
    d.commit()
    got = d.values_at("d", pl.Series(range(3), dtype=pl.UInt32)).to_list()
    assert all(v in (None, "") for v in got) and d.formula_at(0, "d") is None
    other = _doc()
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda name: d if name.lower() == "big" else None)
    other.set_cells([(0, "e0", "=UNIQUE('big'!A:B)")])
    assert _col(other, "e0", 3) == ["k0", "k1", "k2"] and [str(x) for x in _col(other, "e1", 3)] == ["0", "1", "2"]
    d.close()
