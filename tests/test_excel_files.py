"""Excel files: what comes in is what the person sees in Excel, and what goes out shows the same there."""
import datetime as dt

import polars as pl
import pytest

import excel_io
from engine import Document
from largefile import DiskDocument

openpyxl = pytest.importorskip("openpyxl")


def workbook(path, rows, title="Data"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    wb.save(path)
    return str(path)


def cells(path, sheet=0, values=True):
    ws = openpyxl.load_workbook(path, data_only=values).worksheets[sheet]
    return [[c.value for c in r] for r in ws.iter_rows()]


# ------------------------------------------------------------------ reading
def test_a_text_far_down_in_a_column_of_numbers_is_kept(tmp_path):
    p = workbook(tmp_path / "a.xlsx", [["No"]] + [[i] for i in range(3000)] + [["see note"]])
    df = excel_io.read_sheets(p)["Data"]
    assert df.height == 3001 and df["No"].dtype == pl.String and df["No"][-1] == "see note" and df["No"][5] == "5"


def test_times_dates_and_missing_titles(tmp_path):
    p = workbook(tmp_path / "a.xlsx", [["When", None, "Day", "Column2"],
                                       [dt.time(8, 30), 1.0, dt.datetime(2024, 1, 31), "x"],
                                       [dt.time(17, 0), 2.0, dt.datetime(2024, 2, 1), "y"]])
    df = excel_io.read_sheets(p)["Data"]
    assert df["When"].to_list() == [dt.time(8, 30), dt.time(17, 0)]
    assert df["Day"].to_list() == [dt.date(2024, 1, 31), dt.date(2024, 2, 1)]
    assert len({c.lower() for c in df.columns}) == 4 and "Column2" in df.columns
    assert df.to_series(1).to_list() == [1, 2] and df.to_series(1).dtype == pl.Int64


# ------------------------------------------------------------------ writing
@pytest.mark.parametrize("large", [False, True])
def test_values_come_back_as_they_were(tmp_path, large):
    df = pl.DataFrame({
        "id": [1234567890123456789, 5], "text": ["=1+1", "http://example.com"], "code": ["007", "1e5"],
        "inf": [float("inf"), 1.5], "old": [dt.date(1850, 5, 1), dt.date(2024, 1, 31)], "at": [dt.time(8, 30), None],
        "yes": [True, False], "Text": ["", None]})
    if large:
        df.write_parquet(tmp_path / "d.parquet")
        doc = DiskDocument.open(str(tmp_path / "d.parquet"))
    else:
        doc = Document(df)
    out = str(tmp_path / "o.xlsx")
    doc.export_excel(out)
    got = cells(out)
    assert got[0] == df.columns
    assert got[1][0] == "1234567890123456789" and got[2][0] == 5          # (Excel keeps only 15 digits of a number)
    assert got[1][1:3] == ["=1+1", "007"] and got[2][1:3] == ["http://example.com", "1e5"]
    assert openpyxl.load_workbook(out).active["B2"].data_type == "s"        # a text, not a formula
    assert "DIV/0" in str(got[1][3]) and got[2][3] == 1.5
    assert got[1][4] == "1850-05-01" and got[2][4] == dt.datetime(2024, 1, 31)
    assert got[1][5] == dt.time(8, 30) and got[1][6] is True and got[1][7] is None


def test_formulas_have_their_results_in_the_file(tmp_path):
    d = Document(pl.DataFrame({"a": [2, 3], "b": ["x", None], "d": [dt.date(2024, 1, 31), None]}))
    for name, text in {"sum": "=[a]*2+1", "txt": '=[b]&"!"', "month": "=MONTH([d])", "next": "=EDATE([d],1)"}.items():
        d.add_formula_column(name, text)
    out = str(tmp_path / "o.xlsx")
    d.export_excel(out)
    live, shown = cells(out, values=False), cells(out)
    assert live[1][3] == "=A2*2+1" and shown[1][3] == 5 and shown[2][3] == 7
    assert shown[1][4] == "x!" and shown[2][4] == "!"
    assert shown[1][5] == 1 and shown[2][5] in (None, "")                   # an empty date is not January 1900
    assert shown[1][6] == dt.datetime(2024, 2, 29) and shown[2][6] in (None, "")


def test_formulas_excel_would_read_in_another_way_are_written_as_values():
    f, cols = excel_io.xlsx_formula, ["n", "t", "d"]
    sch = {"n": pl.Int64, "t": pl.String, "d": pl.Date}
    assert f("=[n]-([n]-1)", cols, sch) == "=A{r}-(A{r}-1)"
    assert f("=([n]+1)*2", cols, sch) == "=(A{r}+1)*2"
    assert f("=[t]*2", cols, sch) is None                        # numbers kept as text
    assert f("=LEN([d])", cols, sch) is None
    assert f("=ISNUMBER([t])", cols, sch) is None
    assert f("=[t]>[n]", cols, sch) is None
    assert f('=CONCAT([t],"a")', cols, sch).startswith("=_xlfn.CONCAT(")
    assert f("=IF([n]>1,[t])", cols, sch) == '=IF(A{r}>1,B{r},"")'


def test_long_texts_are_cut_with_a_note(tmp_path):
    d = Document(pl.DataFrame({"t": ["a" * 40000, "b"]}))
    d.export_excel(str(tmp_path / "o.xlsx"))
    assert len(cells(tmp_path / "o.xlsx")[1][0]) == 32767 and d.save_note
    d.set_cells([(0, "t", "short")])
    d.export_excel(str(tmp_path / "p.xlsx"))
    assert not d.save_note


def test_sheet_names_excel_accepts():
    used, names = set(), []
    for n in ("a/b:c", "A/B:C", "x" * 40, "x" * 40, "'q'", "History", ""):
        names.append(excel_io.unique_sheet_name(n, used))
        used.add(names[-1].lower())
    assert len({n.lower() for n in names}) == len(names)
    assert all(0 < len(n) <= 31 and not set(n) & set("[]:*?/\\") and not n.startswith("'") for n in names)
    assert "history" not in {n.lower() for n in names}


def test_batch_reads_every_kind_of_excel_file(tmp_path):
    import batch
    p = workbook(tmp_path / "b.xlsm", [["k"], [1], [2]])
    assert batch._open(p).n_rows == 2
    assert excel_io.is_excel("x.XLSB") and excel_io.is_excel("x.xls") and not excel_io.is_excel("x.csv")
