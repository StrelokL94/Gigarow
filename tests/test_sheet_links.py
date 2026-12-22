"""Formulas follow when rows / columns of ANOTHER sheet move, are renamed, or the sheet gets another name."""
import os
import random
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import formula  # noqa: E402
import sheetlinks  # noqa: E402
from cellrefs import RowMap, remap_columns, rename_column_refs, rename_sheet_refs  # noqa: E402
from engine import Document  # noqa: E402
from largefile import DiskDocument  # noqa: E402

INT = pl.Int64


def _make(kind, data, title, tmp_path):
    df = pl.DataFrame(data)
    if kind == "memory":
        return Document(df, title=title)
    p = tmp_path / f"{title}.parquet"
    df.write_parquet(p)
    d = DiskDocument.open(str(p))
    d.title = title
    return d


def _col(d, c):
    if d.large:
        d.stale_formulas = True
    d.recalc()
    return d.values_at(c, pl.Series(range(d.total_rows), dtype=pl.UInt32)).to_list()


def _texts(d, c):
    return [d.formula_at(i, c) for i in range(d.total_rows)]


class Pair:
    """Sheet Data, and sheet Main with formulas that read it; follow() does what the window does after a change."""

    def __init__(self, kind_x, kind_y, tmp_path):
        empty = pl.Series([None] * 5, dtype=INT)
        self.x = _make(kind_x, {"a": [1, 2, 3, 4, 5], "b": [10, 20, 30, 40, 50]}, "Data", tmp_path)
        self.y = _make(kind_y, {"k": [1, 2, 3, 4, 5], "one": empty, "fill": empty, "tot": empty}, "Main", tmp_path)

    def formulas(self):
        y = self.y
        y.set_cell(0, "one", "=Data!B3")
        y.set_cell(1, "one", "=SUM(Data!B2:B4)")
        y.set_cell(2, "one", "=Data!$B$5*A3")
        y.put_formula("fill", "=Data!B1*2", 0, pl.Series(range(5), dtype=pl.UInt32))
        y.set_cell(0, "tot", "=SUM(Data![b])")
        y.set_cell(1, "tot", "=SUM(Data!B:B)")
        return self

    def follow(self):
        return sheetlinks.follow(self.y, self.x, sheetlinks.take(self.x))


@pytest.fixture(params=[(a, b) for a in ("memory", "disk") for b in ("memory", "disk")], ids="-".join)
def pair(request, tmp_path, monkeypatch):
    p = Pair(*request.param, tmp_path)
    monkeypatch.setattr(sheetlinks, "OPEN", lambda: [p.x, p.y])
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda n: {"data": p.x, "main": p.y}.get(n.lower()))
    yield p.formulas()
    p.x.close()
    p.y.close()


START = (["=Data!B3", "=SUM(Data!B2:B4)", "=Data!$B$5*A3", None, None],
         ["=Data!B1*2", "=Data!B2*2", "=Data!B3*2", "=Data!B4*2", "=Data!B5*2"])


def test_inserted_row(pair):
    pair.x.insert_rows(2, 1)
    pair.follow()
    assert _texts(pair.y, "one")[:3] == ["=Data!B4", "=SUM(Data!B2:B5)", "=Data!$B$6*A3"]
    assert _texts(pair.y, "fill") == ["=Data!B1*2", "=Data!B2*2", "=Data!B4*2", "=Data!B5*2", "=Data!B6*2"]
    assert _col(pair.y, "one")[:3] == [30, 90, 150]
    assert _col(pair.y, "fill") == [20, 40, 60, 80, 100]


def test_deleted_row_and_undo(pair):
    pair.x.delete_rows([2])
    pair.follow()
    assert _texts(pair.y, "one")[:3] == ["=Data!#REF!", "=SUM(Data!B2:B3)", "=Data!$B$4*A3"]
    assert _texts(pair.y, "fill")[2:4] == ["=Data!#REF!*2", "=Data!B3*2"]
    assert _col(pair.y, "one")[:3] == [None, 60, 150]                 # not the number of the deleted row
    assert _col(pair.y, "fill") == [20, 40, None, 80, 100]
    pair.x.undo()
    pair.follow()
    assert (_texts(pair.y, "one"), _texts(pair.y, "fill")) == START   # also the #REF! ones are back
    assert _col(pair.y, "fill") == [20, 40, 60, 80, 100]
    pair.x.redo()
    pair.follow()
    assert _texts(pair.y, "one")[0] == "=Data!#REF!"


