"""Excel-style cell references in formula text.

shift_formula("=B2*$C$1", rows=3)          -> "=B5*$C$1"       (what Excel does when you fill down 3 rows)
shift_formula("=SUM(B$2:B2)", rows=1)      -> "=SUM(B$2:B3)"
shift_formula("=B2*C2", cols=1)            -> "=C2*D2"          (fill right)
shared_key(text, row0, col0)               -> the R1C1 form, equal for formulas that are "the same" after filling
Strings ("...") and [Column Name] references are never changed.
"""
from __future__ import annotations

import functools
import re

import polars as pl

from formula import _TOKEN_RE, BRACKET, bracket_name, col_letter, column_ref, letters_to_index

_PIECE = re.compile(r'''
    (?P<str>"(?:[^"]|"")*")                                   # string literal: unchanged
  | (?P<sheet>'(?:[^']|'')*'!|(?<![A-Za-z0-9_.])[A-Za-z_][A-Za-z0-9_.]*!)   # sheet name: unchanged
  | (?P<br>''' + BRACKET + r'''|\[\])                          # [Column Name]: unchanged
  | (?P<colrange>(?<![A-Za-z0-9_.])(?P<a1>\$?)(?P<c1>[A-Za-z]{1,3}):(?P<a2>\$?)(?P<c2>[A-Za-z]{1,3})(?![A-Za-z0-9_(]))
  | (?P<cell>(?<![A-Za-z0-9_.])(?P<ca>\$?)(?P<cl>[A-Za-z]{1,3})(?P<ra>\$?)(?P<num>\d+)(?![A-Za-z0-9_(]))
''', re.X)

REF_ERROR = "#REF!"


def _shift_col(letters, absolute, dcol):
    if absolute or not dcol:
        return letters.upper()
    i = letters_to_index(letters) + dcol
    return col_letter(i) if 0 <= i < 18278 else None


def shift_formula(text: str, rows: int = 0, cols: int = 0) -> str:
    """Move every relative reference by (rows, cols); absolute ($) parts stay. Out of sheet -> #REF!."""
    if not text or not text.startswith("=") or (not rows and not cols):
        return text

    def sub(m):
        if m.group("str") or m.group("br") or m.group("sheet"):
            return m.group(0)
        if m.group("colrange"):
            a1, c1, a2, c2 = m.group("a1"), m.group("c1"), m.group("a2"), m.group("c2")
            n1, n2 = _shift_col(c1, a1, cols), _shift_col(c2, a2, cols)
            if n1 is None or n2 is None:
                return REF_ERROR
            return f"{a1}{n1}:{a2}{n2}"
        ca, letters, ra, num = m.group("ca"), m.group("cl"), m.group("ra"), m.group("num")
        nl = _shift_col(letters, ca, cols)
        r = int(num) + (0 if ra else rows)
        if nl is None or r < 1:
            return REF_ERROR
        return f"{ca}{nl}{ra}{r}"
    return _PIECE.sub(sub, text)


def shared_key(text: str, row0: int, col0: int) -> str:
    """R1C1-style form of a formula typed at (row0, col0), both 0-based.
    Two cells whose formulas have the same key are 'the same formula' (a filled range)."""
    def sub(m):
        if m.group("str") or m.group("br") or m.group("sheet"):
            return m.group(0)
        if m.group("colrange"):
            a1, c1, a2, c2 = m.group("a1"), m.group("c1"), m.group("a2"), m.group("c2")
            k1 = f"C{letters_to_index(c1)}" if a1 else f"C[{letters_to_index(c1) - col0}]"
            k2 = f"C{letters_to_index(c2)}" if a2 else f"C[{letters_to_index(c2) - col0}]"
            return f"{k1}:{k2}"
        ca, letters, ra, num = m.group("ca"), m.group("cl"), m.group("ra"), m.group("num")
        c = letters_to_index(letters)
        r = int(num) - 1
        return (f"R{r}" if ra else f"R[{r - row0}]") + (f"C{c}" if ca else f"C[{c - col0}]")
    return _PIECE.sub(sub, text or "")


