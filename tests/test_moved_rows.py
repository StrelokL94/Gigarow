"""Formulas, cell formats and hidden rows stay with their rows when rows are deleted or inserted, in both modes."""
import polars as pl
import pytest

import cellstyle
from cellrefs import remap_columns
from engine import Document
from largefile import DiskDocument

EMPTY = pl.Series([None] * 5, dtype=pl.Int64)


@pytest.fixture(params=["memory", "disk"])
def make(request, tmp_path):
    docs = []

    def new(data):
        if request.param == "memory":
            d = Document(pl.DataFrame(data))
        else:
            p = str(tmp_path / f"d{len(docs)}.parquet")
            pl.DataFrame(data).write_parquet(p)
            d = DiskDocument.open(p)
        docs.append(d)
        return d
    yield new
    for d in docs:
        d.close()


def _col(d, c):
    d.commit()
    return d.values_at(c, pl.Series(range(d.total_rows), dtype=pl.UInt32)).to_list()


def _rows(*r):
    return pl.Series(r, dtype=pl.UInt32)


def test_filled_formulas_follow_their_rows_when_a_row_is_deleted(make):
    d = make({"a": [1, 2, 3, 4, 5], "b": EMPTY})
    d.put_formula("b", "=A1*10", 0, _rows(0, 1, 2, 3, 4))
    d.delete_rows([0])
    assert _col(d, "b") == [20, 30, 40, 50]
    d.set_cell(3, "a", "50")                                  # used to calculate from the row below from here on
    assert _col(d, "b") == [20, 30, 40, 500]
    assert [d.formula_at(i, "b") for i in range(4)] == ["=A1*10", "=A2*10", "=A3*10", "=A4*10"]


def test_partly_filled_formulas_follow_their_rows(make):
    d = make({"a": [1, 2, 3, 4, 5], "b": EMPTY})
    d.put_formula("b", "=A3*10", 2, _rows(2, 3))
    d.delete_rows([0])
    assert _col(d, "b") == [None, 30, 40, None]
    assert [d.formula_at(i, "b") for i in range(4)] == [None, "=A2*10", "=A3*10", None]


def test_fixed_references_and_ranges_follow_deleted_rows(make):
    d = make({"a": [1, 2, 3, 4, 5], "b": EMPTY})
    d.set_cell(3, "b", "=$A$3*10")
    d.set_cell(4, "b", "=SUM(A1:A5)")
    d.delete_rows([1])
    assert [d.formula_at(i, "b") for i in (2, 3)] == ["=$A$2*10", "=SUM(A1:A4)"]
    assert _col(d, "b")[2:] == [30, 13]


def test_references_and_ranges_follow_inserted_rows(make):
    d = make({"a": [1, 2, 3, 4, 5], "b": EMPTY})
    d.set_cell(0, "b", "=SUM(A1:A5)")
    d.set_cell(1, "b", "=$A$4")
    d.insert_rows(2, 1)
    assert [d.formula_at(i, "b") for i in (0, 1)] == ["=SUM(A1:A6)", "=$A$5"]
    assert _col(d, "b")[:2] == [15, 4]


def test_totals_are_right_after_rows_are_removed(make):
    d = make({"a": [1, 1, 2, 3, 3]})
    d.add_formula_column("s", "=SUM(A:A)")
    d.remove_duplicates(["a"])
    assert _col(d, "s") == [6, 6, 6]
    d.delete_rows([0])
    if d.large and d.stale_formulas:                           # large files calculate this again with F9
        d.recalc()
    assert _col(d, "s") == [5, 5]


def test_cell_formats_follow_their_rows_and_undo(make):
    d = make({"a": [1, 2, 3, 4, 5]})
    with cellstyle.undoable(d):
        cellstyle.apply(d, (3, 0, 3, 0), "cells", {"bold": True})
    d.delete_rows([0])
    assert list(d.cell_styles) == [2]
    d.undo()
    assert list(d.cell_styles) == [3]
    d.insert_rows(0, 2)
    assert list(d.cell_styles) == [5]


def test_references_into_other_sheets_stay_when_columns_move():
    text = remap_columns("=Sheet2!B5+B5+SUM('My s'!B:B)", ["A", "B"], ["N", "A", "B"])
    assert text == "=Sheet2!B5+C5+SUM('My s'!B:B)"


def test_renaming_a_column_leaves_other_sheets_and_texts_alone():
    d = Document(pl.DataFrame({"id": [1], "v": [2], "f": ["x"]}))
    d.formulas["f"] = '=XLOOKUP([id],Sheet2![id],Sheet2![Price])&"[id]"'
    d.rename_column("id", "key")
    assert d.formulas["f"] == '=XLOOKUP([key],Sheet2![id],Sheet2![Price])&"[id]"'


def test_rename_to_a_name_with_backslashes():
    d = Document(pl.DataFrame({"a": [1, 2]}))
    d.add_formula_column("s", "=[a]*2")
    d.rename_column("a", r"C:\1\g")
    assert d.formulas["s"] == r"=[C:\1\g]*2" and _col(d, "s") == [2, 4]
