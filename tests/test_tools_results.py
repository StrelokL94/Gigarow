"""Pivot, compare, statistics, samples and charts: right totals, no overflow, the same value in another type is the same."""
import datetime as dt
import math
import os

import polars as pl
import pytest

import analysis as A
import bigtools
import summary_row
from engine import Document
from largefile import DiskDocument

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from test_gui import qapp, win  # noqa: F401,E402

BIG = 9 * 10 ** 18


@pytest.fixture(params=["memory", "disk"])
def make(request, tmp_path):
    docs = []

    def new(data, title="t"):
        if request.param == "memory":
            d = Document(pl.DataFrame(data), title=title)
        else:
            p = str(tmp_path / f"d{len(docs)}.parquet")
            pl.DataFrame(data).write_parquet(p)
            d = DiskDocument.open(p)
        docs.append(d)
        return d
    yield new
    for d in docs:
        d.close()


def test_pivot_grand_total_is_worked_out_from_the_rows(make):
    d = make({"r": ["a", "a", "b", "", None], "c": ["x", "y", "x", "x", ""], "v": [1, 3, 10, 5, 7]})
    p = A.pivot(d, ["r"], [], [("v", "Average"), ("v", "Max"), ("v", "Distinct count"), ("v", "Sum"), ("v", "Median")])
    assert p.rows()[-1] == ("Grand total", 5.2, 10, 5, 26, 5.0)
    assert p["r"].to_list() == ["a", "b", None, "Grand total"]                      # empty text and empty cells: one group
    p = A.pivot(d, ["r"], ["c"], [("v", "Average")])
    assert p.columns == ["r", "x", "y", "(blank)"] and p.rows()[-1] == ("Grand total", pytest.approx(16 / 3), 3.0, 7.0)
    # the same field in the rows and in the values, numbers stored as text, a value called like the field
    assert A.pivot(d, ["v"], [], [("v", "Sum")]).rows()[-1] == ("Grand total", 26)
    t = make({"k": [1.0, 1.0, 2.0], "t": ["1", "2.5", "x"], "c": ["k", "k", "z"]})
    assert A.pivot(t, ["k"], [], [("t", "Sum")]).rows() == [("1", 3.5), ("2", 0.0), ("Grand total", 3.5)]
    assert A.pivot(t, ["k"], ["c"], [("t", "Count")], totals=False).columns == ["k (2)", "k", "z"]


def test_sums_of_very_large_numbers_do_not_turn_negative(make):
    d = make({"g": ["a", "a", "b"], "big": [BIG] * 3, "d": [dt.date(2024, 1, 5)] * 3, "small": pl.Series([2 ** 31 - 1] * 3, dtype=pl.Int32)})
    assert d.quick_stats("big")["Sum"] == 3.0 * BIG and d.column_stats("big")[0]["Sum"] == 3.0 * BIG
    assert d.quick_stats("small")["Sum"] == 3 * (2 ** 31 - 1)
    assert summary_row.compute(d, {"big": "sum"}) == {"big": 3.0 * BIG}
    assert A.pivot(d, ["g"], [], [("big", "Sum")])["Sum of big"].to_list() == [2.0 * BIG, float(BIG), 3.0 * BIG]
    assert d.group_by(["g"], [("big", "Sum")])["Sum of big"].to_list() == [2.0 * BIG, float(BIG)]
    assert d.group_by([], [("big", "Sum")])["Sum of big"].to_list() == [3.0 * BIG]
    assert bigtools.period_summary(d, "d", "Month", [("big", "sum")])[0].row(0) == (dt.date(2024, 1, 1), 3, 3.0 * BIG)
    assert A.profile(d, "big")["stats"]["sum"] == 3.0 * BIG
    ids = make({"n": [10 ** 17 + 1, 10 ** 17 + 2]})                                  # what fits stays exact
    assert ids.quick_stats("n")["Sum"] == 2 * 10 ** 17 + 3


def test_group_by_a_column_that_is_also_added_up(make):
    d = make({"g": ["a", "", None, "a"], "n": [1, 2, 3, 1], "y": [2023, 2024, 2024, 2024]})
    assert d.group_by(["n"], [("n", "Sum")]).rows() == [(1, 2), (2, 2), (3, 3)]
    assert d.group_by(["g"], [("n", "Sum")]).rows() == [("a", 2), (None, 5)]
    g = d.group_by(["g"], [("n", "Sum")], pivot_col="y")
    assert g.columns == ["g", "2023", "2024"] and g.rows() == [("a", 1, 1), (None, None, 5)]


def test_compare_knows_the_same_value_in_another_type(make):
    a = make({"id": [1, 2, 2, 10, None], "v": [1, 2, 3, 4, 5], "s": ["a", "", None, "q", "z"], "d": [dt.date(2024, 1, 1)] * 5})
    b = make({"id": [1.0, 2.0, 2.0, 10.0, None], "v": [1.0, 2.0, 3.0, 4.5, 5.0], "s": ["a", None, "", "q", "z"],
              "d": [dt.datetime(2024, 1, 1)] * 5})
    r = A.compare(a, b, ["id"])
    assert r["Status"].to_list() == ["Changed"] and r["Changed columns"].to_list() == ["v"] and r["id"].to_list() == [10]
    assert A.compare_summary(A.compare(a, b, ["id"], show_same=True)) == {"Same": 4, "Changed": 1}
    c = make({"id": ["1", "2", "3"], "Status": ["x", "y", "z"]})
    e = make({"id": [1, 2, 4], "Status": ["x", "Y", "w"]})
    r = A.compare(c, e, ["id"])
    assert r.columns == ["Status", "id", "Changed columns", "Status (2)", "Status (B)"]
    assert r.rows() == [("Changed", "2", "Status", "y", "Y"), ("Added", "4", None, None, "w"), ("Removed", "3", None, "z", None)]


