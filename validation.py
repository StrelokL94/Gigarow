"""Data validation (Excel's "Data ▸ Data Validation"): a drop-down list or a number / text-length limit per column.

doc.validations = {column name: rule}. A rule is one of
  {"type": "list", "items": [...]}
  {"type": "whole" | "decimal", "min": number or None, "max": number or None}
  {"type": "length", "max": int}
Typing a value that breaks the rule is refused with a message. Pasting and filling are not checked (like Excel).
"""
from __future__ import annotations

TYPES = ("list", "whole", "decimal", "length")


def rules(doc) -> dict:
    return doc.__dict__.setdefault("validations", {})


def rule_for(doc, col):
    return (getattr(doc, "validations", None) or {}).get(col)


def _num(text):
    from formula import text_to_number  # noqa: F401  (kept for symmetry)
    t = str(text).strip().replace(" ", "")
    if "," in t and "." in t:
        t = t.replace(",", "") if t.rfind(".") > t.rfind(",") else t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    return float(t)


def describe(rule) -> str:
    t = rule["type"]
    if t == "list":
        return "one of: " + ", ".join(rule["items"][:15]) + ("…" if len(rule["items"]) > 15 else "")
    if t == "length":
        return f"text of at most {rule.get('max')} characters"
    lo, hi = rule.get("min"), rule.get("max")
    kind = "a whole number" if t == "whole" else "a number"
    if lo is not None and hi is not None:
        return f"{kind} between {lo:g} and {hi:g}"
    if lo is not None:
        return f"{kind} of at least {lo:g}"
    if hi is not None:
        return f"{kind} of at most {hi:g}"
    return kind


def check(rule, text) -> bool:
    """True when `text` is allowed. Empty text and formulas are always allowed."""
    if text is None or str(text) == "" or str(text).startswith("="):
        return True
    t = rule["type"]
    if t == "list":
        return str(text).strip().lower() in {i.strip().lower() for i in rule["items"]}
    if t == "length":
        return len(str(text)) <= int(rule.get("max") or 0)
    try:
        v = _num(text)
    except ValueError:
        return False
    if t == "whole" and v != int(v):
        return False
    lo, hi = rule.get("min"), rule.get("max")
    return not ((lo is not None and v < lo) or (hi is not None and v > hi))


def first_error(doc, items):
    """items = [(pos, column, text)]. Returns a message for the first refused entry, else None."""
    vs = getattr(doc, "validations", None)
    if not vs:
        return None
    for _pos, col, text in items:
        rule = vs.get(col)
        if rule and not check(rule, text):
            return f"'{text}' is not allowed in column '{col}'. It must be {describe(rule)}."
    return None


def _msg(col, text, rule):
    return f"'{text}' is not allowed in column '{col}'. It must be {describe(rule)}."


def first_error_grid(doc, grid, left):
    """grid = rows of texts that will be pasted starting at column number `left`."""
    vs = getattr(doc, "validations", None)
    if not vs:
        return None
    cols = doc.columns
    for line in grid:
        for j, text in enumerate(line):
            if left + j < len(cols):
                rule = vs.get(cols[left + j])
                if rule and not check(rule, text):
                    return _msg(cols[left + j], text, rule)
    return None


def first_error_block(doc, dst):
    """Check the cells of the view block dst = (r0, c0, r1, c1) after they were filled."""
    vs = getattr(doc, "validations", None)
    if not vs:
        return None
    r0, c0, r1, c1 = dst
    cols = doc.columns
    ruled = [(ci, vs[cols[ci]]) for ci in range(c0, min(c1, len(cols) - 1) + 1) if cols[ci] in vs]
    if not ruled:
        return None
    pos = r0
    while pos <= r1:
        n = min(20000, r1 - pos + 1)
        rows, _, _ = doc.get_block(pos, n)
        if not rows:
            break
        for line in rows:
            for ci, rule in ruled:
                if not check(rule, line[ci]):
                    return _msg(cols[ci], line[ci], rule)
        pos += n
    return None


def rename_column(doc, old, new):
    vs = getattr(doc, "validations", None)
    if vs and old in vs:
        vs[new] = vs.pop(old)
