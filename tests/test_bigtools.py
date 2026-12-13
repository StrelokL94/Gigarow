import os
import datetime as dt

import polars as pl

import bigtools as B
from engine import Document
from test_gui import qapp, win  # noqa: F401


def _doc(n=10):
    return Document(pl.DataFrame({"id": list(range(n)), "g": ["a", "B", None, "a/b"] * (n // 4) + ["a"] * (n % 4),
                                  "amt": [str(i) for i in range(n)],
                                  "d": [dt.date(2026, 1, 1) + dt.timedelta(days=40 * i) for i in range(n)]}), title="t")


def test_split_rows(tmp_path):
    out = B.split_rows(_doc(10), str(tmp_path), rows=4)
    assert [os.path.basename(p) for p in out] == ["t_001.csv", "t_002.csv", "t_003.csv"]
    assert sum(pl.read_csv(p).height for p in out) == 10


def test_split_by_column_and_limit(tmp_path):
    out = B.split_by_column(_doc(12), str(tmp_path), "g", fmt="parquet")
    names = sorted(os.path.basename(p) for p in out)
    assert "a_b.parquet" in names and "(blank).parquet" in names and len(names) == 4
    assert sum(pl.read_parquet(p).height for p in out) == 12
    try:
        B.split_by_column(_doc(12), str(tmp_path / "x"), "id", max_parts=3)
        assert False
    except ValueError as e:
        assert "too many files" in str(e)


def test_join_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    other = tmp_path / "o.csv"
    pl.DataFrame({"id": [0, 1, 1, 50], "x": ["p", "q", "r", "s"]}).write_csv(other)
    r = B.join_preview(_doc(10), str(other), "id", "id", "left")
    assert r["matched"] == 2 and r["unmatched"] == 8 and r["duplicate_keys_in_other"] == 1
    assert r["result_rows"] == 11 and r["right_only_keys"] == 1 and r["sample"].height == 11 or r["sample"].height <= 15
    assert B.join_preview(_doc(10), str(other), "id", "id", "inner")["result_rows"] == 3
    assert B.join_preview(_doc(10), str(other), "id", "id", "full")["result_rows"] == 12
    assert B.join_preview(_doc(10), str(other), "id", "id", "anti")["result_rows"] == 8


def test_period_summary():
    out, bad = B.period_summary(_doc(10), "d", "Month", [("amt", "sum")], fill_gaps=True)
    assert bad == 0 and out["Rows"].sum() == 10 and "Sum of amt" in out.columns
    assert out.height >= 10
    y, _ = B.period_summary(_doc(10), "d", "Year", [("amt", "sum"), ("id", "count")])
    assert y["Rows"].sum() == 10 and y["Sum of amt"].sum() == 45


def test_name_keys_and_similar():
    k = B.name_key
    assert k("ACME & Sons Ltd.") == k("Acme and Sons, Limited") == "acme and sons"
    assert k("Müller GmbH") == k("muller") == "muller"
    assert k("The Café S.A.") == "cafe"
    d = Document(pl.DataFrame({"n": ["Acme Ltd", "ACME LIMITED", "Acme", "Zed Inc", None]}), title="n")
    g = B.similar_names(d, "n")
    assert g.height == 1 and g["Spellings"][0] == 3


def test_fuzzy_lookup():
    a = Document(pl.DataFrame({"n": ["Acme Ltd.", "Müller GmbH", "Globx Corp", "Nobody"]}), title="a")
    b = Document(pl.DataFrame({"name": ["ACME Limited", "Muller", "Globex Corp"], "id": [1, 2, 3]}), title="b")
    r = B.fuzzy_lookup(a, "n", b, "name", ["id"]).sort("Name")
    m = dict(zip(r["Name"], r["id"]))
    assert m["Acme Ltd."] == 1 and m["Müller GmbH"] == 2 and m["Globx Corp"] is None
    r2 = B.fuzzy_lookup(a, "n", b, "name", ["id"], typo_ratio=0.85)
    m2 = dict(zip(r2["Name"], r2["id"]))
    assert m2["Globx Corp"] == 3 and m2["Nobody"] is None


def test_large_document_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    from engine import LoadOptions
    n = 5000
    pl.DataFrame({"g": ["x", "y", "z"] * (n // 3) + ["x"] * (n % 3), "v": list(range(n)),
                  "d": [str(dt.date(2026, 1, 1) + dt.timedelta(days=i % 300)) for i in range(n)]}).write_csv(tmp_path / "b.csv")
    d = DiskDocument.open(str(tmp_path / "b.csv"), LoadOptions())
    out = B.split_rows(d, str(tmp_path / "o"), rows=2000)
    assert len(out) == 3 and sum(pl.read_csv(p).height for p in out) == n
    out = B.split_by_column(d, str(tmp_path / "p"), "g")
    assert sorted(os.path.basename(p) for p in out) == ["x.csv", "y.csv", "z.csv"]
    r, bad = B.period_summary(d, "d", "Month", [("v", "sum")])
    assert bad == 0 and r["Rows"].sum() == n and r["Sum of v"].sum() == sum(range(n))
    d.close()


def test_memory_warning():
    assert B.memory_warning(1000, 5, free=10 ** 9) == ""
    assert "memory" in B.memory_warning(10 ** 9, 10, free=10 ** 9)


def test_windows(win, qapp, monkeypatch, tmp_path):
    import time
    from PySide6.QtWidgets import QMessageBox
    import bigtools_ui
    win.add_doc(_doc(40))

    def wait():
        for _ in range(100):
            qapp.processEvents()
            time.sleep(0.03)

    class FakeSplit:
        def __init__(self, *a): pass
        def exec(self): return True
        def values(self): return {"by_column": False, "rows": 15, "column": "g", "fmt": "csv", "view_only": False,
                                  "folder": str(tmp_path / "sp")}
    monkeypatch.setattr(bigtools_ui, "SplitDialog", FakeSplit)
    monkeypatch.setattr("app.QDesktopServices.openUrl", lambda *a: True)
    win.split_file()
    wait()
    assert len(os.listdir(tmp_path / "sp")) == 3

    class FakePeriod:
        def __init__(self, *a): pass
        def exec(self): return True
        def values(self): return ("d", "Year", [("id", "sum")], False, False)
    monkeypatch.setattr(bigtools_ui, "PeriodDialog", FakePeriod)
    win.tabs.setCurrentIndex(0)
    win.group_by_date()
    wait()
    assert win.sheet().doc.title.startswith("By year")
    assert win.sheet().doc.n_rows >= 1


def test_join_with_preview_and_match_window(win, qapp, monkeypatch, tmp_path):
    import time
    from PySide6.QtWidgets import QMessageBox
    import app as appmod
    import bigtools_ui
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    other = tmp_path / "o.csv"
    pl.DataFrame({"id": [0, 1, 1], "x": ["p", "q", "r"]}).write_csv(other)
    win.add_doc(_doc(8))

    def wait():
        for _ in range(100):
            qapp.processEvents()
            time.sleep(0.03)

    class W:
        def __init__(self, t): self.t = t
        def currentText(self): return self.t
        def text(self): return self.t

    class FakeJoin:
        path = W(str(other))
        lkey, rkey, how = W("id"), W("id"), W("Left – keep every row of this sheet")
        def __init__(self, *a): pass
        def exec(self): return True
    monkeypatch.setattr(appmod, "JoinDialog", FakeJoin)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)
    win.join_dialog()
    wait()
    assert asked and "2 of 8 rows" in asked[0] and "repeated" in asked[0]
    assert win.sheet().doc.n_rows == 9

    class FakeMatch:
        def __init__(self, *a): pass
        def exec(self): return True
        def values(self):
            d = win.sheet().doc
            return d, "g", d, "g", [], False, True
    monkeypatch.setattr(bigtools_ui, "MatchDialog", FakeMatch)
    win.match_names()
    wait()
