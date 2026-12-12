"""Excel-style formulas that read other sheets (Sheet!A:A, Sheet!C2, ranges with several columns)."""
import datetime as dt

import polars as pl
import pytest

import formula
from engine import Document


@pytest.fixture
def run():
    mov = Document(pl.DataFrame({
        "prod": ["a", "B", "a", "c", "b", None], "region": ["N", "N", "S", "N", "S", "N"],
        "amt": [10, 20, 30, 40, 50, 60], "txt": ["x y", "a-b", "c d", "e", "f g", "h"],
        "d": ["2024-01-05", "2024-02-10", "2024-03-15", "2024-04-20", "2024-05-25", "2024-06-30"]}
    ).with_columns(pl.col("d").str.to_date()), title="Moves")
    formula.SHEET_LOOKUP = lambda n: mov if n.lower() == "moves" else None
    formula.SHEET_NAMES = lambda: ["Main", "Moves"]

    def go(f, n=8):
        m = Document(pl.DataFrame({"prod": ["A", "b", "c", "z", "", "", "", ""], "n": list(range(1, 9)),
                                   "out": [None] * 8}), title="Main")
        m.put_formula("out", f, 0, pl.Series([0], dtype=pl.UInt32))
        return m.base["out"].to_list()[:n]
    yield go
    formula.SHEET_LOOKUP = None
    formula.SHEET_NAMES = None


def first(run, f):
    return run(f)[0]


@pytest.mark.parametrize("f,expected", [
    ("=Moves!C2", 20), ("=Moves!C2+Moves!C3", 50), ("=LEN(Moves!D1)", 3), ("=UPPER(Moves!A2)", "B"),
    ("=SUM(Moves!C:D)", 210), ("=COUNTA(Moves!A:B)", 11), ("=INDEX(Moves!A1:C6,2,3)", 20),
    ("=SUM(INDEX(Moves!A1:C6,0,3))", 210), ("=INDEX(UNIQUE(Moves!A:A),2)", "B"),
    ("=XLOOKUP(35,Moves!C:C,Moves!A:A,\"nf\",-1)", "a"), ("=XLOOKUP(35,Moves!C:C,Moves!A:A,\"nf\",1)", "c"),
    ("=XLOOKUP(35,Moves!C:C,Moves!A:A,\"nf\")", "nf"), ("=XLOOKUP(30,Moves!C:C,Moves!A:A,,0)", "a"),
    ("=MATCH(35,Moves!C:C,1)", 3), ("=XMATCH(30,Moves!C:C)", 3), ("=LOOKUP(35,Moves!C:C,Moves!A:A)", "a"),
    ("=ROWS(Moves!C:C)", 6), ("=COLUMNS(Moves!A:C)", 3), ("=ISNA(MATCH(99,Moves!C:C,0))", True),
    ("=ISERROR(MATCH(99,Moves!C:C,0))", True), ("=IFNA(MATCH(99,Moves!C:C,0),0)", 0),
    ("=TEXT(SUM(Moves!C:C),\"#,##0.00\")", "210.00"), ("=DATE(2024,1,1)+MAX(Moves!C:C)", dt.date(2024, 3, 1)),
    ("=MAX(Moves!E:E)-MIN(Moves!E:E)", 177), ("=HLOOKUP(\"a\",Moves!A1:C2,2,FALSE)", "B"),
    ("=COUNTA(UNIQUE(Moves!A:A))", 3), ("=COUNTA(UNIQUE(Moves!A:A,FALSE,TRUE))", 1),
    ("=SUM(FILTER(Moves!C:C,Moves!B:B=\"N\"))", 130), ("=VLOOKUP(35,Moves!C:D,2)", "c d"),
    ("=VLOOKUP(30,Moves!C:D,2,FALSE)", "c d"), ("=VLOOKUP(35,Moves!C:D,2,FALSE)", None),
])
def test_cross_sheet_scalar(run, f, expected):
    assert first(run, f) == expected


def test_unique_other_sheet_is_case_insensitive_like_excel(run):
    assert run("=UNIQUE(Moves!A:A)")[:4] == ["a", "B", "c", None]
    assert run("=UNIQUE(Moves![prod],FALSE,TRUE)")[:2] == ["c", None]


def test_sort_filter_sortby_other_sheet(run):
    assert run("=SORT(Moves!A:A)")[:5] == ["a", "a", "B", "b", "c"]
    assert run("=SORT(Moves!C:C,1,-1)")[:6] == [60, 50, 40, 30, 20, 10]
    assert run("=SORT(UNIQUE(Moves!B:B))")[:3] == ["N", "S", None]
    assert run("=FILTER(Moves!C:C,Moves!B:B=\"N\")")[:5] == [10, 20, 40, 60, None]
    assert run("=SORTBY(Moves!A:A,Moves!C:C,-1)")[:6] == [None, "b", "c", "a", "B", "a"]