def test_similar_spellings_in_other_alphabets_and_codes():
    d = Document(pl.DataFrame({"c": ["Москва", "москва ", "Київ", "北京", "Αθήνα", "-5", "5", "C++", "C#", "C", "Street 12", "Street 13",
                                     "Madrid", "Madrid", "Madird"]}))
    assert sorted(sorted(m[0] for m in g["members"]) for g in A.similar_groups(d, "c")) == [["Madird", "Madrid"], ["Москва", "москва "]]


def test_sql_names_of_sheets():
    assert [A.table_name(t, set()) for t in ("Продажи.csv", "北京", "Año 2024", "2024.csv", "!!")] == \
        ["продажи", "北京", "ano_2024", "t_2024", "sheet"]
    d = Document(pl.DataFrame({"n": [1, 2]}))
    for t in ("Продажи.csv", "Table.csv", "Order.csv"):
        n = A.table_name(t, set())
        assert A.run_sql(f"SELECT SUM(n) AS s FROM {A.sql_name(n)}", {n: d})["s"][0] == 3


def test_a_sample_reaches_the_end_of_the_file():
    d = Document(pl.DataFrame({"i": range(200_000)}))
    s = A.sample(d, 1000)["i"]
    assert s.len() == 1000 and s.is_sorted() and s.max() > 195_000 and abs(s.mean() - 100_000) < 8000


def test_profile_of_a_column_with_errors(make):
    p = A.profile(make({"f": [1.0, math.inf, 2.0, math.nan, 5.0]}), "f")
    assert p["stats"]["max"] == 5 and p["stats"]["sum"] == 8 and sum(p["hist"]["counts"]) == 3


def test_split_by_a_column_with_difficult_values(make, tmp_path):
    d = make({"c": ["", None, "CON", "a/b", "a:b", "A_B"], "n": range(6)})
    files = bigtools.split_by_column(d, str(tmp_path / "out"), "c")
    assert sum(pl.read_csv(f).height for f in files) == 6 and len(files) == 5       # both kinds of empty in one file
    assert sorted(os.path.basename(f) for f in files) == sorted({os.path.basename(f) for f in files})
    assert "_CON.csv" in {os.path.basename(f) for f in files}
    assert bigtools.safe_name("nul.txt") == "_nul.txt" and bigtools.safe_name("console") == "console"


def test_match_names_with_columns_called_like_the_result(make):
    a = make({"Name": ["Acme Ltd", "Bolt GmbH"]})
    b = make({"Name": ["ACME", "Bolt"], "Rows": [7, 8], "Score": ["x", "y"], "Match": [1, 2]})
    r = bigtools.fuzzy_lookup(a, "Name", b, "Name", ["Rows", "Score", "Match"], 0.88).sort("Name")
    assert r.columns == ["Name", "Rows", "Match", "Score", "Rows (2)", "Score (2)", "Match (2)"]
    assert r.row(0) == ("Acme Ltd", 1, "ACME", 1.0, 7, "x", 1)


def test_periods_read_dates_written_the_other_way(make):
    d = make({"d": ["31/01/2024", "2024-01-05", "01.02.2024", "x"], "n": ["1.5", "2", "4", "8"]})
    out, bad = bigtools.period_summary(d, "d", "Month", [("n", "sum"), ("n", "max")])
    assert bad == 1 and out.rows() == [(dt.date(2024, 1, 1), 2, 3.5, 2.0), (dt.date(2024, 2, 1), 1, 4.0, 4.0)]


def test_chart_values(make, qapp):
    from charts import ChartDialog
    d = make({"y": [2024, 2023, 2022, 2022], "v": [1.0, None, 5.0, 6.0], "z": [-1.0, -2.0, math.inf, 0.5]})
    assert d.chart_data("y", "v", "Sum", "Bar")[0] == ["2022", "2023", "2024"]        # years in their own order
    dlg = ChartDialog(None, d, "y")
    for kind in ("Bar", "Line", "Pie", "Scatter"):
        for col in ("v", "z"):
            dlg._render(kind, "y", col, "Average", *d.chart_data("y", col, "Average", kind))
    dlg._render("Line", "y", "v", "Max", ["a", "b", "c", "d"], [1.0, None, 3.0, 4.0], "")
    assert [s.count() for s in dlg.view.chart().series()] == [1, 2]                   # a gap, not a drop to 0
    dlg._render("Bar", "y", "v", "Max", ["a", "a", ""], [-5.0, -6.0, None], "")
    axes = dlg.view.chart().axes()
    assert axes[0].count() == 3 and axes[1].max() >= 0
