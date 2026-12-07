import polars as pl
import pytest

import recipes
from engine import Document
from formula import FormulaError


def month(seed):
    return Document(pl.DataFrame({"Ciudad": ["Madrid", "Sevilla", "Madrid", "Bilbao"],
                                  "Importe": ["1,5", "2", "3,25", str(seed)], "Uds": [1, 2, 3, 4]}))


def test_record_save_apply():
    a = month(9)
    a.cast_column("Importe", "Decimal (comma: 1.234,56)")
    a.add_formula_column("Total", "=[Importe]*[Uds]")
    a.rename_column("Ciudad", "City")
    a.set_filter('=[City]="madrid"')
    a.set_sort([("Total", True)])
    a.set_cell(0, "Uds", "7")               # not recorded
    assert [s["op"] for s in a.recipe] == ["cast_column", "add_formula_column", "rename_column", "set_filter", "set_sort"]
    text = recipes.to_json(a.recipe)
    b = month(5)
    assert recipes.apply(b, recipes.from_json(text)) == 5
    assert b.columns == ["City", "Importe", "Uds", "Total"]
    assert b.n_rows == 2 and b.get_block(0, 1)[0][0] == ["Madrid", "3.25", "3", "9.75"]


def test_undo_redo_keeps_recipe_in_step():
    a = month(1)
    a.add_column("x")
    a.rename_column("x", "y")
    a.undo()
    assert [s["op"] for s in a.recipe] == ["add_column"]
    a.redo()
    assert [s["op"] for s in a.recipe] == ["add_column", "rename_column"]
    a.undo()
    a.delete_columns(["x"])
    assert [s["op"] for s in a.recipe] == ["add_column", "delete_columns"]


def test_failed_step_reported_and_not_recorded():
    a = month(1)
    with pytest.raises(FormulaError):
        a.rename_column("Nope", "x")
    assert a.recipe == []
    with pytest.raises(FormulaError, match="Step 1 of 1"):
        recipes.apply(a, [{"op": "rename_column", "args": ["Nope", "x"], "kwargs": {}}])


def test_rejects_unknown_ops():
    with pytest.raises(FormulaError):
        recipes.from_json('{"format":"gigarow-recipe","steps":[{"op":"save","args":["/etc/x"]}]}')
    with pytest.raises(FormulaError):
        recipes.from_json('{"steps":[]}')


def test_recipe_on_large_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    a = month(2)
    a.add_formula_column("Dbl", "=[Uds]*2")
    a.set_sort([("Dbl", True)])
    month(3).base.drop("__rid__").write_csv(tmp_path / "m.csv")
    d = DiskDocument.open(str(tmp_path / "m.csv"))
    recipes.apply(d, recipes.from_json(recipes.to_json(a.recipe)))
    assert d.get_block(0, 1)[0][0][-1] == "8"
    assert [s["op"] for s in d.recipe] == ["add_formula_column", "set_sort"]
    d.close()
