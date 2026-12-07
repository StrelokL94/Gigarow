import datetime as dt

import polars as pl
import pytest

from autofilter import EXTRA, column_values, compose, condition_for, date_presets, filters_of, one_condition
from engine import Document


def _doc():
    return Document(pl.DataFrame({
        "City": ["Madrid", "Paris", None, "madrid", "Berlin", ""],
        "Price": [10.0, 25.5, 7.0, None, 100.0, 3.0],
        "Day": [dt.date(2024, 1, 1), dt.date(2024, 2, 15), dt.date(2024, 3, 1), None, dt.date(2024, 2, 1),
                dt.date(2023, 12, 31)],
    }))


def _apply(d, cf):
    d.col_filters = cf
    d.set_filter(compose(cf, d.columns))
    return d.n_rows


def test_values_list_and_blanks():
    d = _doc()
    res = column_values(d, "City")
    assert [k for k, _, _ in res["values"]] == ["Berlin", "Madrid", "Paris", "madrid"]
    assert res["blanks"] == 2 and not res["truncated"]
    assert _apply(d, {"City": {"kind": "values", "mode": "include", "values": ["Madrid", "Paris"], "blanks": False}}) == 2
    assert _apply(d, {"City": {"kind": "values", "mode": "include", "values": ["Berlin"], "blanks": True}}) == 3
    # exclude mode keeps blanks when asked
    assert _apply(d, {"City": {"kind": "values", "mode": "exclude", "values": ["Paris"], "blanks": True}}) == 5
    assert _apply(d, {"City": {"kind": "values", "mode": "exclude", "values": ["Paris"], "blanks": False}}) == 3


def test_numbers_values_and_conditions_combine_with_and():
    d = _doc()
    keys = [k for k, _, _ in column_values(d, "Price")["values"]]
    assert "25.5" in keys
    cf = {"Price": {"kind": "custom", "cond": one_condition("Price", "number", "is greater than", "9")},
          "City": {"kind": "custom", "cond": one_condition("City", "text", "begins with", "MAD")}}
    assert _apply(d, cf) == 1                      # Madrid 10 (madrid has no price)
    where = compose({"Price": cf["Price"]}, d.columns)
    assert [k for k, _, _ in column_values(d, "City", where)["values"]] == ["Berlin", "Madrid", "Paris"]


def test_text_operators():
    d = _doc()
    for op, val, n in (("equals", "madrid", 2), ("does not equal", "madrid", 4), ("contains", "ar", 1),
                       ("does not contain", "ar", 5), ("ends with", "IN", 1)):
        assert _apply(d, {"City": {"kind": "custom", "cond": one_condition("City", "text", op, val)}}) == n, op


def test_dates_and_presets():
    d = _doc()
    assert _apply(d, {"Day": {"kind": "custom", "cond": one_condition("Day", "date", "is after", "31/01/2024")}}) == 3
    assert _apply(d, {"Day": {"kind": "custom", "cond": one_condition("Day", "date", "equals", "2024-02-15")}}) == 1
    for label, cond in date_presets("[Day]", dt.date(2024, 2, 20)):
        d.set_filter("=" + cond)        # every preset compiles
    d.set_filter("=" + dict(date_presets("[Day]", dt.date(2024, 2, 20)))["This month"])
    assert d.n_rows == 2
    with pytest.raises(ValueError):
        one_condition("Day", "date", "equals", "not a date")


def test_foreign_filter_is_kept_as_extra():
    d = _doc()
    d.set_filter("=[Price]>5")
    cf = filters_of(d)
    assert EXTRA in cf
    cf["City"] = {"kind": "values", "mode": "include", "values": ["Paris", "Berlin"], "blanks": False}
    assert _apply(d, cf) == 2
    d.clear_view()
    assert filters_of(d) == {}


def test_large_file_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
    from largefile import DiskDocument
    p = tmp_path / "x.csv"
    _doc().base.drop("__rid__").write_csv(p)
    d = DiskDocument.open(str(p))
    try:
        assert [k for k, _, _ in column_values(d, "City")["values"]] == ["Berlin", "Madrid", "Paris", "madrid"]
        assert _apply(d, {"City": {"kind": "values", "mode": "include", "values": ["Paris"], "blanks": False}}) == 1
        assert condition_for("City", {"kind": "values", "mode": "include", "values": [], "blanks": False}) == "FALSE"
    finally:
        d.close()


def test_truncation_and_search():
    d = Document(pl.DataFrame({"id": [f"k{i:05d}" for i in range(300)]}))
    r = column_values(d, "id", limit=100)
    assert r["truncated"] and len(r["values"]) == 100
    r = column_values(d, "id", search="K0029", limit=100)
    assert [k for k, _, _ in r["values"]] == [f"k0029{i}" for i in range(10)]



def test_filter_menu_closed_while_loading(win, qapp, monkeypatch):
    """Values that arrive after the filter menu was closed are ignored (crashed before)."""
    import sys
    import time
    app = qapp
    import autofilter as AF0
    slow = AF0.column_values

    def slowly(*a, **k):
        time.sleep(0.3)
        return slow(*a, **k)
    monkeypatch.setattr(AF0, "column_values", slowly)
    from engine import Document
    import autofilter as AF
    s = win.add_doc(Document(pl.DataFrame({"c": ["a", "b"] * 1000})))
    errors = []
    old = sys.excepthook
    sys.excepthook = lambda *a: errors.append(a)
    try:
        for _ in range(5):
            pop = AF.FilterPopup(win, s, 0)
            pop.close()                       # closed at once: its values are still loading
            from shiboken6 import delete
            delete(pop)
        t = time.time()
        while time.time() - t < 1.5:
            app.processEvents()
            app.sendPostedEvents(None, 0)
    finally:
        sys.excepthook = old
    assert not errors


from test_gui import qapp, win  # noqa: E402,F401
