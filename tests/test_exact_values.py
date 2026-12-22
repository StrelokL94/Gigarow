"""No digits get lost on the way: showing, converting, finding and replacing, merging columns, group by."""
import polars as pl
import pytest

from engine import Document, edit_text, exact_text, fmt_value
from grid import format_number
from largefile import DiskDocument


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


def test_large_amounts_show_their_cents():
    assert fmt_value(123456789.12) == "123456789.12"
    assert format_number(fmt_value(123456789.12), {"kind": "number", "dec": 2, "thousands": True}) == "123,456,789.12"
    assert fmt_value(0.1 + 0.2) == "0.3" and fmt_value(84.0) == "84"


def test_copied_and_edited_texts_have_all_digits():
    v = 123456789.123456
    assert float(exact_text(v)) == v and float(exact_text(1 / 3)) == 1 / 3
    assert edit_text(v) == "123456789.123456" and edit_text(0.1 + 0.2) == "0.3"


def test_long_ids_stay_exact_as_integers(make):
    d = make({"a": ["1234567890123456789", "12", "1,6"]})
    d.cast_column("a", "Integer")
    assert _col(d, "a") == [1234567890123456789, 12, 2]


def test_find_and_replace_see_the_values_as_shown(make):
    d = make({"a": [84.0, 1.5], "b": [True, False]})
    assert d.find("84", whole=True) == (0, "a") and d.find("TRUE", whole=True) == (0, "b")
    assert d.replace_all("84", "85", whole=True) == 1
    assert _col(d, "a") == [85.0, 1.5] and _col(d, "b") == [True, False]


def test_replacing_a_number_with_text_loses_nothing(make):
    d = make({"a": [10, 25, 30]})
    d.replace_all("25", "n/a", whole=True)
    assert _col(d, "a") == ["10", "n/a", "30"]


def test_replace_all_can_leave_filtered_out_rows_alone(make):
    d = make({"k": ["a", "b"], "t": ["foo", "foo"]})
    d.set_filter('=[k]="a"')
    assert d.replace_all("foo", "bar", visible_only=True) == 1
    d.set_filter(None)
    assert _col(d, "t") == ["bar", "foo"]


def test_merged_columns_use_the_shown_values(make):
    d = make({"a": [84.0, 1.5], "b": [True, False], "c": ["x", "y"]})
    d.merge_columns(["a", "b", "c"], "-", "m")
    assert _col(d, "m") == ["84-TRUE-x", "1.5-FALSE-y"]


def test_group_by_with_the_same_total_twice(make):
    d = make({"k": ["a", "b", "a"], "v": [1, 2, 3]})
    got = d.group_by(["k"], [("v", "Sum"), ("v", "Sum")])
    assert sorted(got.rows()) == [("a", 4), ("b", 2)]
