import threading
import time

import polars as pl

from engine import Document
from test_gui import qapp, win  # noqa: F401


def _wait(qapp, cond, secs=20):
    t = time.time()
    while time.time() - t < secs:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_background_task_keeps_other_sheets_usable(win, qapp):
    a = win.add_doc(Document(pl.DataFrame({"x": [1, 2, 3], "y": [None, None, None]}), title="busy"))
    b = win.add_doc(Document(pl.DataFrame({"x": [1, 2, 3]}), title="free"))
    gate = threading.Event()
    done = []
    win.tabs.setCurrentWidget(a)
    win.run_task("Slow work…", lambda: gate.wait(10) and 7, done.append, background=a.doc)
    qapp.processEvents()
    assert win.busy_with(a.doc) and win.bg_box.isVisible()
    win.edit_cells(a, [(0, "x", "99")])                      # the busy sheet cannot be changed
    assert a.doc.base["x"][0] == 1
    win.tabs.setCurrentWidget(a)
    n = a.doc.n_cols
    win.actions["delete_col"].trigger()
    assert a.doc.n_cols == n
    win.close_tab(win.tabs.indexOf(a))
    assert win.tabs.indexOf(a) >= 0
    win.tabs.setCurrentWidget(b)                              # another sheet still works
    win.edit_cells(b, [(0, "x", "42")])
    b.doc.commit()
    assert b.doc.base["x"][0] == 42
    win.run_task("Another…", lambda: 1, done.append)          # one task at a time: politely refused
    gate.set()
    assert _wait(qapp, lambda: done == [7])
    assert not win._busy and not win.bg_box.isVisible()
    win.tabs.setCurrentWidget(a)
    win.edit_cells(a, [(0, "x", "99")])
    a.doc.commit()
    assert a.doc.base["x"][0] == 99


def test_formula_on_a_big_sheet_runs_in_the_background(win, qapp):
    n = 250_000
    s = win.add_doc(Document(pl.DataFrame({"v": list(range(n)), "w": pl.Series([None] * n, dtype=pl.Int64)}),
                             title="big"))
    win.edit_cells(s, [(0, "w", "=SUM(A:A)")])
    assert _wait(qapp, lambda: not win._busy)
    assert s.doc.base["w"][0] == sum(range(n))
