"""Dates as people write them, series of the fill handle, and cells cut on one sheet and pasted on another."""
import datetime as dt
import os
import time

import polars as pl
import pytest

import fill
import formula
from engine import Document
from largefile import DiskDocument

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from test_gui import qapp, win  # noqa: F401,E402

D = dt.date


@pytest.fixture(params=["memory", "disk"])
def open_as(request, tmp_path):
    docs = []

    def new(data):
        p = str(tmp_path / f"f{len(docs)}.{'csv' if isinstance(data, list) else 'parquet'}")
        if isinstance(data, list):
            with open(p, "w", encoding="utf-8") as f:
                f.write("d,n\n" + "\n".join(f"{x},{i}" for i, x in enumerate(data)))
        else:
            pl.DataFrame(data).write_parquet(p)
        docs.append((Document if request.param == "memory" else DiskDocument).open(p))
        return docs[-1]
    yield new
    for d in docs:
        d.close()


def values(d, col):
    d.commit()
    return (d._plan().collect() if d.large else d.base)[col].to_list()


@pytest.mark.parametrize("texts, want", [
    (["31/01/24", "01/02/24"], [D(2024, 1, 31), D(2024, 2, 1)]),                      # not the year 24
    (["31.01.24", "01.02.24"], [D(2024, 1, 31), D(2024, 2, 1)]),
    (["01/31/24", "02/01/24"], [D(2024, 1, 31), D(2024, 2, 1)]),                      # month first
    (["02/01/2024", "02/03/2024", "01/31/2024"], [D(2024, 2, 1), D(2024, 2, 3), D(2024, 1, 31)]),
    (["1/31/2024 3:04 PM", "2/1/2024 11:00 AM"], [dt.datetime(2024, 1, 31, 15, 4), dt.datetime(2024, 2, 1, 11)]),
    (["31/01/35", "31/01/29"], [D(1935, 1, 31), D(2029, 1, 31)]),                     # two digits, like Excel
    (["1.5.2", "10.6.10"], ["1.5.2", "10.6.10"]),                                     # versions
    (["1.5.20", "10.6.21"], ["1.5.20", "10.6.21"]),
    (["31/01/2024", "01/31/2024"], ["31/01/2024", "01/31/2024"]),                     # no order fits both: left alone
])
def test_dates_of_a_text_file(open_as, texts, want):
    assert values(open_as(texts), "d") == want


def test_the_order_shows_far_down_in_the_file(open_as):
    d = open_as(["02/01/2024"] * 700 + ["01/31/2024"])
    got = values(d, "d")
    assert got[0] == D(2024, 2, 1) and got[-1] == D(2024, 1, 31)
    assert values(open_as(["02/01/24"] * 700 + ["unknown"]), "d")[-1] == "unknown"


def test_order_of_this_computer_when_the_values_do_not_tell(open_as, monkeypatch):
    texts = ["02/01/2024", "02/03/2024"]
    assert values(open_as(texts), "d") == [D(2024, 1, 2), D(2024, 3, 2)]
    monkeypatch.setattr(formula, "DAY_FIRST", False)
    assert values(open_as(texts), "d") == [D(2024, 2, 1), D(2024, 2, 3)]


WRITTEN = {"31/01/24": D(2024, 1, 31), "1/2/99": D(1999, 2, 1), "2024-1-5": D(2024, 1, 5), "20240131": D(2024, 1, 31),
           "Jan 5, 2024": D(2024, 1, 5), "5-Jan-24": D(2024, 1, 5), "3. März 2024": D(2024, 3, 3), "5 de enero de 2024": D(2024, 1, 5),
           "14 juillet 2024": D(2024, 7, 14), "31/01/2024 10:30": D(2024, 1, 31), "2024-01-05T10:30:00Z": D(2024, 1, 5),
           "1.5.2": None, "13/13/24": None, "29/2/2023": None, "12 Market 24": None, "Mayonnaise 2024": None, "": None}


def test_change_type_to_date_and_datevalue(open_as):
    d = open_as({"t": list(WRITTEN)})
    d.add_formula_column("v", "=DATEVALUE([t])")
    d.add_formula_column("y", "=YEAR([t])")
    assert values(d, "v") == list(WRITTEN.values())
    assert values(d, "y") == [v and v.year for v in WRITTEN.values()]
    e = open_as({"t": list(WRITTEN)})
    e.cast_column("t", "Date")
    assert values(e, "t") == list(WRITTEN.values())
    us = open_as({"t": ["02/01/2024", "01/31/2024"]})
    us.cast_column("t", "Date")
    assert values(us, "t") == [D(2024, 2, 1), D(2024, 1, 31)]