def has_relative_rows(text: str) -> bool:
    for m in _PIECE.finditer(text or ""):
        if m.group("cell") and not m.group("ra"):
            return True
    return False


_PLAIN_SHEET = re.compile(r"[A-Za-z_\u00c0-\u024f][A-Za-z0-9_.\u00c0-\u024f]*")


@functools.lru_cache(4096)
def parts_of(text: str) -> tuple:
    """The references in a formula: ((start, end, kind, sheet), ...). kind: "ref" (B5, $A:$C), "col" ([Price]) or "name"
    (a column name without brackets); sheet: the sheet (Data!B5) or table (Sales[Price]) named in front, None = none.
    "sheet": the name of a sheet itself, with its !; "table": the name of a table in front of a [column]."""
    out, i, sheet = [], 0, None
    while i < len(text):
        m = _TOKEN_RE.match(text, i)
        if not m:                                             # #REF!, or a character formulas do not have
            i, sheet = i + (len(REF_ERROR) if text.startswith(REF_ERROR, i) else 1), None
            continue
        kind, i = m.lastgroup, m.end()
        if kind == "ws":
            continue
        if kind == "sheet":
            sheet = m.group(kind)[:-1]
            sheet = sheet[1:-1].replace("''", "'") if sheet.startswith("'") else sheet
            out.append((m.start(), m.end(), "sheet", sheet))
            continue
        if kind in ("cell", "range"):
            out.append((m.start(), m.end(), "ref", sheet))
        elif kind == "bracket":
            out.append((m.start(), m.end(), "col", sheet))
        elif kind == "ident":
            if text[i:i + 1] == "[" and sheet is None:        # Sales[Price]
                sheet = m.group(kind)
                out.append((m.start(), m.end(), "table", sheet))
                continue
            if not text[i:].lstrip().startswith("(") and m.group(kind).upper() not in ("TRUE", "FALSE"):
                out.append((m.start(), m.end(), "name", sheet))
        sheet = None
    return tuple(out)


def _map(text, own, kinds, fn):
    """fn(kind, text) for the references that belong to one sheet. own: the names this sheet goes by (a formula may name
    its own sheet; references without a sheet belong to it too), or a function name -> bool that tells whether a
    reference belongs to ANOTHER sheet whose references are wanted."""
    if callable(own):
        mine = own
    else:
        names = {str(o).strip().lower() for o in own if o}

        def mine(sheet):
            return sheet is None or sheet.strip().lower() in names
    out, at = [], 0
    for start, end, kind, sheet in parts_of(text):
        if kind in kinds and mine(sheet):
            out += [text[at:start], fn(kind, text[start:end])]
            at = end
    return "".join(out + [text[at:]])


def quoted_sheet(name: str) -> str:
    """A sheet name the way a formula writes it: Data or 'My data'."""
    return name if _PLAIN_SHEET.fullmatch(name) else "'" + name.replace("'", "''") + "'"


def rename_sheet_refs(text: str, names, new: str, table: str) -> str:
    """Data!B5 -> Sales!B5 and Data[Price] -> Sales[Price] for the sheets called one of names (lower case). table: the
    new name as a table name."""
    def name(kind, _part):
        return table if kind == "table" and _PLAIN_SHEET.fullmatch(table) else quoted_sheet(new) + "!"
    return _map(text, lambda s: s is not None and s.lower() in names, ("sheet", "table"), name)


