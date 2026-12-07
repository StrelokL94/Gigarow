import datetime as dt

import polars as pl
import pytest

import excel_io
from engine import Document


def sample(n=50):
    return pl.DataFrame({"id": list(range(n)), "name": [f"=not a formula {i}" if i == 1 else f"n{i}" for i in range(n)],
                         "price": [i * 1.5 for i in range(n)], "day": [dt.date(2024, 1, 1)] * n,
                         "ok": [i % 2 == 0 for i in range(n)], "maybe": [None if i % 3 else i for i in range(n)]})


def test_roundtrip(tmp_path):
    d = Document(sample())
    d.set_sort([("price", True)])
    p = tmp_path / "out.xlsx"
    assert d.save(str(p)) == 50
    back = excel_io.read_sheets(str(p))
    df = next(iter(back.values()))
    assert df.height == 50 and df["id"][0] == 49 and df["name"][48] == "=not a formula 1"
    assert df["day"][0] == dt.date(2024, 1, 1)


def test_split_over_sheets(tmp_path, monkeypatch):
    monkeypatch.setattr(excel_io, "EXCEL_MAX_ROWS", 21)        # 20 data rows per sheet
    d = Document(sample(50))
    p = tmp_path / "split.xlsx"
    d.save(str(p))
    sheets = excel_io.read_sheets(str(p))
    assert [s.height for s in sheets.values()] == [20, 20, 10]


def test_filtered_view_export(tmp_path):
    d = Document(sample(50))
    d.set_filter("=[ok]")
    p = tmp_path / "v.xlsx"
    assert d.save(str(p), view_only=True) == 25


def test_large_mode_export(tmp_path, monkeypatch):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    sample(300).write_csv(tmp_path / "s.csv")
    d = DiskDocument.open(str(tmp_path / "s.csv"))
    d.set_filter("=[price]>100")
    p = tmp_path / "l.xlsx"
    assert d.save(str(p), view_only=True) == 233
    assert next(iter(excel_io.read_sheets(str(p)).values())).height == 233
    d.close()


def test_read_multi_sheet(tmp_path):
    import xlsxwriter
    p = tmp_path / "m.xlsx"
    wb = xlsxwriter.Workbook(str(p))
    for name in ("Ventas", "Clientes"):
        ws = wb.add_worksheet(name)
        ws.write_row(0, 0, ["a", "b"])
        ws.write_row(1, 0, [1, "x"])
    wb.add_worksheet("Vacía")
    wb.close()
    sheets = excel_io.read_sheets(str(p))
    assert list(sheets) == ["Ventas", "Clientes"]


def test_too_many_rows_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(excel_io, "EXCEL_MAX_ROWS", 2)
    d = Document(sample(50))
    with pytest.raises(Exception):
        d.save(str(tmp_path / "x.xlsx"))


def test_number_formats_exported(tmp_path):
    import polars as pl
    from engine import Document
    from excel_io import xlsx_num_format
    assert xlsx_num_format({"kind": "currency", "dec": 2, "sym": "€"}) == '#,##0.00 "€"'
    assert xlsx_num_format({"kind": "percent", "dec": 1}) == "0.0%"
    d = Document(pl.DataFrame({"p": [0.125, 0.5]}))
    d.col_formats = {"p": {"kind": "percent", "dec": 1}}
    out = tmp_path / "f.xlsx"
    d.save(str(out))
    import zipfile
    styles = zipfile.ZipFile(out).read("xl/styles.xml").decode()
    assert "0.0%" in styles