def test_several_changes_at_once_are_followed_in_order(pair):
    pair.x.insert_rows(0, 2)
    pair.x.delete_rows([3])                                          # was row 2
    pair.x.undo()
    pair.x.delete_rows([0])
    pair.follow()
    assert _texts(pair.y, "one")[0] == "=Data!B4"
    assert _col(pair.y, "one")[:3] == [30, 90, 150]


def test_columns_inserted_and_renamed(pair):
    pair.x.rename_column("b", "price")
    pair.x.add_column("new", 0)
    pair.follow()
    assert _texts(pair.y, "one")[0] == "=Data!C3"
    assert _texts(pair.y, "tot")[:2] == ["=SUM(Data![price])", "=SUM(Data!C:C)"]
    assert _col(pair.y, "tot")[:2] == [150, 150]
    pair.x.undo()
    pair.x.undo()
    pair.follow()
    assert _texts(pair.y, "one") == START[0]
    assert _texts(pair.y, "tot")[:2] == ["=SUM(Data![b])", "=SUM(Data!B:B)"]


def test_undo_on_the_other_sheet_keeps_following(pair):
    """The formulas inside undo steps follow too: undoing an edit there must not bring back an old position."""
    pair.y.set_cell(4, "k", "7")
    pair.x.insert_rows(0, 1)
    pair.follow()
    pair.y.undo()
    assert _texts(pair.y, "one")[0] == "=Data!B4"
    assert _col(pair.y, "one")[0] == 30


def test_filter_and_recipe_follow(tmp_path, monkeypatch):
    x = Document(pl.DataFrame({"a": [1, 5, 9]}), title="Data")
    y = Document(pl.DataFrame({"k": [1, 5, 9]}), title="Main")
    monkeypatch.setattr(sheetlinks, "OPEN", lambda: [x, y])
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda n: {"data": x, "main": y}.get(n.lower()))
    y.set_filter("=[k]>=Data!$A$2")
    y.add_formula_column("d", "=[k]-Data!$A$3")
    x.insert_rows(0, 1)
    assert sheetlinks.follow(y, x, sheetlinks.take(x)) == (True, [])
    assert y.filter_text == "=[k]>=Data!$A$3"
    assert any("Data!$A$4" in str(st["args"]) for st in y.recipe)


def test_formulas_of_unrelated_sheets_stay(pair, monkeypatch):
    other = Document(pl.DataFrame({"a": [1, 2, 3], "b": [4, 5, 6]}), title="Other")
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda n: {"data": pair.x, "main": pair.y, "other": other}.get(n.lower()))
    pair.y.set_cell(3, "one", "=Other!B3+A5")
    pair.x.insert_rows(0, 1)
    pair.follow()
    assert _texts(pair.y, "one")[3] == "=Other!B3+A5"


def test_rows_deleted_all_over_are_reported(monkeypatch):
    n = 2000
    x = Document(pl.DataFrame({"a": list(range(n))}), title="Data")
    y = Document(pl.DataFrame({"k": [0] * n, "f": pl.Series([None] * n, dtype=INT)}), title="Main")
    monkeypatch.setattr(sheetlinks, "OPEN", lambda: [x, y])
    monkeypatch.setattr(formula, "SHEET_LOOKUP", lambda name: {"data": x, "main": y}.get(name.lower()))
    y.put_formula("f", "=Data!A1", 0, pl.Series(range(n), dtype=pl.UInt32))
    x.delete_rows(list(range(0, n, 2)))
    _changed, alone = sheetlinks.follow(y, x, sheetlinks.take(x))
    assert alone == ["f"]                                            # said, instead of thousands of single formulas
    assert len(y.regions) + len(y.formulas) == 1


def test_row_map_against_a_plain_list():
    rnd = random.Random(3)
    for _ in range(300):
        n = rnd.randint(1, 30)
        rows = list(range(n))
        if rnd.random() < .5:
            gone = sorted(rnd.sample(rows, rnd.randint(1, n)))
            rm, new = RowMap(pl.Series(gone, dtype=pl.UInt32)), [r for r in rows if r not in gone]
        else:
            at, k = rnd.randint(0, n), rnd.randint(1, 4)
            rm, new = RowMap(at=at, count=k), rows[:at] + [None] * k + rows[at:]
        want = {r: new.index(r) if r in new else None for r in rows}
        assert {r: rm.new(r) for r in rows} == want
        back = rm.inverse()
        assert all(back.new(p) == r for r, p in want.items() if p is not None)
        lo, hi = sorted(rnd.choices(rows, k=2))
        shift = [None if want[r] is None else want[r] - r for r in rows]
        assert {r for r in range(lo + 1, hi + 1) if shift[r] != shift[r - 1]} <= set(rm.breaks(lo, hi, 99))