class RowMap:
    """Where the rows of a sheet are after some were deleted or inserted (0-based row numbers)."""

    def __init__(self, dropped=None, at=0, count=0, restored=None):
        """dropped: ascending Series with the numbers of the deleted rows (not the ones that stay: a sheet can have
        hundreds of millions); or `count` new rows in front of row `at`; or restored: deleted rows that are back (the
        numbers they had and have again)."""
        self.dropped, self.at, self.count = dropped, at, count
        self.back = None                     # for every restored row: how many of the other rows are above it
        if restored is not None:
            self.back = restored.cast(pl.Int64) - pl.int_range(0, restored.len(), eager=True)
            self.restored = restored

    def inverse(self):
        if self.back is not None:
            return RowMap(dropped=self.restored)
        if self.dropped is not None:
            return RowMap(restored=self.dropped)
        return RowMap(dropped=pl.int_range(self.at, self.at + self.count, eager=True, dtype=pl.UInt32))

    def breaks(self, lo, hi, limit, every=False):
        """The rows in lo+1..hi (old numbers) that did not move by the same distance as the row above them, None if there
        are more than `limit`. every: each deleted row and the one below count (the end of a range has to move to the
        nearest row that is left)."""
        if self.back is not None:
            i, j = (int(self.back.search_sorted(x, side="right")) for x in (lo, hi))
            out = self.back.slice(i, j - i)
            out = out.unique().sort() if j > i else out
        elif self.dropped is None:
            return [self.at] if lo < self.at <= hi else []
        else:
            i, j = int(self.dropped.search_sorted(lo)), int(self.dropped.search_sorted(hi, side="right"))
            d = self.dropped.slice(i, j - i).cast(pl.Int64)
            if not d.len():
                return []
            first = (d.diff() != 1).fill_null(True)          # runs of deleted rows: where they start, the row below
            last = (d.shift(-1) - d != 1).fill_null(True)
            out = pl.concat([d, d + 1] if every else [d.filter(first), d.filter(last) + 1]).unique()
        return None if out.len() > 2 * limit + 2 else [x for x in out.to_list() if lo < x <= hi]

    def _find(self, row):
        """(place of `row` in the deleted rows, whether it is one of them)"""
        i = int(self.dropped.search_sorted(row))
        return i, i < self.dropped.len() and int(self.dropped[i]) == row

    def new(self, row):
        """New number of a row, None if it was deleted."""
        if self.back is not None:
            return row + int(self.back.search_sorted(row, side="right"))
        if self.dropped is None:
            return row + self.count if row >= self.at else row
        i, gone = self._find(row)
        return None if gone else row - i

    def first_from(self, row):
        """Old number of the first row at or below `row` that is still there."""
        if self.dropped is None or not self._find(row)[1]:
            return row
        d, lo = self.dropped, self._find(row)[0]
        gap, hi = int(d[lo]) - lo, d.len() - 1               # d[i] - i stays the same inside a run of deleted rows
        while lo < hi:
            mid = (lo + hi + 1) // 2
            lo, hi = (mid, hi) if int(d[mid]) - mid == gap else (lo, mid - 1)
        return int(d[lo]) + 1

    def last_upto(self, row):
        """Old number of the last row at or above `row` that is still there (-1: none)."""
        if self.dropped is None or not self._find(row)[1]:
            return row
        d, hi = self.dropped, self._find(row)[0]
        gap, lo = int(d[hi]) - hi, 0
        while lo < hi:
            mid = (lo + hi) // 2
            lo, hi = (lo, mid) if int(d[mid]) - mid == gap else (mid + 1, hi)
        return int(d[lo]) - 1

    def new_ids(self, ids):
        """Many rows at once: (old numbers of `ids` that are still there, their new numbers)."""
        if self.dropped is None:
            i = ids.cast(pl.Int64)
            return ids, (i + (i >= self.at).cast(pl.Int64) * self.count).cast(pl.UInt32)
        left = ids.filter(~ids.is_in(self.dropped.cast(ids.dtype).implode())) if ids.len() else ids
        before = self.dropped.cast(ids.dtype).search_sorted(left).cast(pl.Int64)
        return left, (left.cast(pl.Int64) - before).cast(pl.UInt32)


_ROWREF = re.compile(r'''
    (?<![A-Za-z0-9_.])(?P<ca>\$?)(?P<cl>[A-Za-z]{1,3})(?P<ra>\$?)(?P<num>\d+)
    (?::(?P<ca2>\$?)(?P<cl2>[A-Za-z]{1,3})(?P<ra2>\$?)(?P<num2>\d+))?(?![A-Za-z0-9_(])
''', re.X)


