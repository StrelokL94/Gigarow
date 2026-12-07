"""Formulas typed in a cell and filled down must give Excel's answers, empty cells included."""
import os
import time

import polars as pl
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from test_gui import _wait, qapp, win  # noqa: F401,E402

DF = pl.DataFrame({"A": ["hello", None, "x"], "B": [1.0, None, 3.0], "C": [None, None, 5.0], "D": [None, None, None]},
                  schema_overrides={"D": pl.String})
CASES = [
    ("=B1+C1", ["1", "0", "8"]), ('=IF(A1="","empty",A1)', ["hello", "empty", "x"]), ("=LEN(A1)", ["5", "0", "1"]),
    ("=B1/C1", ["#DIV/0!", "#DIV/0!", "0.6"]), ("=SUM(B1:C1)", ["1", "0", "8"]),
    ("=AVERAGE(B1:C1)", ["1", "#DIV/0!", "4"]), ("=SUM(B$1:B1)", ["1", "1", "4"]), ("=SUM(B1:B2)", ["1", "3", "3"]),
    ("=SUM(B$1:C1)", ["1", "1", "9"]), ("=SUM($B$1:$C$3)", ["9", "9", "9"]), ("=B1*2", ["2", "0", "6"]),
    ("=A1&B1", ["hello1", "", "x3"]), ("=COUNTIF(A:A,A1)", ["1", "0", "1"]), ("=ROUND(B1/3,2)", ["0.33", "0", "1"]),
    ("=MAX(B$1:B1)", ["1", "1", "3"]), ('=IF(B1>2,"big","small")', ["small", "small", "big"]),
    ("=B1=C1", ["FALSE", "TRUE", "FALSE"]), ("=SUMIF(A:A,A1,B:B)", ["1", "0", "3"]),
    ('=COUNTIFS(A:A,A1,B:B,">0")', ["1", "0", "1"]), ("=AVERAGE(B1:B2)", ["1", "3", "3"]),
    ("=MIN(B1:C1)", ["1", "0", "3"]), ("=CONCAT(A1,B1)", ["hello1", "", "x3"]),
    ('=TEXTJOIN("-",TRUE,A1:C1)', ["hello-1", "", "x-3-5"]), ('=A1&"/"&C1', ["hello/", "/", "x/5"]),
    ('=IFERROR(B1/C1,"-")', ["-", "-", "0.6"]), ("=-B1", ["-1", "0", "-3"]), ("=B1^2", ["1", "0", "9"]),
    ('=COUNTIF(B:B,">1")', ["1", "1", "1"]), ('=IF(AND(B1>0,C1>0),"both","no")', ["no", "no", "both"]),
]


@pytest.mark.parametrize("large", [False, True])
def test_filled_formulas_match_excel(win, qapp, tmp_path, monkeypatch, large):
    from engine import Document
    if large:
        monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
        from largefile import DiskDocument
        p = tmp_path / "d.csv"
        DF.write_csv(p)
    errors = []
    win.error = lambda m: errors.append(m)
    wrong = []
    for f, exp in CASES:
        doc = DiskDocument.open(str(p)) if large else Document(DF.clone(), title="t")
        s = win.add_doc(doc)
        _wait(win, qapp)
        g = s.grid
        g.set_selection((0, 3))
        win.commit_entry(f, block=False)
        _wait(win, qapp)
        g.set_selection((0, 3), (2, 3))
        win.actions["fill_down"].trigger()
        _wait(win, qapp)
        got = [g.cell_text(r, 3) for r in range(3)]
        if got != exp:
            wrong.append((f, got, exp))
    assert not errors and not wrong


def test_typing_continues_when_cell_scrolls_away(win, qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication
    from engine import Document
    s = win.add_doc(Document(pl.DataFrame({"a": list(range(5000))}), title="t"))
    g = s.grid
    g.set_selection((2, 0))
    g.start_edit("=1+")
    g.verticalScrollBar().setValue(3000)                # the cell scrolls out of view while typing
    for _ in range(5):
        qapp.processEvents()
    assert g.editor.isVisible() and g.editor_parked()
    QApplication.sendEvent(g.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_2, Qt.NoModifier, "2"))
    assert g.editor.text() == "=1+2" and not g.editor_parked()    # typing scrolled back to the cell
    QApplication.sendEvent(g.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r"))
    _wait(win, qapp)
    assert g.cell_text(2, 0) == "3"