def test_relative_cell_of_other_sheet_moves_down(run):
    m = Document(pl.DataFrame({"x": [0] * 4, "out": [None] * 4}), title="Main")
    mov = Document(pl.DataFrame({"amt": [10, 20, 30, 40]}), title="Moves")
    formula.SHEET_LOOKUP = lambda n: mov if n.lower() == "moves" else None
    m.put_formula("out", "=Moves!A1*2", 0, pl.Series([0, 1, 2, 3], dtype=pl.UInt32))
    assert m.base["out"].to_list() == [20, 40, 60, 80]
    m2 = Document(pl.DataFrame({"x": [0] * 4, "out": [None] * 4}), title="Main")
    m2.put_formula("out", "=Moves!$A$1*2", 0, pl.Series([0, 1, 2, 3], dtype=pl.UInt32))
    assert m2.base["out"].to_list() == [20, 20, 20, 20]
    formula.SHEET_LOOKUP = None


def test_text_formats():
    import numfmt
    f = numfmt.format_value
    assert f(1234.567, "#,##0.00") == "1,234.57" and f(5, "000") == "005" and f(0.256, "0.0%") == "25.6%"
    assert f(-3, "0;(0)") == "(3)" and f(2.5, "0") == "3" and f(1500000, '#,##0,,"M"') == "2M"
    assert f(dt.date(2024, 3, 5), "dddd, mmmm d, yyyy") == "Tuesday, March 5, 2024"
    assert f(dt.datetime(2024, 3, 5, 14, 7, 9), "h:mm AM/PM") == "2:07 PM"
    assert f(12345.678, "0.00E+00") == "1.23E+04"


def test_finance_and_math(run):
    assert round(first(run, "=PMT(0.05/12,60,-10000)"), 2) == 188.71
    assert round(first(run, "=FV(0.05/12,60,-100)"), 2) == 6800.61
    assert round(first(run, "=PV(0.05/12,60,-188.71)"), 0) == 10000
    assert round(first(run, "=NPV(0.1,100,200,300)"), 2) == 481.59
    assert first(run, "=IRR(Moves!C:C)") is None
    assert first(run, "=MROUND(10,3)") == 9 and first(run, "=EVEN(3)") == 4 and first(run, "=ODD(2)") == 3
    assert first(run, "=GCD(12,18)") == 6 and first(run, "=LCM(4,6)") == 12 and first(run, "=FACT(5)") == 120
    assert first(run, "=REPT(\"ab\",3)") == "ababab" and first(run, "=CHAR(65)") == "A" and first(run, "=CODE(\"A\")") == 65
    assert first(run, "=REPLACE(\"abcdef\",2,3,\"X\")") == "aXef"
    assert first(run, "=NETWORKDAYS(DATE(2024,3,4),DATE(2024,3,10))") == 5
    assert first(run, "=WORKDAY(DATE(2024,3,8),1)") == dt.date(2024, 3, 11)
    assert round(first(run, "=STDEV.P(Moves!C:C)"), 4) == 17.0783
    assert first(run, "=MODE(1,2,2,3)") == 2
    assert round(first(run, "=CORREL(Moves!C:C,Moves!C:C)"), 6) == 1.0


def test_filter_if_empty_and_spill_padding():
    import polars as pl
    from engine import Document
    df = pl.DataFrame({"A": ["x", "y", "x", "z"], "B": [None] * 4, "C": [1, 2, 3, 4]}).with_columns(pl.col("B").cast(pl.String))
    rid0 = pl.Series([0], dtype=pl.UInt32)
    d = Document(df, title="t")
    d.put_formula("B", '=FILTER(A:A,C:C>100,"none")', 0, rid0)
    assert d.base["B"].to_list() == ["none", None, None, None]
    d = Document(df, title="t")
    d.put_formula("B", "=UNIQUE(A:A)", 0, rid0)
    assert d.base["B"].to_list() == ["x", "y", "z", None]


def test_unique_of_millions_of_distinct_values_stays_small(tmp_path):
    """A list formula must not need memory for (rows x rows) values - 3 million distinct values crashed."""
    resource = pytest.importorskip("resource")      # Unix only (memory measurement)
    import polars as pl
    import largefile
    n = 1_500_000
    p = tmp_path / "big.csv"
    pl.DataFrame({"A": [f"id{i}" for i in range(n)], "B": pl.Series(range(n))}).write_csv(p)
    d = largefile.DiskDocument.open(str(p))
    d.add_column("F")
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    d.put_formula("F", "=UNIQUE(A:A)", 0, pl.Series([0], dtype=pl.UInt32))
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    assert after - before < 1500, (before, after)
    assert d._source(overlay=False).slice(n - 1, 1).collect()["F"].to_list() == [f"id{n - 1}"]
