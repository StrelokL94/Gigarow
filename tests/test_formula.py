import datetime as dt

import polars as pl
import pytest

from engine import Document
from formula import FormulaError


@pytest.fixture
def doc():
    df = pl.DataFrame({
        "City": ["Madrid", "Sevilla", "Madrid", None],
        "Price": [10.0, 20.0, 30.5, 40.0],
        "Qty": [1, 2, 3, 4],
        "Date": [dt.date(2024, 1, 15), dt.date(2023, 6, 1), dt.date(2024, 12, 31), dt.date(2020, 2, 29)],
        "Text": ["1,5", "2", "x", "4"],
    })
    return Document(df)


def ev(doc, f):
    return doc.preview_formula(f, 10)[0]


@pytest.mark.parametrize("formula,expected", [
    ("=[Price]*[Qty]", [10.0, 40.0, 91.5, 160.0]),
    ("=Price*Qty", [10.0, 40.0, 91.5, 160.0]),
    ("=B*C", [10.0, 40.0, 91.5, 160.0]),
    ("=SUM(Price)", [100.5] * 4),
    ("=SUMA(B:B)", [100.5] * 4),
    ("=SUM(B2:B3)", [50.5] * 4),
    ("=B3", [30.5] * 4),
    ("=IF(Qty>2;\"big\";\"small\")", ["small", "small", "big", "big"]),
    ("=SI(Qty>2,1,0)", [0, 0, 1, 1]),
    ("=COUNTIF(City,\"madrid\")", [2] * 4),
    ("=COUNTIF(Price,\">=20\")", [3] * 4),
    ("=SUMIF(City,\"Madrid\",Price)", [40.5] * 4),
    ("=COUNTIFS(City,\"Mad*\",Qty,\">1\")", [1] * 4),
    ("=ROUND(Price/3,1)", [3.3, 6.7, 10.2, 13.3]),
    ("=LEFT(City,3)&\"-\"&Qty", ["Mad-1", "Sev-2", "Mad-3", "-4"]),
    ("=UPPER(City)", ["MADRID", "SEVILLA", "MADRID", None]),
    ("=YEAR(Date)", [2024, 2023, 2024, 2020]),
    ("=ROW()", [1, 2, 3, 4]),
    ("=MAX(Price,Qty*10)", [10.0, 20.0, 30.5, 40.0]),
    ("=ISBLANK(City)", [False, False, False, True]),
    ("=XLOOKUP(Qty+1,Qty,City,\"none\")", ["Sevilla", "Madrid", None, "none"]),
    ("=VLOOKUP(2,C:D,2)", [dt.date(2023, 6, 1)] * 4),
    ("=Text*2", [3.0, 4.0, None, 8.0]),
    ("=AND(Qty>1,Price<35)", [False, True, True, False]),
    ("=CONTAINS(City,\"VILL\")", [False, True, False, None]),
])
def test_formulas(doc, formula, expected):
    assert ev(doc, formula) == expected


@pytest.mark.parametrize("bad", ["=", "=SUM(", "=NOPE(1)", "=[Missing]", "=ROUND(Price, Qty)", "=1 +"])
def test_errors(doc, bad):
    with pytest.raises(FormulaError):
        ev(doc, bad)


