"""Leading zeros anywhere in a file, file names with brackets, and 1,234 by the decimal sign of the computer."""
import polars as pl
import pytest

import engine
import formula
from engine import Document, LoadOptions, read_table
from largefile import DiskDocument

FAR = 250_000            # far beyond the rows that are looked at to find the types


def _both(path, opts=None):
    """(types, last row as text, rows) of a file in normal and in large-file mode."""
    df, _ = read_table(str(path), opts)
    d = DiskDocument.open(str(path), opts)
    try:
        last = d.get_block(d.total_rows - 1, 1)[0][0]
        disk = ([d.schema[c] for c in d.columns], [str(x) for x in last], d.total_rows)
    finally:
        d.close()
    return (list(df.dtypes), [str(x) for x in df.row(-1)], df.height), disk


@pytest.mark.parametrize("enc", ["utf-8", "cp1252", "utf-16"])
def test_first_leading_zero_far_down(tmp_path, enc):
    p = tmp_path / "zip.csv"
    p.write_text("zip;n;name\n" + "90210;1;ñ\n" * FAR + "01234;2;ü\n", encoding=enc)
    for types, last, n in _both(p):
        assert (types, last, n) == ([pl.String, pl.Int64, pl.String], ["01234", "2", "ü"], FAR + 1)


def test_plain_numbers_stay_numbers_in_their_order(tmp_path):
    p = tmp_path / "n.csv"
    rows = [(i, (i * 7919) % 100_003, i / 4) for i in range(FAR)]
    p.write_text("i,a,b\n" + "".join(f"{i},{a},{b}\n" for i, a, b in rows))
    df, _ = read_table(str(p))
    assert df.dtypes == [pl.Int64, pl.Int64, pl.Float64] and df.rows() == rows


def test_zeros_that_are_no_codes(tmp_path):
    p = tmp_path / "z.csv"
    p.write_text("a,b\n0,-5\n10,0\n,7\n")
    for types, _last, _n in _both(p):
        assert types == [pl.Int64, pl.Int64]


def test_late_code_with_decimal_comma(tmp_path):
    p = tmp_path / "d.csv"
    p.write_text("zip;n\n" + "90210;1,5\n" * FAR + "01234;2,5\n")
    for types, last, _n in _both(p, LoadOptions(decimal_comma=True)):
        assert (types, last) == ([pl.String, pl.Float64], ["01234", "2.5"])


def test_clipboard_keeps_a_late_code():
    import getdata
    df = getdata.parse_clipboard("zip\tn\n" + "90210\t1\n" * 20_000 + "01234\t2")
    assert df.row(-1) == ("01234", 2)


def test_first_row_as_headers_keeps_codes():
    d = Document(pl.DataFrame({"c1": ["zip", "90210", "01234"], "c2": ["n", "1", "2"]}))
    d.first_row_as_headers()
    assert d.base["zip"].to_list() == ["90210", "01234"] and d.base["n"].to_list() == [1, 2]


@pytest.mark.parametrize("name", ["sales [2024].csv", "a [1-3].csv", "sales [2024].parquet"])
def test_brackets_in_a_file_name(tmp_path, name):
    p = tmp_path / name
    df = pl.DataFrame({"a": [3, 1, 2]})
    df.write_parquet(p) if name.endswith("parquet") else p.write_text("a\n3\n1\n2\n")
    assert read_table(str(p))[0]["a"].to_list() == [3, 1, 2]
    d = DiskDocument.open(str(p))
    d.set_sort([("a", False)])
    out = tmp_path / "out [1].csv"
    d.save(str(out))
    d.close()
    assert out.read_text().split() == ["a", "1", "2", "3"]


# ---------------------------------------------------------------- 1,234
@pytest.mark.parametrize("comma, want", [(False, 1234), (True, 1.234)])
def test_typed_number_by_decimal_sign(monkeypatch, comma, want):
    monkeypatch.setattr(formula, "DECIMAL_COMMA", comma)
    d = Document(pl.DataFrame({"a": [5, 6]}))
    d.set_cell(0, "a", "1,234")
    d.commit()
    assert d.base["a"].to_list() == [want, 6]
    assert formula.to_float("1,234") == want


@pytest.mark.parametrize("comma", [False, True])
def test_numbers_that_can_only_be_read_one_way(monkeypatch, comma):
    monkeypatch.setattr(formula, "DECIMAL_COMMA", comma)
    for text, want in {"1.5": 1.5, "2,5": 2.5, "1,234,567": 1234567, "1.234,56": 1234.56, "1,234.5": 1234.5,
                       "-12,345,678": -12345678, "0,123": 0.123}.items():
        assert formula.to_float(text) == want, text
        assert engine._coerce([text], pl.Float64)[0].to_list() == [want], text
    for text in ("1,2,3", "abc", ""):
        with pytest.raises(ValueError):
            formula.to_float(text)


def test_decimals_typed_into_whole_numbers_are_kept(monkeypatch):
    monkeypatch.setattr(formula, "DECIMAL_COMMA", False)
    for text, want in {"12%": 0.12, "5,50 €": 5.5, "300%": 3, "1.234,56": 1234.56, "1,234.5": 1234.5}.items():
        assert engine._coerce([text], pl.Int64)[0].to_list() == [want], text


@pytest.mark.parametrize("comma, want", [(False, [1234, 2.5]), (True, [1.234, 2.5])])
def test_formula_reads_text_like_typed_numbers(monkeypatch, comma, want):
    monkeypatch.setattr(formula, "DECIMAL_COMMA", comma)
    d = Document(pl.DataFrame({"t": ["1,234", "2,5"]}))
    d.add_formula_column("n", "=[t]*1")
    assert d.base["n"].to_list() == want


@pytest.mark.parametrize("kind, want", [("Integer", [1234, 1234567]), ("Decimal", [1234, 1234567])])
def test_change_type_understands_thousands(monkeypatch, kind, want):
    monkeypatch.setattr(formula, "DECIMAL_COMMA", False)
    d = Document(pl.DataFrame({"t": ["1,234", "1,234,567"]}))
    d.cast_column("t", kind)
    assert d.base["t"].to_list() == want


@pytest.mark.parametrize("sign", [".", ",", ""])
def test_decimal_sign_setting(monkeypatch, sign):
    """The setting counts, else what the computer uses. Read before anything else, so scheduled runs do the same."""
    import os

    import PySide6.QtCore as core
    import Gigarow

    class Settings:
        def __init__(self, *_a):
            pass

        def value(self, key, default=None, **_k):
            return sign if key == "decimal_sign" else default
    monkeypatch.setattr(core, "QSettings", Settings)
    monkeypatch.delenv("GR_SETTINGS_FILE", raising=False)
    for name in ("POLARS_MAX_THREADS", "GR_CACHE_DIR"):               # the function may set these too
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setenv("GIGAROW_DECIMAL", "x")
    monkeypatch.delenv("GIGAROW_DECIMAL")
    Gigarow._early_settings()
    assert os.environ["GIGAROW_DECIMAL"] == (sign or core.QLocale.system().decimalPoint())
