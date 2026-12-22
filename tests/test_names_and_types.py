"""Column names that clash with names used inside, column types from Parquet files, and commands on such columns."""
import datetime as dt
import decimal
import os

import polars as pl
import pytest

import analysis
import autofilter
import bigtools
from engine import Document
from largefile import DiskDocument

D, T = dt.date, dt.datetime


def make(df, mode, folder):
    if mode == "memory":
        return Document(df, title="S")
    path = os.path.join(str(folder), "data.parquet")
    df.write_parquet(path)
    return DiskDocument.open(path)


def shown(doc, col=None):
    rows = doc.get_block(0, 50)[0]
    return [list(r) for r in rows] if col is None else [r[doc.columns.index(col)] for r in rows]


both = pytest.mark.parametrize("mode", ["memory", "large"])


# ------------------------------------------------------------------ names
@both
@pytest.mark.parametrize("name", ["n", "v", "k", "x", "rows", "Rows", "__n", "__k", "__v", "__f", "__pos", "Name", "Error"])
def test_a_name_changes_no_result(name, mode, tmp_path):
    def results(text, number, folder):
        folder.mkdir()
        d = make(pl.DataFrame({text: ["Acme Ltd", "ACME LTD.", "Bolt", "Bolt", None, "x"], number: [5, 3, 8, 1, 2, 2]}), mode, folder)
        stats, top = d.column_stats(text)
        out = [list(stats.values()), top.rows(), analysis.profile(d, text)["top"], analysis.profile(d, number)["hist"],
               analysis.similar_groups(d, text), bigtools.similar_names(d, text).rows(),
               bigtools.fuzzy_lookup(d, text, d, text, [number]).rows(), autofilter.column_values(d, text)["values"],
               d.chart_data(text, number, "Sum", "Bar"), d.chart_data(number, number, "Sum", "Line"), d.find("Bolt")[0]]
        d.set_cells([(1, text, "Cat"), (2, number, "9")])
        d.add_formula_column("f", f"=SUMIF([{text}],[{text}],[{number}])")
        out.append(shown(d))
        d.cast_column(text, "Integer")
        out.append(shown(d))
        return out
    want = results("Label", "Amount", tmp_path / "a")
    assert results(name, "Amount", tmp_path / "b") == want
    assert results("Label", name, tmp_path / "c") == want


def test_a_sheet_named_like_a_word_of_sql():
    d = Document(pl.DataFrame({"a": [1, 2]}))
    for name in ("all", "Null", "true", "User", "table", "my sheet", "Orders"):
        assert analysis.run_sql(f"SELECT SUM(a) FROM {analysis.sql_name(name)}", {name: d}).item() == 3
    assert analysis.sql_name("Orders") == "Orders"


# ------------------------------------------------------------------ first row as column names
@both
def test_first_row_as_headers(mode, tmp_path):
    raw = pl.DataFrame({"A": ["Name", "x", "y"], "B": ["Qty", "1", "20"], "C": ["Code", "007", "12"], "D": ["When", "31/01/2024", "2024-02-01"],
                        "E": ["Price", "1.5", "2"], "F": ["Name", "p", None], "G": [None, "q", "r"]})
    d = make(raw, mode, tmp_path)
    d.set_cells([(0, "B", "Pieces")])
    d.first_row_as_headers()
    assert d.columns == ["Name", "Pieces", "Code", "When", "Price", "Name 2", "G"]
    assert shown(d) == [["x", "1", "007", "2024-01-31", "1.5", "p", "q"], ["y", "20", "12", "2024-02-01", "2", "", "r"]]
    assert d.schema["Pieces"] == pl.Int64 and d.schema["When"] == pl.Date and d.schema["Price"] == pl.Float64
    d.set_cells([(0, "Pieces", "5")])
    assert shown(d, "Pieces") == ["5", "20"]
    d.undo()
    d.undo()
    assert d.columns == list("ABCDEFG") and d.n_rows == 3 and shown(d, "B")[0] == "Pieces"


@both
def test_first_row_as_headers_keeps_what_is_no_number(mode, tmp_path):
    n = 3000
    raw = pl.DataFrame({"A": ["Late"] + ["1"] * n + ["n/a"], "B": ["Code"] + ["1"] * n + ["0815"], "C": ["Big"] + ["1"] * n + ["2.5"],
                        "D": ["Day"] + ["2024-01-01"] * n + ["soon"]})
    d = make(raw, mode, tmp_path)
    d.first_row_as_headers()
    assert list(d.schema.values()) == [pl.String, pl.String, pl.Float64, pl.String]
    assert d.get_block(n, n + 1)[0][0] == ["n/a", "0815", "2.5", "soon"]


