"""Large-file (disk) mode must give the same results as the in-memory mode."""
import os

import polars as pl
import pytest

from engine import ROWS_COL, Document, read_table


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
    from largefile import DiskDocument
    n = 5000
    df = pl.DataFrame({
        "id": list(range(n)),
        "city": [["Madrid", "Sevilla", "Bilbao", None][i % 4] for i in range(n)],
        "price": [float((i * 37) % 1000) / 10 for i in range(n)],
        "qty": [i % 9 for i in range(n)],
    })
    p = tmp_path / "data.csv"
    df.write_csv(p)
    mem = Document.open(str(p))
    disk = DiskDocument.open(str(p))
    yield mem, disk, tmp_path
    disk.close()


def block(d, off=0, n=50):
    return d.get_block(off, n)[0]


def same(a, b, n=60):
    assert a.n_rows == b.n_rows
    assert a.columns == b.columns
    assert block(a, 0, n) == block(b, 0, n)
    last = max(0, a.n_rows - n)
    assert block(a, last, n) == block(b, last, n)


def both(m, d, name, *args):
    ra = getattr(m, name)(*args)
    rb = getattr(d, name)(*args)
    return ra, rb


def test_open_and_page(pair):
    m, d, _ = pair
    same(m, d)
    assert block(d, 2500, 3) == block(m, 2500, 3)


def test_sort_filter_parity(pair):
    m, d, _ = pair
    both(m, d, "set_sort", [("city", False), ("price", True)])
    same(m, d)
    both(m, d, "set_filter", '=AND([qty]>3, [city]<>"bilbao")')
    same(m, d)
    both(m, d, "clear_view")
    same(m, d)


def test_external_sort_many_buckets(pair, monkeypatch):
    import largefile
    m, d, _ = pair
    monkeypatch.setattr(largefile, "available_ram_bytes", lambda: 1)   # force tiny buckets
    monkeypatch.setattr(largefile.math, "ceil", largefile.math.ceil)
    both(m, d, "set_sort", [("price", False), ("id", True)])
    same(m, d, 200)


def test_edits_formulas_and_recalc(pair):
    m, d, _ = pair
    both(m, d, "add_formula_column", "total", "=[price]*[qty]")
    both(m, d, "add_formula_column", "share", "=[qty]/SUM([qty])")
    same(m, d)
    both(m, d, "set_cell", 3, "qty", "100")
    assert block(d, 3, 1)[0][3] == "100"
    d.commit()
    m.commit()
    same(m, d)
    assert block(d, 3, 1)[0][4] == block(m, 3, 1)[0][4]


def test_edit_in_sorted_view_maps_to_right_row(pair):
    m, d, _ = pair
    both(m, d, "set_sort", [("price", True)])
    both(m, d, "set_cell", 0, "city", "Zaragoza")
    d.commit()
    m.commit()
    both(m, d, "clear_view")
    same(m, d, 5000)


def test_rows_and_columns(pair):
    m, d, _ = pair
    both(m, d, "delete_rows", [0, 5, 7])
    same(m, d)
    both(m, d, "insert_rows", m.n_rows)
    same(m, d)
    both(m, d, "add_column", "notes", 1)
    both(m, d, "rename_column", "price", "precio")
    both(m, d, "move_column", "precio", 0)
    both(m, d, "cast_column", "qty", "Text")
    same(m, d)
    both(m, d, "delete_columns", ["notes"])
    a, b = both(m, d, "remove_duplicates", ["city"])
    assert a == b
    same(m, d)


def test_undo_redo(pair):
    m, d, _ = pair
    d.set_sort([("price", True)])
    d.delete_rows([0])
    assert d.total_rows == 4999
    d.undo()
    assert d.total_rows == 5000
    d.undo()
    assert d.sort_spec == []
    d.redo()
    assert d.sort_spec == [("price", True)]


def test_find_replace_stats_group_chart(pair):
    m, d, _ = pair
    assert m.find("Bilbao") == d.find("Bilbao")
    assert m.find("bilbao", 2, "city") == d.find("bilbao", 2, "city")
    assert m.count_matches("Sev") == d.count_matches("Sev")
    a, b = both(m, d, "replace_all", "Sevilla", "SVQ")
    assert a == b
    same(m, d)
    assert m.column_stats("price")[0] == pytest.approx(d.column_stats("price")[0], rel=1e-9)
    ga = m.group_by(["city"], [("price", "Sum"), (ROWS_COL, "Count")])
    gb = d.group_by(["city"], [("price", "Sum"), (ROWS_COL, "Count")])
    assert ga["city"].to_list() == gb["city"].to_list() and ga["Rows"].to_list() == gb["Rows"].to_list()
    assert ga["Sum of price"].to_list() == pytest.approx(gb["Sum of price"].to_list(), rel=1e-9)
    xa, ya, _ = m.chart_data("city", "price", "Sum", "Bar")
    xb, yb, _ = d.chart_data("city", "price", "Sum", "Bar")
    assert xa == xb and ya == pytest.approx(yb, rel=1e-9)


