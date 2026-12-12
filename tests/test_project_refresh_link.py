import time

from test_gui import qapp, win  # noqa: F401
from test_refresh_keeps import _open, _wait


def test_project_sheets_keep_the_project_after_reopen_and_refresh(win, qapp, tmp_path):
    p = tmp_path / "d.csv"
    p.write_text("a,b\n1,10\n2,20\n")
    s = _open(win, qapp, p)
    s.doc.query = {"kind": "csv", "path": str(p), "opts": {}}
    win.new_sheet()
    proj = str(tmp_path / "t.gigarow")
    win.save_project(proj)
    _wait(qapp, 60)
    while win.tabs.count():
        win.tabs.removeTab(0)
    win.open_project(proj)
    _wait(qapp, 80)
    assert win.tabs.count() == 2
    for i in range(2):
        d = win.tabs.widget(i).doc
        print(i, d.title, d.path, getattr(d, "project_path", None), getattr(d, "query", None) and d.query.get("path"))
    win.tabs.setCurrentIndex(0)
    win.getdata.refresh()
    _wait(qapp, 80)
    for i in range(2):
        d = win.tabs.widget(i).doc
        print("after", i, d.title, d.path, getattr(d, "project_path", None))
        assert d.project_path == proj
    win.update_status()
    assert "t.gigarow" in win.lbl_file.text()
