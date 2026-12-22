"""Excel (.xlsx) import and export."""
from __future__ import annotations

import datetime as _dt
import math
import os

import polars as pl

EXCEL_MAX_ROWS = 1_048_576          # including the header row
EXCEL_MAX_COLS = 16_384
EXCEL_MAX_CHARS = 32_767
EXCEL_EXT = (".xlsx", ".xlsm", ".xls", ".xlsb", ".ods")


def is_excel(path: str) -> bool:
    return path.lower().endswith(EXCEL_EXT)


def load_sheet(reader, name, n_rows=None) -> pl.DataFrame:
    """One sheet of an open workbook. The type of a column is decided by all of its rows: a text far down in a column
    of numbers would be lost otherwise."""
    return tidy(reader.load_sheet(name, n_rows=n_rows, schema_sample_rows=None).to_polars())


def read_sheets(path: str) -> dict:
    """All sheets of a workbook as {sheet name: DataFrame}. Empty sheets are skipped."""
    import fastexcel
    rd = fastexcel.read_excel(path)
    out = {}
    for name in rd.sheet_names:
        df = load_sheet(rd, name)
        if df.width > 0:
            out[name] = df
    return out


def tidy(df: pl.DataFrame) -> pl.DataFrame:
    """A sheet as the reader gives it -> what the person sees in Excel."""
    auto = "__UNNAMED__"
    keep = list(df.columns)
    while keep and keep[-1].startswith(auto) and df.get_column(keep[-1]).null_count() == df.height:
        keep.pop()                                      # columns at the end with a format but without any content
    df = df.select(keep)
    names, used = {}, {c.lower() for c in df.columns}
    for i, c in enumerate(df.columns):
        if c.startswith(auto):                          # no title: named like in Excel's tables
            n, k = f"Column{i + 1}", 2
            while n.lower() in used:
                n, k = f"Column{i + 1}_{k}", k + 1
            used.add(n.lower())
            names[c] = n
    return tidy_types(df.rename(names) if names else df)


def tidy_types(df: pl.DataFrame) -> pl.DataFrame:
    out = []
    for s in df.get_columns():
        t = s.dtype
        if t == pl.Null:
            s = s.cast(pl.String)
        elif isinstance(t, pl.Datetime) and s.null_count() < s.len():
            if s.max() < _dt.datetime(1900, 1, 1):      # a time without a date is a time on "day 0"
                s = s.dt.time()
            elif (s.dt.time() == _dt.time(0)).all():
                s = s.dt.date()
        elif t.is_float() and s.null_count() < s.len():
            whole = s.is_finite() & (s.abs() < 2 ** 53) & (s == s.round(0))
            if whole.all():
                s = s.cast(pl.Int64)
        elif t == pl.String:                            # dates between texts: without the "00:00:00" Excel never showed
            s = s.str.replace(r"^(\d{4}-\d\d-\d\d) 00:00:00$", "${1}")
        out.append(s)
    return pl.DataFrame(out)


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


# Functions that give the same result in Excel (row by row; compared with Excel itself). Which arguments they take
# matters: dates, texts and empty cells are not always read in the same way.
_ANY = {"IF", "IFS", "SWITCH", "CHOOSE", "IFERROR", "ISBLANK", "ISNUMBER", "ISTEXT", "ISNONTEXT", "ISLOGICAL",
        "ISERROR", "COUNT", "COUNTA", "N", "TRUE", "FALSE"}
_OF_TEXT = {"LEN", "UPPER", "LOWER", "PROPER", "TRIM", "LEFT", "RIGHT", "MID", "CONCATENATE", "CONCAT", "SUBSTITUTE",
            "FIND", "SEARCH", "REPT", "TEXTJOIN", "EXACT", "CODE", "T", "REPLACE", "CLEAN", "UNICODE"}
_OF_DATES = {"YEAR", "MONTH", "DAY", "WEEKDAY", "WEEKNUM", "ISOWEEKNUM", "EDATE", "EOMONTH", "HOUR", "MINUTE", "SECOND",
             "DAYS", "DATEDIF", "NETWORKDAYS", "WORKDAY", "YEARFRAC"}
