import polars as pl

import largefile


def _doc(tmp_path, n=20000):
    p = tmp_path / "f.csv"
    pl.DataFrame({"id": [f"k{i}" for i in range(n)], "v": list(range(n))}).write_csv(p)
    return largefile.DiskDocument.open(str(p))


def test_aggregate_formula_column_is_calculated_once_and_follows_edits(tmp_path):
    d = _doc(tmp_path)
    d.add_formula_column("tot", "=SUM(v)")
    total = sum(range(20000))
    assert d._source(overlay=False).slice(5, 1).collect()["tot"].item() == total
    assert d.steps == [], "the values are stored, not recomputed for every screen"
    d.put_values("v", pl.Series([0], dtype=pl.UInt32), pl.Series([1000]))      # edit row 0 : 0 -> 1000
    d.commit()
    assert d._source(overlay=False).slice(7, 1).collect()["tot"].item() == total + 1000


def test_row_wise_formula_column_stays_lazy(tmp_path):
    d = _doc(tmp_path)
    d.add_formula_column("dbl", "=[v]*2")
    assert len(d.steps) == 1
    assert d._source(overlay=False).slice(3, 1).collect()["dbl"].item() == 6


def test_lookup_formula_column_across_large_sheets(tmp_path):
    import formula
    d = _doc(tmp_path)
    other = _doc(tmp_path)
    other.title = "Other"
    old = formula.SHEET_LOOKUP
    formula.SHEET_LOOKUP = lambda nm: other if nm.lower() == "other" else None
    try:
        d.add_formula_column("x", "=XLOOKUP([id],Other!A:A,Other!B:B)")
        got = d._source(overlay=False).slice(100, 3).collect()["x"].to_list()
    finally:
        formula.SHEET_LOOKUP = old
    assert got == [100, 101, 102]
