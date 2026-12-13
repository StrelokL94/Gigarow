import polars as pl

import autofilter
from engine import Document


def test_distinct_values_are_remembered_until_the_data_changes():
    d = Document(pl.DataFrame({"a": ["x", "y", "x", None], "b": [1, 2, 3, 4]}), title="t")
    calls = []
    real = autofilter._column_values
    autofilter._column_values = lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    try:
        r1 = autofilter.column_values(d, "a")
        r2 = autofilter.column_values(d, "a")
        assert r1 == r2 and len(calls) == 1, "second call comes from the memory"
        assert [v[1] for v in r1["values"]] == ["x", "y"] and r1["blanks"] == 1
        d.set_cell(1, "a", "z")
        r3 = autofilter.column_values(d, "a")
        assert len(calls) == 2 and [v[1] for v in r3["values"]] == ["x", "z"], "an edit makes it recount"
        autofilter.column_values(d, "a", search="z")
        assert len(calls) == 3
    finally:
        autofilter._column_values = real