def test_lookup_and_preview(pair):
    m, d, _ = pair
    f = "=XLOOKUP([id]+1,[id],[city],\"none\")"
    assert m.preview_formula(f, 10)[0] == d.preview_formula(f, 10)[0]


def test_save_parity(pair):
    m, d, tmp = pair
    both(m, d, "set_sort", [("price", True)])
    both(m, d, "set_filter", "=[qty]>2")
    both(m, d, "set_cell", 0, "city", "edited")
    m.save(str(tmp / "m.csv"))
    d.save(str(tmp / "d.csv"))
    assert read_table(str(tmp / "m.csv"))[0].equals(read_table(str(tmp / "d.csv"))[0])
    m.save(str(tmp / "mv.csv"), view_only=True, separator=";", excel_bom=True)
    d.save(str(tmp / "dv.csv"), view_only=True, separator=";", excel_bom=True)
    assert open(tmp / "mv.csv", "rb").read() == open(tmp / "dv.csv", "rb").read()


def test_merge(pair):
    m, d, tmp = pair
    pl.DataFrame({"city": ["Madrid", "Bilbao"], "region": ["MD", "PV"]}).write_csv(tmp / "r.csv")
    a, b = both(m, d, "join", str(tmp / "r.csv"), "city", "city", "left")
    assert a == b
    same(m, d)


def test_latin1_large(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    p = tmp_path / "es.csv"
    p.write_bytes("Ciudad;Importe\nMálaga;1,5\nCórdoba;2,25\n".encode("cp1252"))
    from engine import LoadOptions
    d = DiskDocument.open(str(p), LoadOptions(decimal_comma=True))
    assert block(d) == [["Málaga", "1.5"], ["Córdoba", "2.25"]]


def test_temp_files_cleaned(pair):
    m, d, tmp = pair
    for i in range(6):
        d.set_sort([("price", i % 2 == 0)])
    d.close()
    left = [f for f in os.listdir(tmp / "cache") if not f.startswith("src-")]
    assert left == []


def test_fill_parity(pair):
    import fill
    m, d, _ = pair
    for doc in (m, d):
        doc.add_column("calc")
        doc.add_column("lbl")
        doc.set_cell(0, "calc", "=C1*D1+SUM(D$1:D1)")
        fill.fill(doc, (0, 4, 0, 4), (0, 4, 299, 4))          # first 300 rows
        doc.set_cells([(0, "lbl", "Item 1")])
        fill.fill(doc, (0, 5, 0, 5), (0, 5, 9, 5))
        doc.commit()
    same(m, d)
    assert d.formula_at(10, "calc") == "=C11*D11+SUM(D$1:D11)"
    assert block(d, 9, 1)[0][5] == "Item 10"


def test_fill_whole_column_and_edit_parity(pair):
    import fill
    m, d, _ = pair
    for doc in (m, d):
        doc.add_column("t")
        doc.set_cell(0, "t", "=C1*2")
        fill.fill(doc, (0, 4, 0, 4), (0, 4, doc.n_rows - 1, 4))
        doc.set_cell(7, "t", "x")                                # overwrite one cell
        doc.set_cell(3, "qty", "100")
        doc.commit()
    same(m, d)
    assert d.formula_at(7, "t") is None and d.formula_at(3, "t") == "=C4*2"
    assert block(d, 3, 1)[0][4] == "22.2"            # price of row 4 (11.1) * 2


def test_move_columns_block_large(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
    from largefile import DiskDocument
    p = tmp_path / "m.csv"
    pl.DataFrame({"a": [1, 2], "b": [3, 4], "c": [5, 6]}).write_csv(p)
    d = DiskDocument.open(str(p))
    try:
        d.move_columns(["a", "b"], 1)
        assert d.columns == ["c", "a", "b"]
        assert d.get_block(0, 1)[0][0] == ["5", "1", "3"]
        d.undo()
        assert d.columns == ["a", "b", "c"]
    finally:
        d.close()


def test_text_in_number_column_then_formula_and_insert(tmp_path, monkeypatch):
    """Typing text into a number column, then a formula using it / inserting rows (crashed in large mode)."""
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "cache"))
    import fill
    from engine import Document
    from largefile import DiskDocument
    p = tmp_path / "t.csv"
    pl.DataFrame({"id": [1, 2, 3, 4], "x": ["a", "b", "c", "d"]}).write_csv(p)
    out = []
    for D in (Document, DiskDocument):
        d = D.open(str(p))
        d.add_column("t")
        d.set_cell(1, "id", "abc")
        d.set_cell(0, "t", "=A1*2")
        fill.fill(d, (0, 2, 0, 2), (0, 2, d.n_rows - 1, 2))
        d.commit()
        assert d.insert_rows(2, 2) == 2
        d.commit()                                   # F9: large mode recalculates formulas here
        out.append([r[:3] for r in d.get_block(0, 6)[0]])
    assert out[0] == out[1]
    assert out[1][:3] == [["1", "a", "2"], ["abc", "b", ""], ["", "", "0"]] and out[1][4] == ["3", "c", "6"]