def test_texts():
    data = lambda s: s is not None and s.lower() == "data"  # noqa: E731
    assert remap_columns("=Data!B5+B5+Data!B:B", ["a", "b"], ["x", "a", "b"], data) == "=Data!C5+B5+Data!C:C"
    assert rename_column_refs("=SUM(v)*a+Data![v]", "v", "w") == "=SUM([w])*a+Data![v]"
    assert rename_column_refs('=Data![v]&"[v]"&v', "v", "w", data) == '=Data![w]&"[v]"&v'
    assert rename_sheet_refs("=Data!A1+SUM('data'!B:B)+Data[b]+A1", {"data"}, "My data", "my_data") == \
        "='My data'!A1+SUM('My data'!B:B)+my_data[b]+A1"
    assert rename_sheet_refs("=Data!A1", {"data"}, "It's", "it_s") == "='It''s'!A1"


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_renamed_column_used_without_brackets(kind, tmp_path):
    d = _make(kind, {"a": [2, 3], "v": [10, 20]}, "s", tmp_path)
    d.add_formula_column("t", "=SUM(v)*a")
    d.rename_column("v", "w")
    assert _col(d, "t") == [60, 90]
    d.close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_formula_column_with_a_plain_cell_follows_deleted_rows(kind, tmp_path):
    d = _make(kind, {"a": [1, 2, 3], "b": [10, 20, 30]}, "s", tmp_path)
    d.add_formula_column("t", "=[a]*B3")
    assert _col(d, "t") == [30, 60, 90]
    d.delete_rows([0])
    assert _col(d, "t") == [60, 90]
    d.close()


# ---------------------------------------------------------------- in the window
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import app as A
    A.apply_theme(app, "light")
    return app


@pytest.fixture
def win(qapp, monkeypatch):
    import app as A
    monkeypatch.setattr(A.QMessageBox, "question", staticmethod(lambda *a, **k: A.QMessageBox.Yes))
    w = A.MainWindow()
    w.show()
    qapp.processEvents()
    yield w
    for i in range(w.tabs.count()):
        w.tabs.widget(i).doc.dirty = False
    w.close()


def _settle(w, qapp):
    """Let the window notice changes and finish what it calculates."""
    for _ in range(3):
        w._check_cross_sheet()
        t = time.time()
        while w._busy and time.time() - t < 60:
            qapp.processEvents()
        qapp.processEvents()


def _open(w, data, title):
    return w.add_doc(Document(pl.DataFrame(data), title=title))


def test_window_all_dependent_sheets_and_chains(win, qapp):
    a = _open(win, {"v": [1, 2, 3]}, "A")
    # opened in the "wrong" order: D reads A and C, C reads B, B reads A
    d = _open(win, {"k": [1]}, "D")
    c = _open(win, {"k": [1]}, "C")
    b = _open(win, {"k": [1]}, "B")
    b.doc.add_formula_column("t", "=SUM(A![v])")
    c.doc.add_formula_column("t", "=SUM(B![t])*10")
    d.doc.add_formula_column("t", "=SUM(C![t])+SUM(A![v])")
    _settle(win, qapp)
    assert (b.doc.base["t"][0], c.doc.base["t"][0], d.doc.base["t"][0]) == (6, 60, 66)
    a.doc.set_cell(0, "v", "11")
    a.doc.commit()
    _settle(win, qapp)
    assert (b.doc.base["t"][0], c.doc.base["t"][0], d.doc.base["t"][0]) == (16, 160, 176)


def test_window_sheets_that_read_each_other_come_to_rest(win, qapp, monkeypatch):
    a = _open(win, {"v": [1, 2]}, "A")
    b = _open(win, {"v": [3, 4]}, "B")
    a.doc.add_formula_column("t", "=SUM(B![v])")
    b.doc.add_formula_column("t", "=SUM(A![v])")
    _settle(win, qapp)
    runs, run = [], win.run_task
    monkeypatch.setattr(win, "run_task", lambda label, *x, **k: (runs.append(label), run(label, *x, **k)))
    a.doc.set_cell(0, "v", "5")
    a.doc.commit()
    for _ in range(3):
        _settle(win, qapp)
    assert b.doc.base["t"][0] == 7 and len(runs) == 1