_OF_NUMBERS = {"SUM", "AVERAGE", "MIN", "MAX", "MEDIAN", "ROUND", "ROUNDUP", "ROUNDDOWN", "TRUNC", "ABS", "INT", "MOD",
               "POWER", "SQRT", "SIGN", "EXP", "LN", "LOG", "LOG10", "PI", "CEILING", "FLOOR", "CEILING.MATH",
               "FLOOR.MATH", "MROUND", "EVEN", "ODD", "QUOTIENT", "GCD", "LCM", "FACT", "SIN", "COS", "TAN", "ASIN", "ACOS",
               "ATAN", "ATAN2", "SINH", "COSH", "TANH", "DEGREES", "RADIANS", "AND", "OR", "NOT", "XOR", "ISEVEN", "ISODD",
               "CHAR", "UNICHAR", "DATE", "TIME", "TODAY", "NOW", "VALUE", "TEXT"}
_SAFE_FUNCS = _ANY | _OF_TEXT | _OF_DATES | _OF_NUMBERS
# functions newer than Excel 2007 carry a mark in the file (without it Excel shows #NAME?)
_NEW_FUNCS = {"IFS", "CONCAT", "TEXTJOIN", "DAYS", "SWITCH", "XOR", "ISOWEEKNUM", "UNICHAR", "UNICODE",
              "CEILING.MATH", "FLOOR.MATH"}
_PRIO = {"=": 1, "<>": 1, "<": 1, ">": 1, "<=": 1, ">=": 1, "&": 2, "+": 3, "-": 3, "*": 4, "/": 4, "^": 5}