# ------------------------------------------------------------------ column types
@both
def test_find_and_replace_with_dates_and_times(mode, tmp_path):
    df = pl.DataFrame({"t": ["a1", "b"], "d": [D(2023, 1, 15), None], "w": [T(2023, 1, 15, 8, 30), T(2023, 2, 1)], "z": [dt.time(8, 30), None]})
    d = make(df, mode, tmp_path)
    assert d.replace_all("2023", "2024") == 3
    assert shown(d) == [["a1", "2024-01-15", "2024-01-15 08:30:00", "08:30:00"], ["b", "", "2024-02-01 00:00:00", ""]]
    assert d.schema["d"] == pl.Date and d.schema["w"].is_temporal() and d.schema["z"] == pl.Time
    assert d.replace_all("08:30", "09:45", cols=["z"]) == 1
    assert shown(d, "z") == ["09:45:00", ""] and d.schema["z"] == pl.Time
    d.replace_all("2024-01-15", "never", cols=["d"])            # what is no date is kept as text
    assert shown(d, "d") == ["never", ""]


@both
def test_map_values_and_blanks_of_every_type(mode, tmp_path):
    df = pl.DataFrame({"d": [D(2024, 1, 5), None], "b": [True, None], "f": [2.0, None], "z": [dt.time(5, 0), None]})
    d = make(df, mode, tmp_path)
    d.map_values("d", {"2024-01-05": "2024-01-06"})
    d.map_values("b", {"TRUE": "FALSE"})
    d.map_values("f", {"2": "3"})
    assert shown(d)[0] == ["2024-01-06", "FALSE", "3", "05:00:00"]
    d.fill_blanks(["f", "b"], "none")                           # the numbers look as before when the column becomes text
    assert shown(d, "f") == ["3", "none"] and shown(d, "b") == ["FALSE", "none"]
    d.set_cells([(1, "z", "8:15 PM")])
    d.commit()
    assert shown(d, "z") == ["05:00:00", "20:15:00"] and d.schema["z"] == pl.Time


@both
def test_types_a_sheet_cannot_calculate_with(mode, tmp_path):
    df = pl.DataFrame({
        "tz": pl.Series([T(2024, 1, 31, 5, 6), None]).dt.replace_time_zone("Europe/Paris"), "long": [dt.timedelta(days=2, hours=5, seconds=9), dt.timedelta(hours=-1)],
        "cat": pl.Series(["b", None], dtype=pl.Categorical), "enum": pl.Series(["b", "a"], dtype=pl.Enum(["b", "a"])), "none": pl.Series([None, None]),
        "bin": [b"ab", b"\xff\x00"], "list": [[1, 2], None], "rec": [{"a": 1, "b": "x"}, {"a": None, "b": "y"}], "bins": [[b"q"], []]})
    d = make(df, mode, tmp_path)
    assert shown(d) == [["2024-01-31 05:06:00", "53:00:09", "b", "b", "", "ab", "[1,2]", '{"a":1,"b":"x"}', "[b'q']"],
                        ["", "-01:00:00", "", "a", "", "0xff00", "", '{"a":null,"b":"y"}', "[]"]]
    assert "Europe/Paris" in d.load_note and "list" in d.load_note
    for c in d.columns:
        assert d.count_matches("zzz", [c]) == 0 and analysis.profile(d, c)["rows"] == 2
        d.column_stats(c), autofilter.column_values(d, c)
    d.set_filter('[tz]>=DATE(2024,1,31)')
    assert d.n_rows == 1
    out = str(tmp_path / "out.csv")
    d.save(out)
    assert "53:00:09" in open(out, encoding="utf-8-sig").read()


@both
def test_formulas_on_decimals_times_and_booleans(mode, tmp_path):
    df = pl.DataFrame({"m": [decimal.Decimal("1.50"), decimal.Decimal("2.00"), decimal.Decimal("1.50")], "z": [dt.time(6, 0), None, dt.time(6, 0)]})
    d = make(df, mode, tmp_path)
    d.add_formula_column("a", "=COUNTIF([m],[m])")
    d.add_formula_column("b", "=COUNTIF([m],MIN([m]))")
    d.add_formula_column("c", "=YEAR([z])")
    assert shown(d, "a") == ["2", "1", "2"] and shown(d, "b") == ["2"] * 3 and shown(d, "c") == ["1899", "", "1899"]
    with pytest.raises(Exception, match="without a date"):
        d.cast_column("z", "Date")