def test_window_rows_and_undo(win, qapp):
    a = _open(win, {"v": [1, 2, 3]}, "Data")
    b = _open(win, {"k": [1]}, "Main")
    b.doc.add_formula_column("t", "=Data!A3*2")
    b.doc.dirty = False
    _settle(win, qapp)
    win.tabs.setCurrentWidget(a)
    a.doc.insert_rows(0, 1)
    win.after_change(a)
    assert b.doc.formulas["t"] == "=Data!A4*2" and b.doc.dirty
    _settle(win, qapp)
    assert b.doc.base["t"].to_list() == [6]
    win.undo()
    _settle(win, qapp)
    assert b.doc.formulas["t"] == "=Data!A3*2" and b.doc.base["t"].to_list() == [6]


def test_window_undo_shows_what_the_other_sheet_says_now(win, qapp):
    a = _open(win, {"v": [1, 2, 3]}, "Data")
    b = _open(win, {"k": [1]}, "Main")
    b.doc.add_formula_column("t", "=SUM(Data![v])")
    b.doc.set_cell(0, "k", "9")
    b.doc.commit()
    _settle(win, qapp)
    a.doc.set_cell(0, "v", "100")
    a.doc.commit()
    _settle(win, qapp)
    assert b.doc.base["t"].to_list() == [105]
    win.tabs.setCurrentWidget(b)
    win.undo()                                                       # that step was saved with the old sum
    _settle(win, qapp)
    assert b.doc.base["k"].to_list() == [1] and b.doc.base["t"].to_list() == [105]


def test_window_rename_sheet(win, qapp, monkeypatch):
    import app as A
    a = _open(win, {"v": [1, 2, 3]}, "Data")
    b = _open(win, {"k": [1]}, "Main")
    b.doc.add_formula_column("t", "=Data!A3+SUM(Data![v])+SUM(Data[v])")
    monkeypatch.setattr(A.QInputDialog, "getText", staticmethod(lambda *x, **k: ("Sales 2024", True)))
    win.rename_sheet(win.tabs.indexOf(a))                            # at once, before the window looked at the sheets
    assert b.doc.formulas["t"] == "='Sales 2024'!A3+SUM('Sales 2024'![v])+SUM(sales_2024[v])"
    a.doc.set_cell(0, "v", "11")
    a.doc.commit()
    _settle(win, qapp)
    assert b.doc.base["t"].to_list() == [3 + 16 + 16] and not b.doc.formula_errors


def test_window_large_sheet_says_press_f9(win, qapp, tmp_path):
    a = _open(win, {"v": [1, 2, 3]}, "Data")
    p = tmp_path / "big.parquet"
    pl.DataFrame({"k": [1, 2]}).write_parquet(p)
    big = win.add_doc(DiskDocument.open(str(p)))
    big.doc.add_formula_column("t", "=SUM(Data![v])")
    big.doc.commit()
    _settle(win, qapp)
    big.doc.stale_formulas = False
    a.doc.set_cell(0, "v", "11")
    a.doc.commit()
    _settle(win, qapp)
    assert big.doc.stale_formulas
    big.doc.recalc()                                                 # F9
    assert big.doc.values_at("t", pl.Series([0, 1], dtype=pl.UInt32)).to_list() == [16, 16]


def test_window_change_while_a_sheet_calculates_in_the_background(win, qapp):
    a = _open(win, {"v": [1, 2, 3]}, "Data")
    b = _open(win, {"k": [1]}, "Main")
    c = _open(win, {"k": [1]}, "Busy")
    b.doc.add_formula_column("t", "=Data!A3")
    c.doc.add_formula_column("t", "=Data!A3")
    win._busy, win._busy_doc = True, c.doc
    a.doc.insert_rows(0, 1)
    win.follow_moves()
    assert b.doc.formulas["t"] == "=Data!A4" and c.doc.formulas["t"] == "=Data!A3"
    a.doc.insert_rows(0, 1)
    win._busy, win._busy_doc = False, None
    win.follow_moves()
    assert b.doc.formulas["t"] == "=Data!A5" and c.doc.formulas["t"] == "=Data!A5"
