"""Tables: a Gigarow sheet can be formatted as a (named) table, and Excel tables are found when a workbook is opened.

A table is stored on the document as  doc.table = {"name": "Sales", "style": "TableStyleMedium2", "banded": True}
and is written as a real Excel table (name, filter buttons, banded rows) when the sheet is saved as .xlsx.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile

# name shown in the menu, Excel style name, header colour, band colour
STYLES = [
    ("Blue", "TableStyleMedium2", "#4472C4", "#D9E2F3"),
    ("Orange", "TableStyleMedium3", "#ED7D31", "#FBE5D6"),
    ("Gray", "TableStyleMedium4", "#7F7F7F", "#EDEDED"),
    ("Gold", "TableStyleMedium5", "#BF9000", "#FFF2CC"),
    ("Light blue", "TableStyleMedium6", "#5B9BD5", "#DDEBF7"),
    ("Green", "TableStyleMedium7", "#548235", "#E2EFDA"),
]
DEFAULT_STYLE = STYLES[0][1]
MAX_EXPORT_ROWS = 300_000          # Excel tables need the whole sheet in memory while saving


def colors(style: str | None):
    """(header colour, band colour) for an Excel table style name (unknown styles look blue)."""
    for _n, s, h, b in STYLES:
        if s == style:
            return h, b
    m = re.fullmatch(r"TableStyle(?:Medium|Light|Dark)(\d+)", style or "")
    if m:
        n = int(m.group(1))
        i = n - 2 if 2 <= n <= 7 else n - 9 if 9 <= n <= 14 else 0
        return STYLES[i % len(STYLES)][2:]
    return STYLES[0][2:]


def style_label(style: str | None) -> str:
    for n, s, _h, _b in STYLES:
        if s == style:
            return n
    return style or ""


_CELLREF = re.compile(r"^[A-Za-z]{1,3}\d{1,7}$|^[Rr]\d*[Cc]\d*$")


def valid_name(name: str) -> str | None:
    """None when `name` is allowed as an Excel table name, else the reason."""
    if not name:
        return "The table name cannot be empty."
    if len(name) > 255:
        return "The table name is too long."
    if not re.fullmatch(r"[A-Za-z_\\][A-Za-z0-9_.]*", name):
        return "Use letters, digits, underscores and dots, starting with a letter or underscore (no spaces)."
    if _CELLREF.match(name) or name.lower() in ("r", "c"):
        return "The name looks like a cell reference. Choose another one."
    return None


def clean_name(text: str, taken=()) -> str:
    """A valid table name made from any text, different from the names in `taken`."""
    base = re.sub(r"[^A-Za-z0-9_.]+", "_", text or "").strip("._") or "Table"
    if not re.match(r"[A-Za-z_]", base):
        base = "T_" + base
    if valid_name(base):
        base = "T_" + base
    low = {t.lower() for t in taken}
    name, i = base, 1
    while name.lower() in low:
        i += 1
        name = f"{base}{i}"
    return name


def make(name: str, style: str | None = None, banded: bool = True) -> dict:
    return {"name": name, "style": style or DEFAULT_STYLE, "banded": bool(banded)}


# ---------------------------------------------------------------- reading Excel tables
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _col_num(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def parse_ref(ref: str):
    m = re.fullmatch(r"\$?([A-Za-z]+)\$?(\d+)(?::\$?([A-Za-z]+)\$?(\d+))?", ref.strip())
    if not m:
        raise ValueError(ref)
    c0, r0 = _col_num(m.group(1)), int(m.group(2))
    c1, r1 = (_col_num(m.group(3)), int(m.group(4))) if m.group(3) else (c0, r0)
    return r0, c0, r1, c1                       # 1-based, inclusive


def _letters(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def find_tables(path: str) -> list[dict]:
    """Tables of an .xlsx/.xlsm workbook: [{name, sheet, ref, style, banded, header, totals, columns}]. Never raises."""
    if not path.lower().endswith((".xlsx", ".xlsm")):
        return []
    try:
        z = zipfile.ZipFile(path)
        names = set(z.namelist())
        if not any(n.startswith("xl/tables/") for n in names):
            return []
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = {r.get("Id"): r.get("Target") for r in rels}
        out = []
        for sh in wb.find("m:sheets", _NS):
            rid = sh.get(f"{{{_NS['r']}}}id")
            t = target.get(rid, "")
            part = t.lstrip("/") if t.startswith("/") else "xl/" + t
            relname = part.replace("worksheets/", "worksheets/_rels/") + ".rels"
            if relname not in names:
                continue
            for rel in ET.fromstring(z.read(relname)):
                if not rel.get("Type", "").endswith("/table"):
                    continue
                tp = rel.get("Target", "")
                tpart = tp.lstrip("/") if tp.startswith("/") else "xl/" + tp.replace("../", "")
                if tpart not in names:
                    continue
                tx = ET.fromstring(z.read(tpart))
                info = tx.find("m:tableStyleInfo", _NS)
                cols = [c.get("name") for c in tx.find("m:tableColumns", _NS)]
                out.append({
                    "name": tx.get("displayName") or tx.get("name"), "sheet": sh.get("name"), "ref": tx.get("ref"),
                    "style": info.get("name") if info is not None and info.get("name") else None,
                    "banded": info is None or info.get("showRowStripes", "1") not in ("0", "false"),
                    "header": int(tx.get("headerRowCount", "1")), "totals": int(tx.get("totalsRowCount", "0")),
                    "columns": cols})
        return out
    except Exception:  # noqa: BLE001 - a damaged table definition must never stop the workbook from opening
        return []


def read_table(path: str, t: dict):
    """The data of one Excel table as a DataFrame (header row = column names, totals row left out)."""
    import polars as pl
    r0, c0, r1, c1 = parse_ref(t["ref"])
    header = t.get("header", 1)
    n = r1 - r0 + 1 - header - t.get("totals", 0)
    opts = {"use_columns": f"{_letters(c0)}:{_letters(c1)}", "n_rows": max(n, 0)}
    if header:
        opts["header_row"] = r0 - 1
    else:
        opts["header_row"] = None
        opts["skip_rows"] = r0 - 1
    df = pl.read_excel(path, sheet_name=t["sheet"], engine="calamine", infer_schema_length=None,
                       raise_if_empty=False, read_options=opts)
    if t.get("columns") and len(t["columns"]) == df.width:
        df.columns = [str(c) for c in t["columns"]]
    from excel_io import tidy_types
    return tidy_types(df)
