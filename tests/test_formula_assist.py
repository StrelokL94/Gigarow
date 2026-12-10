import os

import polars as pl
from PySide6.QtWidgets import QLineEdit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import Document  # noqa: E402
from formula_ui import FormulaAssist  # noqa: E402
from test_gui import qapp, win  # noqa: F401,E402


def _assist(cols, sheets=None, sheet_cols=None):
    e = QLineEdit()
    a = FormulaAssist(e)
    a.columns_fn = lambda: cols
    a.sheets_fn = lambda: sheets or []
    a.sheet_cols_fn = lambda n: (sheet_cols or {}).get(n, [])
    return e, a


def _shown(a, text):
    c = a._candidates(text)
    return [i[0] for i in c[2]] if c else []


def test_column_suggestions(qapp):
    e, a = _assist(["Price", "Quantity", "Unit price", "City"])
    assert _shown(a, "=[") == ["[Price]", "[Quantity]", "[Unit price]", "[City]"]
    assert _shown(a, "=[pri") == ["[Price]", "[Unit price]"]                 # starts-with first, then contains
    assert "[Price]" in _shown(a, "=Pri")                                       # no bracket needed
    assert "SUM" in _shown(a, "=su") and "[Price]" not in _shown(a, "=su")
    assert _shown(a, "=IF([Price]>3, [") == ["[Price]", "[Quantity]", "[Unit price]", "[City]"]
    assert _shown(a, '="a [') == []                                             # inside text


def test_other_sheet_suggestions(qapp):
    e, a = _assist(["sku"], ["Prices", "My sheet"], {"Prices": ["sku", "price"], "My sheet": ["x"]})
    assert "Prices!" in _shown(a, "=XLOOKUP([sku], Pri")
    assert "'My sheet'!" in _shown(a, "=XLOOKUP([sku], My")
    assert _shown(a, "=XLOOKUP([sku], Prices![") == ["[sku]", "[price]"]
    assert _shown(a, "=XLOOKUP([sku], 'My sheet'![") == ["[x]"]


def test_insert_column_and_sheet(qapp):
    e, a = _assist(["Unit price", "City"], ["Prices"], {"Prices": ["sku"]})
    e.setText("=[Uni*2")
    e.setCursorPosition(5)
    a._edited(e.text())
    a._insert("[Unit price]")
    assert e.text() == "=[Unit price]*2" and e.cursorPosition() == 13
    e.setText("=XLOOKUP(Pri")
    e.setCursorPosition(12)
    a._edited(e.text())
    a._insert("Prices!")
    assert e.text() == "=XLOOKUP(Prices![" 


def test_every_formula_editor_has_suggestions(win):
    d = Document(pl.DataFrame({"Price": [1.0], "Qty": [2.0]}))
    win.add_doc(d)
    g = win.sheet().grid
    assert g.editor.assist.columns_fn() == ["Price", "Qty"]
    assert win.formula_bar.assist.columns_fn() == ["Price", "Qty"]
    import app as A
    dlg = A.FormulaDialog(win, d)
    assert dlg.assist.columns_fn() == ["Price", "Qty"]
    dlg.formula.setText("=[Pr")
    dlg.formula.setCursorPosition(4)
    dlg.assist._edited(dlg.formula.text())
    assert "[Price]" in dlg.assist._items
