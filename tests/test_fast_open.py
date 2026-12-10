import os
import polars as pl
import engine
import largefile as lf


def _w(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def test_late_float_keeps_types(tmp_path):
    p = _w(tmp_path, "a.csv", b"a,b\n" + b"".join(b"%d,%d\n" % (i, i) for i in range(30000)) + b"1.5,2.5\n")
    df, info = engine.read_table(p)
    assert df.schema["a"] == pl.Float64 and df.height == 30001
    out, info = lf._convert_to_cache(p)
    assert pl.read_parquet(out)["a"].dtype == pl.Float64


def test_mixed_text_column_not_lost(tmp_path):
    p = _w(tmp_path, "m.csv", b"a,b\n" + b"".join(b"%d,1\n" % i for i in range(30000)) + b"abc,2\n")
    df, _ = engine.read_table(p)
    assert df["a"][-1] == "abc" and df.height == 30001
    out, _ = lf._convert_to_cache(p)
    d = pl.read_parquet(out)
    assert d["a"][-1] == "abc" and d.height == 30001


def test_dates_detected(tmp_path):
    p = _w(tmp_path, "d.csv", b"d,n\n" + b"".join(b"2024-01-%02d,%d\n" % (i % 28 + 1, i) for i in range(500)))
    df, _ = engine.read_table(p)
    assert df.schema["d"] == pl.Date
    out, _ = lf._convert_to_cache(p)
    assert pl.read_parquet(out).schema["d"] == pl.Date


def test_quoted_newlines_and_empty_columns(tmp_path):
    p = _w(tmp_path, "q.csv", b'a,b,c\n"l1\nl2",1,\n"x,y",2,\n')
    df, _ = engine.read_table(p)
    assert df.shape == (2, 3) and df["a"][0] == "l1\nl2"
    out, _ = lf._convert_to_cache(p)
    assert pl.read_parquet(out).height == 2
