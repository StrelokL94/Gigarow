import datetime as dt

import polars as pl
import pytest

import fill
from engine import Document
from formula import FormulaError


def sheet(n=10):
    return Document(pl.DataFrame({"A": list(range(1, n + 1)), "B": [i * 10 for i in range(1, n + 1)],
                                  "C": pl.Series([None] * n, dtype=pl.String), "D": pl.Series([None] * n, dtype=pl.String)}))


def col(d, c):
    d.commit()
    return d.base[c].to_list()


def test_fill_down_relative_formula():
    d = sheet()
    d.set_cell(0, "C", "=A1*B1")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 9, 2))
    assert col(d, "C") == [a * b for a, b in zip(range(1, 11), range(10, 101, 10))]
    assert d.formula_at(4, "C") == "=A5*B5"
    assert "C" in d.formulas                     # filled to the end = a live formula column
    d.set_cell(2, "A", "100")                    # recalculates
    d.commit()
    assert d.base["C"][2] == 100 * 30


def test_absolute_and_mixed():
    d = sheet(5)
    d.set_cell(0, "C", "=A1*$B$1")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 3, 2))
    assert col(d, "C")[:4] == [10, 20, 30, 40] and col(d, "C")[4] is None
    assert d.formula_at(3, "C") == "=A4*$B$1" and d.formula_at(4, "C") is None


def test_running_and_moving():
    d = sheet(6)
    d.set_cell(0, "C", "=SUM(A$1:A1)")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 5, 2))
    assert col(d, "C") == [1, 3, 6, 10, 15, 21]
    d.set_cell(2, "D", "=AVERAGE(A2:A3)")
    fill.fill(d, (2, 3, 2, 3), (2, 3, 4, 3))
    assert col(d, "D")[2:5] == [2.5, 3.5, 4.5]


def test_previous_row_reference():
    d = sheet(5)
    d.set_cell(1, "C", "=A2-A1")
    fill.fill(d, (1, 2, 1, 2), (1, 2, 4, 2))
    assert col(d, "C")[1:] == [1, 1, 1, 1]


def test_fill_right_shifts_columns():
    d = sheet(4)
    d.add_column("E")
    d.set_cell(0, "C", "=A1+1")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 3, 2))
    fill.fill(d, (0, 2, 3, 2), (0, 2, 3, 4))      # C -> D, E
    assert d.formula_at(1, "D") == "=B2+1" and col(d, "D") == [11, 21, 31, 41]
    assert d.formula_at(1, "E") == "=C2+1"


def test_series_values_and_undo():
    d = sheet(6)
    d.set_cells([(0, "C", "Item 1"), (0, "D", "2024-01-31")])
    fill.fill(d, (0, 2, 0, 2), (0, 2, 5, 2))
    assert col(d, "C") == [f"Item {i}" for i in range(1, 7)]
    d.undo()
    assert col(d, "C")[1] is None


def test_ctrl_enter_and_clear():
    d = sheet(5)
    fill.enter_in_block(d, "=A1*2", (0, 2), (0, 2, 4, 3))
    assert col(d, "C") == [2, 4, 6, 8, 10] and col(d, "D") == [20, 40, 60, 80, 100]
    fill.clear_block(d, (1, 2, 2, 3))
    assert col(d, "C")[1:3] == [None, None] and d.formula_at(1, "C") is None and d.formula_at(3, "C") == "=A4*2"


def test_fill_in_sorted_view_uses_same_row():
    d = sheet(5)
    d.set_sort([("A", True)])                     # view shows 5,4,3,2,1
    d.set_cell(0, "C", "=A5+B5")                  # row 5 is at the top of the view
    fill.fill(d, (0, 2, 0, 2), (0, 2, 4, 2))
    assert col(d, "C") == [11, 22, 33, 44, 55]


def test_insert_delete_rows_keep_formulas():
    d = sheet(6)
    d.set_cell(0, "C", "=A1*B1")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 3, 2))
    d.delete_rows([1])
    assert d.formula_at(1, "C") == "=A2*B2" and col(d, "C")[:3] == [10, 90, 160]
    d.insert_rows(0)
    d.set_cell(0, "A", "7")
    d.set_cell(0, "B", "1")
    d.commit()
    assert d.formula_at(1, "C") == "=A2*B2" and col(d, "C")[1] == 10


def test_insert_column_updates_letters():
    d = sheet(3)
    d.set_cell(0, "C", "=A1*B1")
    fill.fill(d, (0, 2, 0, 2), (0, 2, 2, 2))
    d.add_column("X", 1)                          # column B moves to letter C
    assert d.formula_at(0, "C") == "=A1*C1"
    d.set_cell(0, "X", "1000")                    # the new column B is not referenced
    d.commit()
    assert col(d, "C") == [10, 40, 90]


def test_self_reference_fill_rejected():
    d = sheet(4)
    d.set_cell(0, "C", "1")
    with pytest.raises(FormulaError):
        d.put_formula("C", "=C1+1", 1, pl.Series([1, 2, 3], dtype=pl.UInt32))


def test_total_row_inside_column():
    d = sheet(5)
    d.set_cell(4, "A", "=SUM(A1:A4)")
    assert col(d, "A")[4] == 10
    d.set_cell(0, "A", "11")
    d.commit()
    assert col(d, "A")[4] == 20


def test_dates_series_fill():
    d = Document(pl.DataFrame({"d": [dt.date(2024, 1, 30), None, None]}))
    fill.fill(d, (0, 0, 0, 0), (0, 0, 2, 0))
    assert col(d, "d") == [dt.date(2024, 1, 30), dt.date(2024, 1, 31), dt.date(2024, 2, 1)]


def test_paste_cells_shifts_formulas_and_values():
    from fill import paste_cells
    d = Document(pl.DataFrame({"a": [1.0, 2.0, 3.0, 4.0], "b": [10.0, 20.0, 30.0, 40.0], "c": [None] * 4,
                               "d": [None] * 4}, schema_overrides={"c": pl.Float64, "d": pl.Float64}))
    d.set_cells([(0, "c", "=A1+B1")])
    cell = [[("11", d.formula_at(0, "c"), 0, 2)]]
    blk = paste_cells(d, cell, 2, 3)            # C1 -> D3 : =B3+C3
    assert blk == (2, 3, 2, 3)
    assert d.formula_at(2, "d") == "=B3+C3"
    paste_cells(d, [[("7", None, None, None)], [("8", None, None, None)]], 0, 0)
    assert d.base.get_column("a").to_list()[:2] == [7.0, 8.0]
    d.undo()
    assert d.base.get_column("a").to_list()[:2] == [1.0, 2.0]
