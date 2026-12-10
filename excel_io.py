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
               sheet_base: str = "Sheet", formats: dict | None = None, col_styles: dict | None = None,
               cell_styles: dict | None = None, table: dict | None = None) -> int:
    """Stream rows into an .xlsx file with constant memory. Files with more rows than one
    Excel sheet holds are split over several sheets. Returns the number of sheets."""
    import xlsxwriter

    if len(columns) > EXCEL_MAX_COLS:
        raise ValueError(f"Excel holds at most {EXCEL_MAX_COLS:,} columns; this table has {len(columns):,}.")
    per_sheet = EXCEL_MAX_ROWS - 1
    tmp = path + ".tmp-gigarow.xlsx"
    import xltables
    n_sheets = max(1, -(-total // per_sheet))
    xr = (table or {}).get("xrange")
    use_table = bool(table and n_sheets == 1 and 0 < total <= xltables.MAX_EXPORT_ROWS and columns
                     and xltables.valid_name(table.get("name", "")) is None
                     and (xr is not None or len({str(c).lower() for c in columns}) == len(columns)))
    t_headers = None
    if use_table and xr is not None:               # a table on part of the sheet: its first row is the header
        try:
            hrow = get_chunk(xr["row"], 1).row(0)[xr["c0"]:xr["c1"] + 1]
            t_headers = ["" if v is None else str(v) for v in hrow]
            if (any(not h for h in t_headers) or len({h.lower() for h in t_headers}) != len(t_headers)
                    or xr["nrows"] < 2 or xr["row"] + xr["nrows"] > total):
                use_table = False
        except Exception:  # noqa: BLE001
            use_table = False
    wb = xlsxwriter.Workbook(tmp, {"constant_memory": not use_table, "strings_to_formulas": False,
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
    col_styles = {columns.index(k): v for k, v in (col_styles or {}).items() if k in columns}
    cell_styles = cell_styles or {}               # {position: {column index: style}}
    fmt_cache = {}

    def styled(ci, pos, base_fmt=None):
        st = dict(col_styles.get(ci) or {})
        st.update((cell_styles.get(pos) or {}).get(ci) or {})
        if not st:
            return base_fmt
        nf = xlsx_num_format((formats or {}).get(columns[ci]))
        key = (tuple(sorted(st.items())), nf)
        f = fmt_cache.get(key)
        if f is None:
            props = {}
            if st.get("bold"):
                props["bold"] = True
            if st.get("italic"):
                props["italic"] = True
            if st.get("underline"):
                props["underline"] = 1
            if st.get("fg"):
                props["font_color"] = st["fg"]
            if st.get("bg"):
                props["bg_color"] = st["bg"]
                props["pattern"] = 1
            if st.get("align"):
                props["align"] = st["align"]
            if nf:
                props["num_format"] = nf
            f = fmt_cache[key] = wb.add_format(props)
        return f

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
                    pos = first + r - 1
                    for c, v in enumerate(row):
                        sf = styled(c, pos) if (col_styles or cell_styles) else None
                        if v is None:
                            if sf is not None:
                                ws.write_blank(r, c, None, sf)
                            continue
                        if isinstance(v, str):
                            ws.write_string(r, c, v[:EXCEL_MAX_CHARS], sf)
                        elif isinstance(v, bool):
                            ws.write_boolean(r, c, v, sf)
                        elif isinstance(v, (int, float)):
                            ws.write_number(r, c, v, sf or num_fmts.get(c))
                        elif isinstance(v, _dt.datetime):
                            ws.write_datetime(r, c, v.replace(tzinfo=None), dt_fmt)
                        elif isinstance(v, (_dt.date, _dt.time)):
                            ws.write_datetime(r, c, v)
                        else:
                            ws.write_string(r, c, str(v)[:EXCEL_MAX_CHARS], sf)
                    r += 1
            if use_table and xr is not None:
                ws.add_table(xr["row"] + 1, xr["c0"], xr["row"] + xr["nrows"], xr["c1"], {
                    "name": table["name"], "style": table.get("style") or xltables.DEFAULT_STYLE,
                    "banded_rows": bool(table.get("banded", True)),
                    "columns": [{"header": h} for h in t_headers]})
            elif use_table:
                ws.add_table(0, 0, r - 1, len(columns) - 1, {
                    "name": table["name"], "style": table.get("style") or xltables.DEFAULT_STYLE,
                    "banded_rows": bool(table.get("banded", True)),
                    "columns": [{"header": str(c)} for c in columns]})
            else:
                ws.autofilter(0, 0, max(0, r - 1), max(0, len(columns) - 1))
        wb.close()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return n_sheets
