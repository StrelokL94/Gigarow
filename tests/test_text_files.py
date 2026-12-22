"""Opening text files without changing what is in them: accents, UTF-16, damaged characters, codes like 01234."""
import polars as pl
import pytest

from bigtools import join_preview
from engine import BAD_CHARS_NOTE, Document, LoadOptions, read_table
from largefile import DiskDocument

LONG = 90_000            # rows of 12+ bytes: more than the 1 MB the encoding is guessed from


def _file(tmp_path, data, enc="utf-8", name="f.csv"):
    p = tmp_path / name
    p.write_bytes(data if isinstance(data, bytes) else data.encode(enc))
    return str(p)


@pytest.fixture(params=["memory", "disk"])
def open_file(request, tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
    docs = []

    def go(path, opts=None):
        if request.param == "memory":
            df, info = read_table(path, opts)
            d = Document(df, note=info["note"])
        else:
            d = DiskDocument.open(path, opts)
        docs.append(d)
        return d
    yield go
    for d in docs:
        d.close()


def _row(d, i):
    return d.get_block(i, 1)[0][0]


def test_accents_that_first_appear_far_down(open_file, tmp_path):
    d = open_file(_file(tmp_path, "name;n\r\n" + "plain text;1\r\n" * LONG + "España;2\r\n", "cp1252"))
    assert _row(d, LONG) == ["España", "2"] and d.schema["n"] == pl.Int64


def test_damaged_character_in_a_utf8_file(open_file, tmp_path):
    body = ("name;n\nEspaña;1\n" + "plain text;1\n" * LONG).encode() + b"bro\xffken;2\n" + "Köln;3\n".encode()
    d = open_file(_file(tmp_path, body))
    assert [_row(d, i)[0] for i in (0, LONG + 1, LONG + 2)] == ["España", "bro\ufffdken", "Köln"]
    assert d.load_note == BAD_CHARS_NOTE


@pytest.mark.parametrize("enc", ["utf-16", "utf-8-sig", "cp1252"])
def test_encodings_are_recognised(open_file, tmp_path, enc):
    d = open_file(_file(tmp_path, "name\tn\r\nEspaña\t1\r\nx\t2\r\n", enc))
    assert d.columns == ["name", "n"] and _row(d, 0) == ["España", "1"] and _row(d, 1) == ["x", "2"]


def test_windows_file_with_a_byte_that_does_not_exist_opens(open_file, tmp_path):
    d = open_file(_file(tmp_path, b"name,n\nEspa\xf1a,1\nx\x81y,2\n"))
    assert _row(d, 0) == ["España", "1"] and _row(d, 1)[1] == "2"


@pytest.mark.parametrize("text, opts", [
    ("plz;x\n01067;1\n80331;2\n", None),
    ("plz;x\n01067;1", None),                                  # one row, no line end
    ("plz;x\n01067;1\n;2\n", None),                            # with an empty cell
    ("plz;x\n01067;1,5\n80331;2,25\n", LoadOptions(decimal_comma=True)),
])
def test_codes_keep_their_leading_zeros(open_file, tmp_path, text, opts):
    p = _file(tmp_path, text)
    d = open_file(p, opts)
    assert d.schema["plz"] == pl.String and d.schema["x"].is_numeric()
    assert _row(d, 0)[0] == "01067"
    assert read_table(p, opts, 100)[0]["plz"][0] == "01067"            # the preview shows the same


def test_codes_are_saved_with_their_leading_zeros(open_file, tmp_path):
    d = open_file(_file(tmp_path, "zip,n\n01234,1\n90210,2\n"))
    out = tmp_path / "out.csv"
    d.save(str(out))
    assert out.read_text().split() == ["zip,n", "01234,1", "90210,2"]


def test_plain_numbers_stay_numbers(open_file, tmp_path):
    d = open_file(_file(tmp_path, "a,b,c\n0,0.5,10\n7,-0.25,20\n"))
    assert [d.schema[c] for c in "abc"] == [pl.Int64, pl.Float64, pl.Int64]


@pytest.mark.parametrize("left, right, want", [
    ("id,n\n84,1\n85,2\n", "id,c\n84.0,x\n85.5,y\n", ["x", ""]),            # whole number = decimal
    ("id,n\n01234,1\n90210,2\n", "id,c\n90210,x\n10001,y\n", ["", "x"]),    # code (text) = number
    ("id,n\ntrue,1\nfalse,2\n", "id,c\nTRUE,x\nother,y\n", ["x", ""]),
])
def test_merge_compares_keys_of_different_types_as_shown(open_file, tmp_path, left, right, want):
    d = open_file(_file(tmp_path, left))
    other = _file(tmp_path, right, name="other.csv")
    assert join_preview(d, other, "id", "id", "left")["matched"] == 1
    d.join(other, "id", "id", "left")
    assert [_row(d, i)[-1] for i in (0, 1)] == want


def test_types_found_on_several_cores_are_the_same(tmp_path, monkeypatch):
    """A large sample is looked at in parts; a line break in quotes must not cut a row in two."""
    import engine
    rows = ["a,b,c,d,e,f"] + [f'{i},{i / 4 if i > 700 else i},"x\n{i}",{"" if i < 900 else "true"},,{"n/a" if i == 990 else i}' for i in range(1000)]
    data = "\n".join(rows).encode()
    base = {"separator": ",", "has_header": True, "encoding": "utf8"}
    seen = []
    for part in (1 << 40, 500, 3000):
        monkeypatch.setattr(engine, "_PART", part)
        seen.append(engine._infer_types(data, 5000, base))
    assert seen[0] == seen[1] == seen[2]
    assert list(seen[0].values()) == [pl.Int64, pl.Float64, pl.String, pl.Boolean, pl.String, pl.String]
