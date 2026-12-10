import os

import polars as pl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import validation  # noqa: E402
from engine import Document  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def test_rules():
    lst = {"type": "list", "items": ["Open", "Closed"]}
    assert validation.check(lst, "open") and not validation.check(lst, "other") and validation.check(lst, "")
    whole = {"type": "whole", "min": 1, "max": 10}
    assert validation.check(whole, "5") and not validation.check(whole, "5.5") and not validation.check(whole, "11")
    assert not validation.check(whole, "abc") and validation.check(whole, "=A1+1")
    dec = {"type": "decimal", "min": 0.5, "max": None}
    assert validation.check(dec, "1,5") and not validation.check(dec, "0.1")
    assert validation.check({"type": "length", "max": 3}, "abc") and not validation.check({"type": "length", "max": 3}, "abcd")


def test_typing_is_refused_and_dropdown_value_accepted(win, qapp, monkeypatch):
    d = Document(pl.DataFrame({"status": ["Open", "Closed", "Open"], "n": [1, 2, 3]}), title="V")
    win.add_doc(d)
    errors = []
    monkeypatch.setattr(win, "error", lambda m: errors.append(m))
    validation.rules(d)["status"] = {"type": "list", "items": ["Open", "Closed", "Hold"]}
    g = win.sheet().grid
    g.set_selection((0, 0))
    assert g.validation_rect() is not None
    win.commit_entry("Nonsense")
    assert errors and "not allowed" in errors[0]
    assert g.cell_text(0, 0) == "Open"
    win.commit_entry("hold")
    _wait(win, qapp)
    assert g.cell_text(0, 0).lower() == "hold"
    g.grab()
    g.set_selection((0, 1))
    assert g.validation_rect() is None


def test_validation_on_fill_and_paste(win, qapp, monkeypatch):
    errors = []
    monkeypatch.setattr(win, "error", lambda m: errors.append(m))
    import validation
    from test_gui import _doc, _wait
    from PySide6.QtWidgets import QApplication
    s = win.add_doc(_doc())
    s.doc.validations = {"B": {"type": "whole", "min": 0, "max": 100}}
    # fill: B column 10..60 fine; a value of 500 copied down is refused and undone
    s.doc.set_cells([(0, "B", "500")])
    win.do_fill((0, 1, 0, 1), (0, 1, 3, 1))
    _wait(win, qapp)
    rows = s.doc.get_block(0, 4)[0]
    assert errors and "not allowed" in errors[-1]
    assert [r[1] for r in rows][1:] == ["20", "30", "40"]
    # paste of text into the validated column is refused
    QApplication.clipboard().setText("1\nabc\n3")
    s.grid.set_selection((0, 1))
    win.paste()
    _wait(win, qapp)
    assert s.doc.get_block(1, 1)[0][0][1] == "20"
    assert len(errors) == 2