def test_unique_sort_filter_spill():
    import polars as pl
    import pytest
    from engine import Document
    from formula import FormulaError
    d = Document(pl.DataFrame({"City": ["Madrid", "Paris", "Madrid", None, "Berlin", "Paris"],
                               "N": [5, 3, 8, 1, 2, 9], "U": pl.Series([None] * 6, dtype=pl.String)}))
    d.set_cells([(1, "U", "=UNIQUE(A:A)")])
    assert d.base["U"].to_list() == [None, "Madrid", "Paris", "Berlin", None, None]
    assert d.formula_at(3, "U") == "=UNIQUE(A:A)"            # spilled cells show the formula
    d.set_cells([(1, "U", "=SORT(UNIQUE([City]), 1, -1)")])
    assert d.base["U"].to_list()[1:4] == ["Paris", "Madrid", "Berlin"]
    d.set_cells([(1, "U", "=FILTRAR(A1:A6; B1:B6>4)")])
    assert d.base["U"].to_list()[1:4] == ["Madrid", "Madrid", "Paris"]
    d.set_cells([(1, "U", "=COUNTA(UNIQUE(A:A))")])            # replacing the list clears it
    assert d.base["U"].to_list() == [None, "3", None, None, None, None]
    d.set_cells([(1, "U", "=UNIQUE(A:A)"), (2, "City", "Roma")])
    d.commit()
    assert d.base["U"].to_list() == [None, "Madrid", "Paris", "Roma", "Berlin", None]
    with pytest.raises(FormulaError, match="SPILL"):
        d.set_cells([(0, "N", "=UNIQUE(A:A)")])                # cells below are not empty
    d.add_formula_column("V", "=UNIQUE([City])")
    assert d.base["V"].to_list() == ["Madrid", "Paris", "Roma", "Berlin", None, None]


def test_unique_large_file(tmp_path, monkeypatch):
    import polars as pl
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    p = tmp_path / "u.csv"
    pl.DataFrame({"a": ["x", "y", "x", "z"], "b": [None, None, None, None]}).write_csv(p)
    d = DiskDocument.open(str(p))
    try:
        d.set_cells([(0, "b", "=UNIQUE(A:A)")])
        d.commit()
        assert [r[1] for r in d.get_block(0, 4)[0]] == ["x", "y", "z", ""]
    finally:
        d.close()


def test_lookup_in_another_sheet():
    import polars as pl
    import formula
    from engine import Document
    prices = Document(pl.DataFrame({"sku": ["a", "b"], "price": [1.5, 2.5]}), title="Prices.csv")
    sales = Document(pl.DataFrame({"sku": ["b", "a", "c"], "qty": [2, 3, 1]}), title="Sales")
    formula.SHEET_LOOKUP = lambda n: prices if n.lower() in ("prices", "prices.csv") else None
    try:
        sales.add_formula_column("p", "=XLOOKUP([sku], Prices![sku], Prices![price], 0)")
        assert sales.base["p"].to_list() == [2.5, 1.5, 0.0]
        sales.add_formula_column("p2", "=VLOOKUP([sku], 'Prices.csv'!A:B, 2)")
        assert sales.base["p2"].to_list() == [2.5, 1.5, None]
    finally:
        formula.SHEET_LOOKUP = None


def test_lookup_like_excel_case_spaces_and_numbers():
    import polars as pl
    import formula
    from engine import Document
    prices = Document(pl.DataFrame({"sku": ["a", "B", "c "], "price": [1.5, 2.5, 3.5], "id": [1.0, 2.0, 3.0]}),
                      title="Prices")
    sales = Document(pl.DataFrame({"sku": ["A", "b", "c", "d"], "qty": [1, 2, 3, 4]}), title="Sales")
    formula.SHEET_LOOKUP = lambda n: prices if n.lower() == "prices" else None
    formula.SHEET_NAMES = lambda: ["Sales", "Prices"]
    try:
        sales.add_formula_column("p", "=XLOOKUP([sku], Prices![sku], Prices![price], 0)")
        assert sales.base["p"].to_list() == [1.5, 2.5, 3.5, 0.0]
        sales.add_formula_column("q", "=XLOOKUP([qty], Prices![id], Prices![price], \"x\", 0)")
        assert sales.base["q"].to_list() == ["1.5", "2.5", "3.5", "x"]
        try:
            sales.add_formula_column("z", "=XLOOKUP([sku], Nope![sku], Nope![price])")
            assert False
        except formula.FormulaError as e:
            assert "Open sheets" in str(e) and "Prices" in str(e)
    finally:
        formula.SHEET_LOOKUP = None
        formula.SHEET_NAMES = None
