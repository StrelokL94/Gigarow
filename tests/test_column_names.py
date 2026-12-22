"""Column names as they come in real files: brackets, spaces around them, the same name in capitals, apostrophes."""
import polars as pl
import pytest

import autofilter
from cellrefs import rename_column_refs, shift_formula
from engine import Document
from formula import bracket_name, column_ref
from largefile import DiskDocument

NAMES = ["Price [EUR]", " Age", "id", "ID", "a]b", "x[y", "Size 5'", "it's", "[all]", "Price[USD]", "a:b", "#x", 'say "hi"', "x[y]]"]


@pytest.fixture(params=["memory", "disk"])
def doc(request, tmp_path):
    p = str(tmp_path / "f.parquet")
    pl.DataFrame({n: [i, 100, 200] for i, n in enumerate(NAMES)}).write_parquet(p)
    d = (Document if request.param == "memory" else DiskDocument).open(p)
    yield d
    d.close()


def values(d, col):
    d.commit()
    return (d._plan().collect() if d.large else d.base)[col].to_list()


@pytest.mark.parametrize("i", range(len(NAMES)))
def test_every_name_can_be_used_in_a_formula_and_a_filter(doc, i):
    name = NAMES[i]
    ref = column_ref(name)
    assert bracket_name(ref) == name
    doc.add_formula_column("r", f"={ref}+SUM({ref})")
    assert values(doc, "r") == [2 * i + 300, i + 400, i + 500]
    doc.set_filter("=" + autofilter.condition_for(name, {"kind": "values", "mode": "exclude", "values": ["100"], "blanks": True}))
    assert doc.n_rows == 2
    doc.set_filter("=" + autofilter.one_condition(name, "number", "is less than", "50"))
    assert doc.n_rows == 1
    doc.rename_column(name, "new [name]")
    assert doc.formulas["r"] == "=[new [name]]+SUM([new [name]])" and doc.n_rows == 1
    assert values(doc, "r") == [2 * i + 300, i + 400, i + 500]


def test_two_references_next_to_each_other(doc):
    doc.add_formula_column("r", "=[a']b]+[x'[y]*[it's]&\"]\"&[Size 5']")
    assert values(doc, "r")[0] == f"{4 + 5 * 7}]6"
    doc.add_formula_column("s", "=[@id]+[@[Price [EUR]]]+[Age]")          # Excel's names for the cell in this row
    assert values(doc, "s") == [3, 300, 600]


def test_other_references_are_not_touched():
    assert rename_column_refs("=[ID]+[id]+[Id]", "id", "no", (), ["ID", "id"]) == "=[ID]+[no]+[no]"
    assert rename_column_refs('=[Price [EUR]]&"[Price [EUR]]"', "Price [EUR]", "a]b") == '=[a\']b]&"[Price [EUR]]"'
    assert shift_formula("=[A1 [B2]]+A1", rows=1) == "=[A1 [B2]]+A2"