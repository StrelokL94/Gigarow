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


_SAFE_FUNCS = {"IF", "IFS", "SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTA", "ROUND", "ROUNDUP", "ROUNDDOWN", "ABS",
               "INT", "MOD", "POWER", "SQRT", "LEN", "UPPER", "LOWER", "PROPER", "TRIM", "LEFT", "RIGHT", "MID", "TEXT",
               "VALUE", "CONCATENATE", "CONCAT", "SUBSTITUTE", "FIND", "SEARCH", "REPT", "AND", "OR", "NOT", "IFERROR",
               "ISBLANK", "ISNUMBER", "ISTEXT", "DATE", "YEAR", "MONTH", "DAY", "WEEKDAY", "TODAY", "EDATE", "EOMONTH",
               "TRUE", "FALSE", "CEILING", "FLOOR", "SIGN", "EXP", "LN", "LOG", "LOG10", "PI", "TEXTJOIN", "ISERROR",
               "HOUR", "MINUTE", "SECOND", "NOW", "DAYS", "DATEDIF", "EXACT", "CHAR", "CODE", "N", "T", "MEDIAN"}


def xlsx_formula(text: str, columns: list) -> str | None:
    """A row-wise Gigarow formula column such as =[price]*[qty] -> an Excel formula template with {r} for the row,
    or None when it cannot be translated safely (ranges, other sheets, lookups, spills ...)."""
    import re
    t = (text or "").strip()
    if not t.startswith("="):
        return None
    body = t[1:]
    parts = re.split(r'("(?:[^"]|"")*")', body)           # keep text literals untouched
    out = []
    names = {str(c): i for i, c in enumerate(columns)}
    from formula import col_letter
    for k, p in enumerate(parts):
        if k % 2:
            out.append(p)
            continue
        if ":" in p or "!" in p or "'" in p or "{" in p or "$" in p or "@" in p:
            return None

        def ref(m):
            n = m.group(1).strip()
            if n not in names:
                raise KeyError(n)
            return f"{col_letter(names[n])}{{r}}"
        try:
            p = re.sub(r"\[([^\[\]]+)\]", ref, p)
        except KeyError:
            return None
        if re.search(r"\b[A-Za-z]{1,3}\d+\b", p.replace("{r}", "")):      # A1-style refs: row meaning differs
            return None
        for f in re.findall(r"([A-Za-z][A-Za-z0-9_.]*)\s*\(", p):
            if f.upper() not in _SAFE_FUNCS:
                return None
        out.append(p)
    return "=" + "".join(out)


def _write_plain_sheet(wb, name, columns, total, get_chunk, chunk_rows=100_000):
    """An extra worksheet with the header and the values (used when several sheets go into one workbook)."""
    bold = wb.add_format({"bold": True, "bg_color": "#E8F1FF", "border": 1})
    ws = wb.add_worksheet(name)
    ws.write_row(0, 0, [str(c) for c in columns], bold)
    ws.freeze_panes(1, 0)
    r = 1
    for start in range(0, min(total, EXCEL_MAX_ROWS - 1), chunk_rows):
        df = get_chunk(start, min(chunk_rows, EXCEL_MAX_ROWS - 1 - start, total - start))
        for row in df.iter_rows():
            for c, v in enumerate(row):
                if v is None:
                    continue
                if isinstance(v, str):
                    ws.write_string(r, c, v[:EXCEL_MAX_CHARS])
                elif isinstance(v, bool):
                    ws.write_boolean(r, c, v)
                elif isinstance(v, (int, float)):
                    ws.write_number(r, c, v)
                elif isinstance(v, _dt.datetime):
                    ws.write_datetime(r, c, v.replace(tzinfo=None), wb.add_format({"num_format": "yyyy-mm-dd hh:mm:ss"}))
                elif isinstance(v, (_dt.date, _dt.time)):
                    ws.write_datetime(r, c, v, wb.add_format({"num_format": "yyyy-mm-dd"}))
                else:
                    ws.write_string(r, c, str(v)[:EXCEL_MAX_CHARS])
            r += 1
    ws.autofilter(0, 0, max(0, r - 1), max(0, len(columns) - 1))


def unique_sheet_name(name, used):
    bad = '[]:*?/\\'
    base = "".join("_" if ch in bad else ch for ch in str(name)).strip("'") or "Sheet"
    base = base[:31]
    n, out = 2, base
    while out.lower() in used:
        suffix = f" ({n})"
        out = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(out.lower())
    return out


def write_xlsx(path: str, columns: list, total: int, get_chunk, chunk_rows: int = 100_000,
               sheet_base: str = "Sheet", formats: dict | None = None, col_styles: dict | None = None,
               cell_styles: dict | None = None, table: dict | None = None, hidden=None, widths=None,
               frozen=(0, 0), formulas: dict | None = None, extra_sheets=None) -> int:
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
    xl_formulas = {}                              # column index -> Excel formula template, for live formula columns
    for fc, ftext in (formulas or {}).items():
        if fc in columns:
            tmpl = xlsx_formula(ftext, columns)
            if tmpl:
                xl_formulas[columns.index(fc)] = tmpl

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
            ws.freeze_panes(1 + int(frozen[0] or 0), int(frozen[1] or 0))
            for ci, c in enumerate(columns):
                w = (widths or {}).get(c)
                hid = c in (hidden or ())
                if w or hid:
                    ws.set_column(ci, ci, max(2.0, round(float(w or 100) / 7.0, 1)), None, {"hidden": True} if hid else {})
            first, last = sh * per_sheet, min(total, (sh + 1) * per_sheet)
            r = 1
            for start in range(first, last, chunk_rows):
                df = get_chunk(start, min(chunk_rows, last - start))
                for row in df.iter_rows():
                    pos = first + r - 1
                    for c, v in enumerate(row):
                        sf = styled(c, pos) if (col_styles or cell_styles) else None
                        ft = xl_formulas.get(c)
                        if ft is not None:
                            ws.write_formula(r, c, ft.replace("{r}", str(r + 1)), sf or num_fmts.get(c),
                                             "" if v is None else v)
                            continue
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
        used = {w.get_name().lower() for w in wb.worksheets()}
        for nm, ecols, etotal, echunk in (extra_sheets or []):
            _write_plain_sheet(wb, unique_sheet_name(nm, used), ecols, etotal, echunk)
        wb.close()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return n_sheets
