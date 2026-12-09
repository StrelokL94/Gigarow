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


def test_layouts_and_by_position(tmp_path):
    (tmp_path / "a.csv").write_text("id;val\n1;x\n2;y\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("ID;Value\n3;z\n", encoding="utf-8")
    (tmp_path / "c.csv").write_text("id;val;extra\n4;w;q\n", encoding="utf-8")
    files = sorted(str(p) for p in tmp_path.glob("*.csv"))
    lay = G.scan_layouts(files)
    assert len(lay) == 3
    by_name = G.combine_folder(files, "csv", None, False)
    assert set(by_name.columns) == {"id", "val", "ID", "Value", "extra"}
    pos = G.combine_folder(files, "csv", None, False, by_position=True)
    assert pos.columns == ["id", "val", "extra"] and pos.height == 4
    assert pos.filter(pl.col("id") == 3).item(0, "val") == "z"


def test_sniff_semicolon_with_commas_in_text():
    from engine import sniff_delimiter
    assert sniff_delimiter("id;p;t\n1;1,5;x, y\n2;2,5;a, b, c\n3;3,5;z\n4;4,5;k\n") == ";"
    assert sniff_delimiter("id,p,t\n1,2,3\n4,5,6\n7,8,9\n") == ","
    assert sniff_delimiter("id\tp\n1\t2\n3\t4\n5\t6\n") == "\t"


def test_trailing_delimiter_adds_no_column(tmp_path):
    (tmp_path / "a.csv").write_text("id;val;\n1;x;\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("id;val\n2;y\n", encoding="utf-8")
    files = sorted(str(p) for p in tmp_path.glob("*.csv"))
    assert G.combine_folder(files, "csv", None, False).columns == ["id", "val"]
    assert G.combine_folder_large(files, "csv", False).schema.keys() >= {"id", "val"}