def remap_rows(text: str, rows: RowMap, moved: int = 0, single: bool = True, own=()) -> str:
    """Keep references pointing at the same cells after rows were inserted or deleted, like Excel.

    single: the formula of one cell – every reference follows its cell. In a filled range (single=False) one text
    stands for many cells, so only the absolute ($) rows follow; relative ones keep their distance (`moved` = how
    far the cell that holds the text moved). Ranges shrink and grow; a deleted cell becomes #REF!. own: see _map."""
    if not text or not text.startswith("="):
        return text

    def place(absolute, num, find):
        r = int(num) - 1
        if not absolute and not single:
            return r + moved if r + moved >= 0 else None
        if find is not None:
            r = find(r)
        return rows.new(r) if r >= 0 else None

    def sub(m):
        pair = m.group("num2") is not None
        a = place(m.group("ra"), m.group("num"), rows.first_from if pair else None)
        head = f"{m.group('ca')}{m.group('cl').upper()}{m.group('ra')}"
        if not pair:
            return REF_ERROR if a is None else f"{head}{a + 1}"
        b = place(m.group("ra2"), m.group("num2"), rows.last_upto)
        if a is None or b is None or (b < a and int(m.group("num")) <= int(m.group("num2"))):
            return REF_ERROR                                 # every row of the range is gone
        return f"{head}{a + 1}:{m.group('ca2')}{m.group('cl2').upper()}{m.group('ra2')}{b + 1}"
    return _map(text, own, ("ref",), lambda _k, part: _ROWREF.sub(sub, part))


def row_offsets(text: str, anchor: int, own=()) -> list:
    """How far from its own row a formula written for row `anchor` reads: [(distance, whether it is an end of a range)]
    for its relative references."""
    out = set()

    def look(_k, part):
        for m in _ROWREF.finditer(part):
            pair = m.group("num2") is not None
            for ra, num in (("ra", "num"), ("ra2", "num2")):
                if m.group(num) is not None and not m.group(ra):
                    out.add((int(m.group(num)) - 1 - anchor, pair))
        return part
    _map(text, own, ("ref",), look)
    return sorted(out)


def rename_column_refs(text: str, old: str, new: str, own=(), columns=()) -> str:
    """[old] and old (a name without brackets) -> [new] in a formula. Columns of other sheets (Sheet2![old]) and tables
    (Sales[old]) that happen to have the same name, and text in quotes, stay. own: see _map. columns: all of the
    sheet's columns ("ID" stays when "id" gets another name)."""
    if not text:
        return text
    low, others = old.strip().lower(), {c for c in columns if c != old}

    def sub(kind, part):
        name = bracket_name(part) if kind == "col" else part
        return column_ref(new) if name.strip().lower() == low and name not in others else part
    return _map(text, own, ("col", "name"), sub)


def remap_columns(text: str, old_cols: list, new_cols: list, own=()) -> str:
    """Keep letter references pointing at the same column after columns are inserted, deleted or moved.
    A reference to a deleted column becomes #REF!. References into other sheets are not changed. own: see _map."""
    if not text or not text.startswith("=") or old_cols == new_cols:
        return text
    pos = {c: i for i, c in enumerate(new_cols)}

    def move(letters):
        i = letters_to_index(letters)
        if i >= len(old_cols):
            return letters.upper()
        j = pos.get(old_cols[i])
        return None if j is None else col_letter(j)

    def sub(m):
        if m.group("colrange"):
            n1, n2 = move(m.group("c1")), move(m.group("c2"))
            if n1 is None or n2 is None:
                return REF_ERROR
            return f"{m.group('a1')}{n1}:{m.group('a2')}{n2}"
        nl = move(m.group("cl"))
        if nl is None:
            return REF_ERROR
        return f"{m.group('ca')}{nl}{m.group('ra')}{m.group('num')}"
    names = {c.lower() for c in old_cols}

    def part_(kind, part):
        if kind == "ref":
            return _PIECE.sub(sub, part)
        if part.lower() in names or not re.fullmatch(r"[A-Za-z]{1,3}", part):       # a column's name, not its letter
            return part
        return move(part) or REF_ERROR
    return _map(text, own, ("ref", "name"), part_)
