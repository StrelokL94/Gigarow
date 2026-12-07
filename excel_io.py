"""Excel (.xlsx) import and export."""
from __future__ import annotations

import datetime as _dt
import os

import polars as pl

EXCEL_MAX_ROWS = 1_048_576          # including the header row
EXCEL_MAX_COLS = 16_384
EXCEL_MAX_CHARS = 32_767
EXCEL_EXT = (".xlsx", ".xlsm", ".xls", ".xlsb", ".ods")


def is_excel(path: str) -> bool:
    return path.lower().endswith(EXCEL_EXT)


def read_sheets(path: str) -> dict:
    """All sheets of a workbook as {sheet name: DataFrame}. Empty sheets are skipped."""
    sheets = pl.read_excel(path, sheet_id=0, infer_schema_length=10000, raise_if_empty=False)
    if isinstance(sheets, pl.DataFrame):
        sheets = {os.path.splitext(os.path.basename(path))[0]: sheets}
    return {name: df for name, df in sheets.items() if df.width > 0}


def xlsx_num_format(fmt: dict | None) -> str | None:
    """Gigarow display format -> Excel number format string."""
    if not fmt:
        return None
    k, dec = fmt.get("kind"), int(fmt.get("dec", 2))
    d = ("." + "0" * dec) if dec > 0 else ""
    if k == "number":
        return ("#,##0" if fmt.get("sep", True) else "0") + d
    if k == "currency":
        return f'#,##0{d} "€"' if fmt.get("sym", "€") == "€" else f'"{fmt.get("sym")}"#,##0{d}'
    if k == "percent":
        return f"0{d}%"
    if k == "scientific":
        return f"0{d}E+00"
    return None


def write_xlsx(path: str, columns: list, total: int, get_chunk, chunk_rows: int = 100_000,
               sheet_base: str = "Sheet", formats: dict | None = None) -> int:
    """Stream rows into an .xlsx file with constant memory. Files with more rows than one
    Excel sheet holds are split over several sheets. Returns the number of sheets."""
    import xlsxwriter

    if len(columns) > EXCEL_MAX_COLS:
        raise ValueError(f"Excel holds at most {EXCEL_MAX_COLS:,} columns; this table has {len(columns):,}.")
    per_sheet = EXCEL_MAX_ROWS - 1
    tmp = path + ".tmp-gigarow.xlsx"
    wb = xlsxwriter.Workbook(tmp, {"constant_memory": True, "strings_to_formulas": False,
                                   "strings_to_urls": False, "strings_to_numbers": False,
                                   "nan_inf_to_errors": True, "default_date_format": "yyyy-mm-dd",
                                   "use_zip64": True})
    bold = wb.add_format({"bold": True, "bg_color": "#E8F1FF", "border": 1})
    dt_fmt = wb.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"})
    num_fmts = {}
    for i, c in enumerate(columns):
        nf = xlsx_num_format((formats or {}).get(c))
        if nf:
            num_fmts[i] = wb.add_format({"num_format": nf})
    n_sheets = max(1, -(-total // per_sheet))
    try:
        for sh in range(n_sheets):
            name = sheet_base if n_sheets == 1 else f"{sheet_base} {sh + 1}"
            ws = wb.add_worksheet(name[:31])
            ws.write_row(0, 0, [str(c) for c in columns], bold)
            ws.freeze_panes(1, 0)
            first, last = sh * per_sheet, min(total, (sh + 1) * per_sheet)
            r = 1
            for start in range(first, last, chunk_rows):
                df = get_chunk(start, min(chunk_rows, last - start))
                for row in df.iter_rows():
                    for c, v in enumerate(row):
                        if v is None:
                            continue
                        if isinstance(v, str):
                            ws.write_string(r, c, v[:EXCEL_MAX_CHARS])
                        elif isinstance(v, bool):
                            ws.write_boolean(r, c, v)
                        elif isinstance(v, (int, float)):
                            ws.write_number(r, c, v, num_fmts.get(c))
                        elif isinstance(v, _dt.datetime):
                            ws.write_datetime(r, c, v.replace(tzinfo=None), dt_fmt)
                        elif isinstance(v, (_dt.date, _dt.time)):
                            ws.write_datetime(r, c, v)
                        else:
                            ws.write_string(r, c, str(v)[:EXCEL_MAX_CHARS])
                    r += 1
            ws.autofilter(0, 0, max(0, r - 1), max(0, len(columns) - 1))
        wb.close()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return n_sheets
