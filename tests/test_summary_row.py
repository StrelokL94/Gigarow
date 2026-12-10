import os
import time

import polars as pl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import Document  # noqa: E402
from test_gui import qapp, win  # noqa: F401,E402


def _pump(qapp, g, key, secs=10):
    t = time.time()
    while time.time() - t < secs:
        qapp.processEvents()
        g.viewport().repaint()
        if all(c in g._sum_vals for c in key):
            return
        time.sleep(0.02)


def test_summary_row_sum_and_filter(win, qapp):
    d = Document(pl.DataFrame({"A": [1.0, 2.0, 3.0, 4.0], "T": ["x", "y", "x", ""]}))
    win.add_doc(d)
    g = win.sheet().grid
    h0 = g.hh
    win.toggle_summary_row(True)
    assert g.sbh > 0 and g.hh == g.hh0 + g.sbh and g.hh > h0
    # clicking the summary cell is a "summary" hit, not a column header
    pos = g.cell_rect(0, 0).center()
    pos.setY(g.hh0 + 3)
    assert g.hit(pos)[0] == "summary"
    g.set_summary_fn("A", "sum")
    g.set_summary_fn("T", "distinct")
    _pump(qapp, g, ["A", "T"])
    assert g._sum_vals["A"] == 10.0 and g._sum_vals["T"] == 3
    d.set_filter("=[A]>2")
    _pump(qapp, g, ["A"])
    qapp.processEvents()
    for _ in range(100):
        g.viewport().repaint(); qapp.processEvents()
        if g._sum_vals.get("A") == 7.0:
            break
        time.sleep(0.02)
    assert g._sum_vals["A"] == 7.0                       # only the rows that are shown
    win.toggle_summary_row(False)
    assert g.sbh == 0 and g.hh == g.hh0


def test_summary_state_saved_in_project(win):
    import project
    d = Document(pl.DataFrame({"A": [1.0, 2.0]}))
    win.add_doc(d)
    g = win.sheet().grid
    g.set_summary_fn("A", "avg")
    st = project.sheet_state(win.sheet())
    assert st["summary"] == {"A": "avg"}