def xlsx_formula(text: str, columns: list, schema: dict | None = None, blanks=()) -> str | None:
    """A row-wise Gigarow formula column such as =[price]*[qty] -> an Excel formula template with {r} for the row,
    or None when Excel could show something else (ranges, other sheets, lookups, spills, text read as numbers ...).
    schema: the types of the columns; blanks: the ones with empty cells (Excel takes an empty date for the year 1900)."""
    from formula import Compiler, FormulaError, _Parser, col_letter, tokenize
    t = (text or "").strip()
    if not t.startswith("="):
        return None
    comp = Compiler(columns, schema or {}, "__rid__")
    place = {c: i for i, c in enumerate(comp.columns)}
    used, dates = set(), set()

    def is_col(node):
        return node[0] in ("bracket", "name")

    def cell(node):
        return f"{col_letter(place[comp.resolve(node)])}{{r}}"

    def ty(node):
        return comp.ty(node) if schema else None

    def is_text(node):
        return ty(node) == pl.String

    def is_date(node):
        x = ty(node)
        return x is not None and x.is_temporal()

    def unsure(why):
        raise FormulaError(str(why))

    def may_be_blank(node):
        return is_col(node) and comp.resolve(node) in blanks

    def operand(node, tight):
        x, p = put(node)
        return x if p >= tight else f"({x})"

    def number(node, tight):
        return unsure("text as a number") if is_text(node) else operand(node, tight)

    def piece(node, tight):                             # next to &
        if is_date(node):
            if not is_col(node) or ty(node) != pl.Date:
                unsure("date as text")
            x = f'TEXT({cell(node)},"yyyy-mm-dd")'
            used.add("TEXT")
            return f'IF({cell(node)}="","",{x})' if may_be_blank(node) else x
        return operand(node, tight)

    def put(node, top=False):
        """(Excel text, how tightly it holds together); top: the value of the cell comes from here"""
        k = node[0]
        if k == "num":
            return repr(node[1]).upper(), 7
        if k == "str":
            if "{r}" in node[1] or len(node[1]) > 255:
                unsure("text")
            return '"' + node[1].replace('"', '""') + '"', 7
        if k == "bool":
            return ("TRUE" if node[1] else "FALSE"), 7
        if is_col(node):
            x = cell(node)
            if is_date(node) and may_be_blank(node):
                dates.add(x)
            elif top and may_be_blank(node):            # an empty cell, not 0
                return f'IF({x}="","",{x})', 7
            return x, 7
        if k == "neg":
            return "-" + number(node[1], 6), 6
        if k == "bin":
            op, p = node[1], _PRIO[node[1]]
            if op == "&":
                return piece(node[2], p) + "&" + piece(node[3], p + 1), p
            if p > 1:
                return number(node[2], p) + op + number(node[3], p + 1), p
            empty = ("str", "")
            if empty not in (node[2], node[3]) and schema and is_text(node[2]) != is_text(node[3]):
                unsure("text next to a number")
            return operand(node[2], p) + op + operand(node[3], p + 1), p
        if k == "func":
            f = {"AVG": "AVERAGE", "MEAN": "AVERAGE"}.get(node[1], node[1])
            args = node[2]
            if f not in _SAFE_FUNCS or f in ("SUM", "AVERAGE", "MIN", "MAX", "MEDIAN", "COUNT", "COUNTA") and len(args) < 2:
                unsure(f)                               # (one column: all of its rows)
            used.add(f)
            if f in ("ISNUMBER", "ISTEXT", "ISNONTEXT", "N", "COUNT") and any(map(is_text, args)):
                unsure("numbers kept as text count as numbers here")
            if f == "IFERROR" and args and may_be_blank(args[0]):
                unsure("an empty cell is no error in Excel")
            if f in _OF_TEXT and any(map(is_date, args)):
                unsure("date as text")
            if (f in _OF_NUMBERS and any(map(is_text, args[:1] if f == "TEXT" else args))
                    or f in _OF_DATES and any(map(is_text, args[:2]))) and not (f == "VALUE" and args[0][0] == "str"):
                unsure("text as a number")
            result = {"IF": lambda i: i > 0, "IFS": lambda i: i % 2, "CHOOSE": lambda i: i > 0, "IFERROR": lambda i: True,
                      "SWITCH": lambda i: i > 0 and (i % 2 == 0 or i == len(args) - 1)}.get(f)
            out = [put(a, top and bool(result and result(i)))[0] for i, a in enumerate(args)]
            if f == "IF" and len(out) == 2:             # nothing (not FALSE) when the condition is not met
                out.append('""')
            x = ("_xlfn." if f in _NEW_FUNCS else "") + f"{f}({','.join(out)})"
            if f == "TEXT" and may_be_blank(args[0]):
                dates.discard(out[0])
                x = f'IF({out[0]}="","",{x})'
            return x, 7
        unsure(k)                                       # ranges, cells, other sheets, left out arguments
    try:
        out = put(_Parser(tokenize(t[1:])).parse(), top=True)[0]
        if dates:                                       # empty dates give an empty result
            if used & (_ANY | _OF_TEXT | {"AND", "OR", "NOT", "XOR"}):
                return None
            test = [f'{x}=""' for x in sorted(dates)]
            out = f'IF({test[0] if len(test) == 1 else "OR(" + ",".join(test) + ")"},"",{out})'
    except (FormulaError, KeyError, RecursionError, pl.exceptions.PolarsError):
        return None
    return "=" + out if len(out) < 8000 else None


_DAY0 = _dt.datetime(1899, 12, 30)
_DATE, _STAMP, _TIME, _SPAN = "yyyy-mm-dd", "yyyy-mm-dd hh:mm:ss", "hh:mm:ss", "[h]:mm:ss"


def _shown(whole: int) -> bool:
    """Excel keeps 15 digits of a number. Longer ones (card and account numbers …) must be written as text."""
    return -10 ** 15 < whole < 10 ** 15 or int(f"{whole:.14e}".partition("e")[0].replace(".", "")) * \
        10 ** (len(str(abs(whole))) - 15) == whole


