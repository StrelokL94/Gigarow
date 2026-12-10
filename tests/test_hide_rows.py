from test_gui import win, qapp, _doc, _wait


def _vis(s):
    return [r[0] for r in s.doc.get_block(0, s.doc.n_rows)[0]]


def test_hide_and_unhide_rows(win, qapp):
    s = win.add_doc(_doc())                       # A = 1..6
    s.grid.set_selection((1, 0), (2, 0))
    win.hide_rows()
    _wait(win, qapp)
    assert _vis(s) == ["1", "4", "5", "6"]
    s.grid.set_selection((0, 0))
    win.hide_rows()
    _wait(win, qapp)
    assert _vis(s) == ["4", "5", "6"]
    s.grid.set_selection((0, 0))                   # row 4 is first: unhide next to it → nothing adjacent hidden above? rows 1-3 hidden
    win.unhide_rows()
    _wait(win, qapp)
    assert _vis(s) == ["1", "2", "3", "4", "5", "6"]
    win.hide_rows()
    _wait(win, qapp)
    assert len(_vis(s)) == 5
    win.unhide_all_rows()
    _wait(win, qapp)
    assert len(_vis(s)) == 6


def test_hidden_rows_and_column_filter_together(win, qapp):
    import autofilter as AF
    s = win.add_doc(_doc())
    s.grid.set_selection((0, 0))
    win.hide_rows()
    _wait(win, qapp)
    cf = dict(AF.filters_of(s.doc))
    cf["A"] = {"kind": "values", "mode": "include", "values": ["1.0", "2.0", "3.0"], "blanks": False}
    win.apply_col_filters(s, cf)
    _wait(win, qapp)
    assert _vis(s) == ["2", "3"]
    win.unhide_all_rows()
    _wait(win, qapp)
    assert _vis(s) == ["1", "2", "3"]
