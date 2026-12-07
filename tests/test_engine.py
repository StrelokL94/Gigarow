import polars as pl
import pytest

from engine import ROWS_COL, Document, LoadOptions, read_table
from formula import FormulaError


def make(n=1000):
    return Document(pl.DataFrame({"k": [i % 7 for i in range(n)], "v": [float(i) for i in range(n)],
                                  "s": [f"item {i}" for i in range(n)]}))


def test_edit_commit_undo():
    d = make()
    d.set_cell(0, "v", "5,5")
    d.commit()
    assert d.get_block(0, 1)[0][0][1] == "5.5"
    assert d.base["v"][0] == 5.5
    d.undo()
    d.commit()
    assert d.base["v"][0] == 0.0


def test_text_into_number_column_widens_type():
    d = make()
    d.set_cell(1, "v", "n/a")
    d.commit()
    assert d.schema["v"] == pl.String


def test_formula_column_recalculates():
    d = make()
    d.add_formula_column("dbl", "=v*2")
    d.set_cell(3, "v", "100")
    d.commit()
    assert d.base["dbl"][3] == 200.0
    d.set_cell(0, "dbl", "1")            # Excel-like: typing over one formula cell keeps the rest
    d.commit()
    assert d.base["dbl"][0] == 1 and d.base["dbl"][3] == 200.0
    assert d.formula_at(0, "dbl") is None and d.formula_at(5, "dbl") == "=v*2"
    with pytest.raises(FormulaError):
        d.delete_columns(["v"])


def test_sort_filter_edit_maps_to_right_row():
    d = make()
    d.set_sort([("v", True)])
    d.set_filter("=k=3")
    assert d.n_rows == len([i for i in range(1000) if i % 7 == 3])
    top = d.get_block(0, 1)[0][0]
    d.set_cell(0, "s", "edited")
    d.commit()
    rid = int(top[1][:-2]) if top[1].endswith(".0") else int(top[1])
    assert d.base["s"][rid] == "edited"
    d.clear_view()
    assert d.n_rows == 1000


def test_delete_insert_dedupe():
    d = make(10)
    d.delete_rows([0, 1])
    assert d.total_rows == 8 and d.base["v"][0] == 2.0
    d.insert_rows(0)
    assert d.total_rows == 9 and d.base["v"][0] is None
    assert d.remove_duplicates(["k"]) == 1   # only k=2 repeats


def test_find_replace():
    d = make(50)
    assert d.find("item 4", -1, None)[0] == 4
    assert d.replace_all("item", "row") == 50
    assert d.base["s"][0] == "row 0"


def test_group_pivot_chart():
    d = make(70)
    g = d.group_by(["k"], [("v", "Sum"), (ROWS_COL, "Count")])
    assert g.height == 7 and g["Rows"].sum() == 70
    xs, ys, _ = d.chart_data("k", ROWS_COL, "Count", "Bar")
    assert sum(ys) == 70


def test_save_roundtrip(tmp_path):
    d = make(100)
    d.set_sort([("v", True)])
    p = tmp_path / "out.csv"
    d.save(str(p), separator=";", excel_bom=True)
    back, info = read_table(str(p))
    assert back.height == 100 and info["separator"] == ";" and back["v"][0] == 99.0
    d.set_filter("=k=0")
    p2 = tmp_path / "view.parquet"
    assert d.save(str(p2), view_only=True) == 15


def test_latin1_and_semicolon(tmp_path):
    p = tmp_path / "es.csv"
    p.write_bytes("Ciudad;Importe\nMálaga;1,5\nCórdoba;2,25\n".encode("cp1252"))
    df, info = read_table(str(p), LoadOptions(decimal_comma=True))
    assert info["encoding"] == "windows-1252" and df["Ciudad"][0] == "Málaga" and df["Importe"][1] == 2.25


def test_sample():
    d = Document.sample(10_000)
    assert d.n_rows == 10_000 and "UnitPrice" in d.columns


def test_blank_sheet_typing_gets_number_type_and_formulas_work():
    d = Document.blank(10, 3)
    d.set_cells([(0, "A", "1"), (1, "A", "2.5")])
    d.commit()
    assert d.schema["A"] == pl.Float64
    d.set_cells([(0, "B", "00123")])
    d.commit()
    assert d.schema["B"] == pl.String            # codes keep their leading zeros
    d.set_cells([(2, "A", "x")])                   # text in a number column -> text column, formulas still work
    d.commit()
    d.set_cells([(5, "C", "=SUM(A:A)"), (6, "C", '=IF(A1>0,"y","n")'), (7, "C", "=A2*2")])
    assert d.base["C"][5] == "3.5" or d.base["C"][5] == 3.5
    assert d.base["C"][6] == "y"
    assert float(d.base["C"][7]) == 5.0


def test_timezone_columns_display():
    """Windows has no system time-zone database: the tzdata package must be installed (requirements.txt)."""
    import datetime as dt
    import tzdata  # noqa: F401
    d = Document(pl.DataFrame({"t": [dt.datetime(2024, 1, 1, 12, 0)]}).with_columns(
        pl.col("t").dt.replace_time_zone("UTC")))
    rows, _, _ = d.get_block(0, 1)
    assert rows[0][0].startswith("2024-01-01")
