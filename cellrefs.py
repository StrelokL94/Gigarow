"""Excel-style cell references in formula text.

shift_formula("=B2*$C$1", rows=3)          -> "=B5*$C$1"       (what Excel does when you fill down 3 rows)
shift_formula("=SUM(B$2:B2)", rows=1)      -> "=SUM(B$2:B3)"
shift_formula("=B2*C2", cols=1)            -> "=C2*D2"          (fill right)
shared_key(text, row0, col0)               -> the R1C1 form, equal for formulas that are "the same" after filling
Strings ("...") and [Column Name] references are never changed.
"""
from __future__ import annotations

import re

from formula import col_letter, letters_to_index

_PIECE = re.compile(r'''
    (?P<str>"(?:[^"]|"")*")                                   # string literal: unchanged
  | (?P<sheet>'(?:[^']|'')*'!|(?<![A-Za-z0-9_.])[A-Za-z_][A-Za-z0-9_.]*!)   # sheet name: unchanged
  | (?P<br>\[[^\]]*\])                                        # [Column Name]: unchanged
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


def remap_columns(text: str, old_cols: list, new_cols: list) -> str:
    """Keep letter references pointing at the same column after columns are inserted, deleted or moved.
    A reference to a deleted column becomes #REF!."""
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
        if m.group("str") or m.group("br") or m.group("sheet"):
            return m.group(0)
        if m.group("colrange"):
            n1, n2 = move(m.group("c1")), move(m.group("c2"))
            if n1 is None or n2 is None:
                return REF_ERROR
            return f"{m.group('a1')}{n1}:{m.group('a2')}{n2}"
        nl = move(m.group("cl"))
        if nl is None:
            return REF_ERROR
        return f"{m.group('ca')}{nl}{m.group('ra')}{m.group('num')}"
    return _PIECE.sub(sub, text)