class _Cells:
    """Writes values into worksheets so that Excel shows what Gigarow shows."""

    def __init__(self, wb):
        self.wb, self.cache = wb, {}
        self.cut = 0                                    # texts that were longer than an Excel cell can hold
        self.bold = wb.add_format({"bold": True, "bg_color": "#E8F1FF", "border": 1})

    def fmt(self, nf=None, st=None):
        if not nf and not st:
            return None
        key = (nf, tuple(sorted(st.items())) if st else None)
        f = self.cache.get(key)
        if f is None:
            st, props = st or {}, {}
            for k in ("bold", "italic"):
                if st.get(k):
                    props[k] = True
            if st.get("underline"):
                props["underline"] = 1
            if st.get("fg"):
                props["font_color"] = st["fg"]
            if st.get("bg"):
                props.update(bg_color=st["bg"], pattern=1)
            if st.get("align"):
                props["align"] = st["align"]
            if nf:
                props["num_format"] = nf
            f = self.cache[key] = self.wb.add_format(props)
        return f

    def text(self, ws, r, c, v, st=None):
        if not isinstance(v, str):
            v = str(v)
        if not v:                                       # looks empty: an empty cell, also for Excel's functions
            if st:
                ws.write_blank(r, c, None, self.fmt(None, st))
            return
        if len(v) > EXCEL_MAX_CHARS:
            self.cut += 1
            v = v[:EXCEL_MAX_CHARS]
        ws.write_string(r, c, v, self.fmt(None, st))

    def writer(self, ws, dtype, nf=None):
        """write(row, column, value, style) for the values of one column."""
        plain, text = self.fmt(nf), self.text

        def number(r, c, v, st=None):
            ws.write_number(r, c, v, self.fmt(nf, st) if st else plain)

        def whole(r, c, v, st=None):
            if _shown(v):
                ws.write_number(r, c, v, self.fmt(nf, st) if st else plain)
            else:
                text(ws, r, c, v, st)

        def decimal(r, c, v, st=None):
            if v == v.to_integral_value() and not _shown(int(v)):
                text(ws, r, c, int(v), st)
            else:
                number(r, c, float(v), st)

        def date(own):
            def write(r, c, v, st=None):
                if isinstance(v, _dt.date) and v.year < 1900:       # Excel has no such dates
                    return text(ws, r, c, v, st)
                if isinstance(v, _dt.timedelta) and v.days < 0:     # … and shows ##### for these
                    return text(ws, r, c, f"-{_hours(-v)}", st)
                ws.write_datetime(r, c, v.replace(tzinfo=None) if isinstance(v, _dt.datetime) else v, self.fmt(own, st))
            return write
        if dtype == pl.Boolean:
            return lambda r, c, v, st=None: ws.write_boolean(r, c, v, self.fmt(None, st))
        if dtype.is_integer():
            return whole
        if dtype.is_float():
            return number
        if dtype.is_decimal():
            return decimal
        if dtype.is_temporal():
            return date(_DATE if dtype == pl.Date else _TIME if dtype == pl.Time else _SPAN if isinstance(dtype, pl.Duration)
                        else _STAMP)
        return lambda r, c, v, st=None: text(ws, r, c, v, st)

    def formula_writer(self, ws, dtype, template, nf=None):
        """The same for a column of live formulas: v is the result Excel shows until it calculates by itself."""
        own = {pl.Date: _DATE, pl.Time: _TIME}.get(dtype) or (_STAMP if isinstance(dtype, pl.Datetime) else
                                                              _SPAN if isinstance(dtype, pl.Duration) else None)

        def write(r, c, v, st=None):
            ws.write_formula(r, c, template.replace("{r}", str(r + 1)), self.fmt(own or nf, st), _result(v))
        return write


def _hours(v: _dt.timedelta) -> str:
    secs = int(v.total_seconds())
    return f"{secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}"


def _result(v):
    """The stored result of a formula cell: text, number or error (anything else damages the file)."""
    if v is None:
        return ""
    if isinstance(v, (bool, int)):
        return v
    if isinstance(v, str):
        return v[:EXCEL_MAX_CHARS]
    if isinstance(v, _dt.time):
        return (v.hour * 3600 + v.minute * 60 + v.second) / 86400
    if isinstance(v, _dt.timedelta):
        return v.total_seconds() / 86400
    if isinstance(v, _dt.date):
        v = v.replace(tzinfo=None) if isinstance(v, _dt.datetime) else _dt.datetime(v.year, v.month, v.day)
        d = (v - _DAY0).total_seconds() / 86400
        return "#NUM!" if v.year < 1900 else d if d >= 61 else d - 1            # (Excel's calendar has a 29 Feb 1900)
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return x if math.isfinite(x) else "#NUM!" if math.isnan(x) else "#DIV/0!"


