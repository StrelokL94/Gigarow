"""Get Data windows must never block the program: previews and listings run in the background."""
import os
import sqlite3
import time

import polars as pl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import getdata as G  # noqa: E402
from engine import _preview_bytes, read_table  # noqa: E402
from test_gui import _wait, qapp, win  # noqa: F401,E402


def _settle(d, qapp, limit=30):
    t = time.time()
    while d.preview_busy() and time.time() - t < limit:
        qapp.processEvents()
    qapp.processEvents()
    assert not d.preview_busy()


def test_preview_reads_only_the_start(tmp_path):
    p = tmp_path / "w.csv"
    line = "1;Peña;2,5\n"
    p.write_bytes(("id;name;v\n" + line * 20000).encode("cp1252"))
    head = _preview_bytes(str(p), "windows-1252", limit=4096)
    assert head is not None and len(head) < 5000 and head.endswith(b"\n")
    assert "Peña".encode() in head                          # converted to UTF-8
    assert _preview_bytes(str(p), "windows-1252", limit=10 ** 9) is None   # small files read directly
    df, info = read_table(str(p), n_rows=50)
    assert info["encoding"] == "windows-1252" and df.height == 50 and df["name"][0] == "Peña"


def test_csv_dialog_does_not_block(win, qapp, tmp_path):
    p = tmp_path / "a.csv"
    pl.DataFrame({"a": range(1000), "b": ["x"] * 1000}).write_csv(p)
    t = time.time()
    d = G.CsvImportDialog(win, str(p))
    assert time.time() - t < 1
    _settle(d, qapp)
    assert d.table.rowCount() == G.PREVIEW_ROWS and "2 columns" in d.status.text()
    d.close()


def test_folder_dialog_background(win, qapp, tmp_path):
    for i in range(3):
        pl.DataFrame({"a": [i], "b": ["x"]}).write_csv(tmp_path / f"f{i}.csv")
    d = G.FolderDialog(win, str(tmp_path))
    _settle(d, qapp)
    assert d.files.count() == 3 and len(d.file_list()) == 3 and d.table.rowCount() == 3
    d.close()


def test_navigator_error_is_shown(win, qapp):
    def boom(_):
        raise ValueError("bad sheet")
    d = G.NavigatorDialog(win, "Navigator", ["x"], boom)
    _settle(d, qapp)
    assert "bad sheet" in d.status.text()
    d.close()


def test_closing_during_preview(win, qapp, tmp_path):
    p = tmp_path / "a.csv"
    pl.DataFrame({"a": range(10)}).write_csv(p)
    d = G.CsvImportDialog(win, str(p))
    d.close()
    d.deleteLater()
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.02)


def test_workbook_and_sqlite_flows(win, qapp, tmp_path, monkeypatch):
    xl = tmp_path / "b.xlsx"
    pl.DataFrame({"n": [1, 2, 3]}).write_excel(xl, worksheet="Uno")
    db = tmp_path / "d.db"
    con = sqlite3.connect(db)
    con.execute("create table t(x int)")
    con.execute("insert into t values (7)")
    con.commit()
    con.close()
    monkeypatch.setattr(G.NavigatorDialog, "exec", lambda self: 1)
    n = win.tabs.count()
    win.getdata.workbook(str(xl))
    _wait(win, qapp)
    _wait(win, qapp)
    assert win.tabs.count() == n + 1
    monkeypatch.setattr(G.QFileDialog, "getOpenFileName", lambda *a, **k: (str(db), ""))
    win.getdata.sqlite()
    _wait(win, qapp)
    _wait(win, qapp)
    assert win.tabs.count() == n + 2
