import os
import polars as pl
import getdata as G
from engine import LoadOptions


def _mk(tmp_path):
    # semicolon files with decimal commas; the last one is a tricky single-looking file
    rows = lambda n: "".join(f"{i};{i},5;nombre, con coma;{i*2},25\n" for i in range(n))
    for k in range(4):
        (tmp_path / f"f{k}.csv").write_text("id;precio;texto;otro\n" + rows(30 + k), encoding="utf-8")
    (tmp_path / "f9.csv").write_text("id;precio;texto;otro\n1;2,5;a, b, c, d, e;3,5\n", encoding="utf-8")
    return sorted(str(p) for p in tmp_path.glob("*.csv"))


def test_one_delimiter_for_all_files(tmp_path):
    files = _mk(tmp_path)
    df = G.combine_folder(files, "csv", None, True)
    assert df.columns == ["Source.Name", "id", "precio", "texto", "otro"]
    assert df.height == sum(1 for _ in range(0)) + 30 + 31 + 32 + 33 + 1


def test_explicit_delimiter_respected(tmp_path):
    files = _mk(tmp_path)
    df = G.combine_folder(files, "csv", LoadOptions(separator=";"), False)
    assert df.columns == ["id", "precio", "texto", "otro"]


def test_resolve_is_stable(tmp_path):
    files = _mk(tmp_path)
    assert G.resolve_folder_opts(files).separator == ";"