def unique_sheet_name(name, used):
    bad = '[]:*?/\\'
    base = "".join("_" if ch in bad or ch < " " else ch for ch in str(name))[:31].strip("' ") or "Sheet"
    if base.lower() == "history":                       # a name Excel keeps for itself
        base += "_"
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
               frozen=(0, 0), formulas: dict | None = None, extra_sheets=None, report: dict | None = None,
               schema: dict | None = None, blanks=()) -> int:
    """Stream rows into an .xlsx file with constant memory. Files with more rows than one
    Excel sheet holds are split over several sheets. Returns the number of sheets.
    report["cut"]: how many texts were too long for an Excel cell and were shortened."""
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
                                   "nan_inf_to_errors": True, "default_date_format": _DATE,
                                   "use_zip64": True})
    cells, used = _Cells(wb), set()
    num_fmts = [xlsx_num_format((formats or {}).get(c)) for c in columns]
    col_styles = {columns.index(k): v for k, v in (col_styles or {}).items() if k in columns and v}
    cell_styles = cell_styles or {}               # {position: {column index: style}}
    xl_formulas = {}                              # column index -> Excel formula template, for live formula columns
    for fc, ftext in (formulas or {}).items():
        if fc in columns:
            tmpl = xlsx_formula(ftext, columns, schema, blanks)
            if tmpl:
                xl_formulas[columns.index(fc)] = tmpl

    def sheet(name, columns, first, last, get_chunk, main=False):
        """One worksheet with the rows first … last. Returns the number of lines."""
        ws = wb.add_worksheet(unique_sheet_name(name, used))
        for ci, h in enumerate(columns):
            ws.write_string(0, ci, str(h)[:EXCEL_MAX_CHARS], cells.bold)
        ws.freeze_panes(1 + int(frozen[0] or 0), int(frozen[1] or 0)) if main else ws.freeze_panes(1, 0)
        own_width = set()
        for ci, c in enumerate(columns if main else ()):
            w = (widths or {}).get(c)
            hid = c in (hidden or ())
            if w or hid:
                own_width.add(ci)
                ws.set_column(ci, ci, max(2.0, round(float(w or 100) / 7.0, 1)), None, {"hidden": True} if hid else {})
        styled = main and (col_styles or cell_styles)
        r = 1
        for start in range(first, last, chunk_rows):
            df = get_chunk(start, min(chunk_rows, last - start))
            writers = []
            for ci, t in enumerate(df.dtypes):
                if start == first and t.is_temporal() and ci not in own_width:      # Excel shows ##### when it is too narrow
                    ws.set_column(ci, ci, 19 if isinstance(t, pl.Datetime) else 11)
                nf = num_fmts[ci] if main else None
                writers.append(cells.formula_writer(ws, t, xl_formulas[ci], nf) if main and ci in xl_formulas
                               else cells.writer(ws, t, nf))
            live = set(xl_formulas) if main else ()
            for row in df.iter_rows():
                if styled:
                    here = cell_styles.get(first + r - 1) or {}
                    for c, v in enumerate(row):
                        st = col_styles.get(c)
                        if c in here:
                            st = {**(st or {}), **here[c]}
                        if v is not None or c in live:
                            writers[c](r, c, v, st)
                        elif st:
                            ws.write_blank(r, c, None, cells.fmt(num_fmts[c], st))
                else:
                    for c, v in enumerate(row):
                        if v is not None or c in live:
                            writers[c](r, c, v)
                r += 1
        return ws, r

    try:
        for sh in range(n_sheets):
            name = sheet_base if n_sheets == 1 else f"{sheet_base} {sh + 1}"
            ws, r = sheet(name, columns, sh * per_sheet, min(total, (sh + 1) * per_sheet), get_chunk, main=True)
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
        for nm, ecols, etotal, echunk in (extra_sheets or []):
            if len(ecols) > EXCEL_MAX_COLS:
                raise ValueError(f"Excel holds at most {EXCEL_MAX_COLS:,} columns; “{nm}” has {len(ecols):,}.")
            parts = max(1, -(-etotal // per_sheet))
            for k in range(parts):
                ws, r = sheet(nm if parts == 1 else f"{str(nm)[:25]} {k + 1}", ecols, k * per_sheet,
                              min(etotal, (k + 1) * per_sheet), echunk)
                ws.autofilter(0, 0, max(0, r - 1), max(0, len(ecols) - 1))
        wb.close()
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    if report is not None:
        report["cut"] = cells.cut
    return n_sheets
