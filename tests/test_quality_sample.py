import time

import polars as pl
from PySide6.QtWidgets import QInputDialog

import analysis
from engine import Document
from test_gui import qapp, win  # noqa: F401


def _doc(n=3000):
    df = pl.DataFrame({"id": [str(i) for i in range(n)], "v": list(range(n)), "t": [" a" if i % 3 == 0 else "b" for i in range(n)],
                       "e": [None] * n, "k": ["same"] * n, "neg": [-1] * n})
    return Document(df, title="q")


def test_quality_report_finds_the_usual_problems():
    q = analysis.quality(_doc())
    notes = dict(zip(q["Column"], q["Notes"]))
    assert "numbers stored as text" in notes["id"]
    assert "extra spaces" in notes["t"]
    assert "empty column" in notes["e"]
    assert "same value" in notes["k"]
    assert "negative" in notes["neg"]
    assert notes["v"] == ""
    assert q.filter(pl.col("Column") == "t")["Distinct"].item() == 2


def test_duplicate_rows_counts_repeats():
    d = Document(pl.DataFrame({"a": [1, 1, 2, 2, 2], "b": ["x", "x", "y", "y", "z"]}), title="d")
    assert analysis.duplicate_rows(d) == 2


def test_sample_is_repeatable_and_about_the_right_size():
    d = _doc(20000)
    s1, s2 = analysis.sample(d, 1000, seed=7), analysis.sample(d, 1000, seed=7)
    assert s1.equals(s2) and 900 <= s1.height <= 1000
    assert analysis.sample(d, 5000, seed=8).equals(analysis.sample(d, 5000, seed=8))
    assert analysis.sample(_doc(500), 1000).height == 500          # fewer rows than asked: all of them


def test_quality_report_and_sample_from_the_window(win, qapp, monkeypatch):
    win.add_doc(_doc(4000))
    win.quality_report()
    for _ in range(100):
        qapp.processEvents()
        time.sleep(0.03)
    assert win.sheet().doc.title.startswith("Data quality")
    win.tabs.setCurrentIndex(0)
    monkeypatch.setattr(QInputDialog, "getInt", lambda *a, **k: (300, True))
    win.random_sample()
    for _ in range(100):
        qapp.processEvents()
        time.sleep(0.03)
    assert win.sheet().doc.title.startswith("Sample") and 250 <= win.sheet().doc.n_rows <= 300
