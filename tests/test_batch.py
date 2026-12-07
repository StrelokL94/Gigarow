import json
import os

import polars as pl

import batch


def test_run_recipe_on_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    src = tmp_path / "in"
    src.mkdir()
    pl.DataFrame({"city": [" Madrid", "Paris "], "n": [1, 2]}).write_csv(src / "a.csv")
    pl.DataFrame({"city": ["Roma"], "n": [5]}).write_csv(src / "b.csv")
    recipe = tmp_path / "r.json"
    recipe.write_text(json.dumps({"format": "gigarow-recipe", "version": 1, "steps": [
        {"op": "clean_text", "args": [["city"], "trim"], "kwargs": {}},
        {"op": "add_formula_column", "args": ["dbl", "=[n]*2"], "kwargs": {}},
        {"op": "set_filter", "args": ["=[n]>1"], "kwargs": {}}]}))
    out = tmp_path / "out" / "res_{date}.csv"
    assert batch.run(str(recipe), str(src), str(out)) == 0
    files = os.listdir(tmp_path / "out")
    df = pl.read_csv(tmp_path / "out" / files[0])
    assert df["city"].to_list() == ["Paris", "Roma"] and df["dbl"].to_list() == [4, 10]


def test_schtasks_command():
    args = batch.schtasks_args("Monthly sales", "C:\\r.json", "C:\\in", "C:\\out\\x.csv", "WEEKLY", "MON", "08:30")
    assert args[:5] == ["schtasks", "/Create", "/F", "/TN", "Gigarow\\Monthly sales"]
    assert "/D" in args and "MON" in args and "--run-recipe" in args[6]
