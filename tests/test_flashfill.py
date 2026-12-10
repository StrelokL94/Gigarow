import polars as pl
import pytest
import flashfill as FF
from test_gui import win, qapp  # noqa
from engine import Document


def _doc(names, extra=None):
    d = {"Name": names, "Out": pl.Series([None] * len(names), dtype=pl.String)}
    return Document(pl.DataFrame(d))


def _fill(doc, examples):
    for i, v in enumerate(examples):
        doc.set_cells([(i, "Out", v)])
    return FF.run(doc, 1, len(examples))


def _col(doc):
    return [r[1] for r in doc.get_block(0, doc.n_rows)[0]]


def test_first_name():
    d = _doc(["Ana Lopez", "Bob Smith", "Carl Jones", "Dan Wu"])
    _fill(d, ["Ana"])
    assert _col(d) == ["Ana", "Bob", "Carl", "Dan"]


def test_swap_and_case():
    d = _doc(["Ana Lopez", "Bob Smith", "Carl Jones"])
    _fill(d, ["Lopez, Ana"])
    assert _col(d)[1:] == ["Smith, Bob", "Jones, Carl"]
    d = _doc(["ana lopez", "bob smith"])
    _fill(d, ["ANA"])
    assert _col(d) == ["ANA", "BOB"]


def test_email_domain_and_prefix():
    d = _doc(["a@x.com", "bb@yy.org", "c@zz.net"])
    _fill(d, ["x.com"])
    assert _col(d) == ["x.com", "yy.org", "zz.net"]
    d = _doc(["12345", "67890"])
    _fill(d, ["ID-123"])
    assert _col(d)[1] == "ID-678"


def test_no_pattern_and_no_example():
    d = _doc(["Ana", "Bob"])
    with pytest.raises(ValueError):
        FF.run(d, 1, 1)
    d.set_cells([(0, "Out", "zzz")])
    with pytest.raises(ValueError):
        FF.run(d, 1, 1)


def test_gui_ctrl_e(win, qapp):
    from test_gui import _wait
    s = win.add_doc(_doc(["Ana Lopez", "Bob Smith", "Carl Jones"]))
    s.doc.set_cells([(0, "Out", "Lopez")])
    s.grid.set_selection((1, 1))
    win.actions["flash_fill"].trigger()
    _wait(win, qapp)
    assert _col(s.doc) == ["Lopez", "Smith", "Jones"]