def test_change_type_from_numbers(open_as):
    d = open_as({"n": [45322, 20240131, 1706700000, None]})
    d.cast_column("n", "Date")
    assert values(d, "n") == [D(2024, 1, 31)] * 3 + [None]
    e = open_as({"t": ["(1,234.50)", "12%", "1.5.2", "192.168.1.10", "1,2,3", " 7 "]})
    e.cast_column("t", "Decimal")
    assert values(e, "t") == [-1234.5, 0.12, None, None, None, 7.0]


@pytest.mark.parametrize("src, back, want", [
    ([0.1, 0.2], False, [0.3, 0.4, 0.5, 0.6, 0.7]),
    ([1.15, 1.1], False, [1.05, 1.0, 0.95, 0.9, 0.85]),
    ([1234567890123456789, 1234567890123456790], False, [1234567890123456791 + i for i in range(5)]),
    ([1, 2, 4], False, None),
    ([D(2024, 1, 1), D(2024, 2, 1)], False, [D(2024, m, 1) for m in range(3, 8)]),
    ([D(2024, 1, 31), D(2024, 2, 29)], False, [D(2024, 3, 31), D(2024, 4, 30), D(2024, 5, 31), D(2024, 6, 30), D(2024, 7, 31)]),
    ([D(2024, 1, 30), D(2024, 3, 30)], False, [D(2024, 5, 30), D(2024, 7, 30), D(2024, 9, 30), D(2024, 11, 30), D(2025, 1, 30)]),
    ([D(2020, 5, 7), D(2021, 5, 7)], True, [D(2019, 5, 7), D(2018, 5, 7), D(2017, 5, 7), D(2016, 5, 7), D(2015, 5, 7)]),
    ([D(2024, 1, 1), D(2024, 1, 8)], False, [D(2024, 1, 15), D(2024, 1, 22), D(2024, 1, 29), D(2024, 2, 5), D(2024, 2, 12)]),
    ([dt.datetime(2024, 1, 1, 8), dt.datetime(2024, 2, 1, 8)], False, [dt.datetime(2024, m, 1, 8) for m in range(3, 8)]),
    (["Item 1"], True, ["Item 0", "Item 1", "Item 2", "Item 3", "Item 4"]),
    ([D(2024, 1, 3)], True, [D(2024, 1, 2), D(2024, 1, 1), D(2023, 12, 31), D(2023, 12, 30), D(2023, 12, 29)]),
    (["Wed"], True, ["Tue", "Mon", "Sun", "Sat", "Fri"]),
    (["98765432109876543210"], False, [str(98765432109876543211 + i) for i in range(5)]),
])
def test_series(src, back, want):
    got = fill.series(src, 5, back).to_list()
    if want is None:
        assert got[0] == pytest.approx(16 / 3) and len(got) == 5
    else:
        assert got == want


def _wait(w, qapp):
    end = time.time() + 60
    while w._busy and time.time() < end:
        qapp.processEvents()
    qapp.processEvents()


def test_cut_on_one_sheet_and_paste_on_another(win, qapp):  # noqa: F811
    one = Document(pl.DataFrame({"A": [1, 2, 3], "B": ["x", "y", "z"]}), title="one")
    one.add_formula_column("C", "=[A]*2")
    a = win.add_doc(one)
    b = win.add_doc(Document(pl.DataFrame({"P": [None, None, 9], "Q": ["", "", "keep"], "R": [None, None, 7]},
                                          schema={"P": pl.Int64, "Q": pl.String, "R": pl.Int64}), title="two"))
    win.tabs.setCurrentWidget(a)
    a.grid.set_selection((0, 0), (1, 2))
    win.cut()
    win.tabs.setCurrentWidget(b)
    b.grid.set_selection((0, 0))
    win.paste()
    _wait(win, qapp)
    assert [values(b.doc, c) for c in "PQR"] == [[1, 2, 9], ["x", "y", "keep"], [2, 4, 7]]
    assert values(a.doc, "A") == [None, None, 3]
    assert [v or None for v in values(a.doc, "B")] == [None, None, "z"]
    assert not win._clip                                    # a second paste does not bring them back
    b.doc.undo()
    assert values(b.doc, "P") == [None, None, 9]
    a.doc.undo()
    assert values(a.doc, "A") == [1, 2, 3]