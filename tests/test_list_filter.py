import polars as pl
from test_gui import _wait, win, qapp  # noqa
import autofilter as AF
from engine import Document


def _d():
    return Document(pl.DataFrame({"Name": ["Ana", "Bob ", "carl", "Dan", None, "Eve"],
                                  "N": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]}))


def test_list_filter_text_and_numbers():
    d = _d()
    cond = 'INLISTI([Name], "ana", "BOB", "Eve")'
    d.set_filter("=" + cond)
    assert d.n_rows == 3
    d2 = _d()
    d2.set_filter('=INLISTI([N], "1", "3.0", "6")')
    assert d2.n_rows == 3


def test_list_dialog_parse_and_popup(win, qapp):
    s = win.add_doc(_d())
    dlg = AF.ListFilterDialog(win, "Name")
    dlg.box.setPlainText("ana\r\ncarl\t\n\n Dan \nANA")
    vals, _ = dlg.values()
    assert vals == ["ana", "carl", "Dan"]
    win.apply_col_filters(s, {"Name": {"kind": "custom", "cond": 'INLISTI([Name], "ana", "carl", "Dan")',
                                       "label": "List (3 values)"}})
    _wait(win, qapp)
    assert s.doc.n_rows == 3
    p = AF.FilterPopup(win, s, 0)
    assert p.list_btn.text().endswith("✓")
    p.close()
