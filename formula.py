"""
Excel-style formula language for Gigarow.

Formulas are compiled into Polars expressions, so they run vectorised over
whole columns on every CPU core (no Python loop per row).

References
    [Column Name]   column by name (any name, spaces allowed)
    Price           column by name when it is a single word
    C               column by its letter (A, B, ... AA ...)
    A:A  A2:A100    column range (whole column / rows 2..100) - for SUM, COUNTIF...
    A:D             multi-column range (only for VLOOKUP)
    C15             a single cell (row 15 of the data, header not counted)
Both ',' and ';' are accepted as argument separators.
"""
from __future__ import annotations

import datetime as _dt
import math
import random as _random
import re
from functools import reduce

import polars as pl


class FormulaError(Exception):
    pass


# --------------------------------------------------------------------------- helpers
def col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def letters_to_index(s: str) -> int:
    n = 0
    for ch in s.upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def text_to_number(e):
    """Text read as a number, the way people write them: 1234.5  1,5  1.234,56  1,234.56  12%  5,50 €  (bad -> null).
    One separator is a decimal point/comma; with both, the last one is the decimal; repeated ones are thousands."""
    s = e.cast(pl.String).str.strip_chars().str.replace_all(r"[\s\u00a0€$£]", "")
    pct = s.str.ends_with("%")
    s = s.str.strip_chars_end("%")
    nd = s.str.count_matches(".", literal=True)
    nc = s.str.count_matches(",", literal=True)
    rev = s.str.reverse()
    last_dot, last_com = rev.str.find(".", literal=True), rev.str.find(",", literal=True)
    comma_dec = (nc > 0) & (((nd == 0) & (nc == 1)) | ((nd > 0) & (last_com < last_dot)))
    cleaned = (pl.when(comma_dec).then(s.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True))
               .when((nd > 1) & (nc == 0)).then(s.str.replace_all(".", "", literal=True))
               .otherwise(s.str.replace_all(",", "", literal=True)))
    val = cleaned.cast(pl.Float64, strict=False)
    return pl.when(pct).then(val / 100).otherwise(val)


def _is_text(dtype) -> bool:
    return dtype == pl.String or dtype == pl.Categorical


# --------------------------------------------------------------------------- tokenizer
_TOKEN_RE = re.compile(
    r"""
     (?P<ws>\s+)
    |(?P<string>"(?:[^"]|"")*")
    |(?P<sheet>'(?:[^']|'')+'!|[A-Za-z_À-ɏ][A-Za-z0-9_.À-ɏ]*!)
    |(?P<bracket>\[[^\]]+\])
    |(?P<range>\$?[A-Za-z]{1,3}\$?\d*:\$?[A-Za-z]{1,3}\$?\d*)
    |(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?%?)
    |(?P<cell>\$?[A-Za-z]{1,3}\$?\d+(?![A-Za-z0-9_.(]))
    |(?P<ident>[A-Za-z_À-ɏ][A-Za-z0-9_.À-ɏ]*)
    |(?P<op><>|<=|>=|!=|==|[-+*/^&=<>(),;])
    """,
    re.X,
)


_STRUCT_REF = re.compile(r"(?<![!\w.'])([A-Za-z_][\w.]*)\[([^\[\]]+)\]")
_STR_LIT = re.compile(r'"(?:[^"]|"")*"')


def _structured_refs(text: str) -> str:
    """Table[Column] (Excel's structured reference) -> Table![Column], the way other tables are already referenced."""
    if "[" not in text:
        return text
    out, last = [], 0
    for m in _STR_LIT.finditer(text):
        out.append(_STRUCT_REF.sub(r"\1![\2]", text[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_STRUCT_REF.sub(r"\1![\2]", text[last:]))
    return "".join(out)


def tokenize(text: str):
    text = _structured_refs(text)
    pos, out = 0, []
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise FormulaError(f"Unexpected character '{text[pos]}' at position {pos + 1}")
        kind = m.lastgroup
        val = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "op" and val == ";":
            val = ","
        if kind == "op" and val == "!=":
            val = "<>"
        if kind == "op" and val == "==":
            val = "="
        out.append((kind, val))
    return out


# --------------------------------------------------------------------------- parser
class _Parser:
    COMPARE = ("=", "<>", "<", ">", "<=", ">=")

    def __init__(self, toks):
        self.t = toks
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def is_op(self, *ops):
        k, v = self.peek()
        return k == "op" and v in ops

    def expect(self, op):
        k, v = self.take()
        if k != "op" or v != op:
            raise FormulaError(f"Expected '{op}'" + (f" but found '{v}'" if v else " at end of formula"))

    def parse(self):
        node = self.comparison()
        if self.i < len(self.t):
            raise FormulaError(f"Unexpected '{self.t[self.i][1]}'")
        return node

    def comparison(self):
        n = self.concat()
        while self.is_op(*self.COMPARE):
            op = self.take()[1]
            n = ("bin", op, n, self.concat())
        return n

    def concat(self):
        n = self.additive()
        while self.is_op("&"):
            self.take()
            n = ("bin", "&", n, self.additive())
        return n

    def additive(self):
        n = self.term()
        while self.is_op("+", "-"):
            op = self.take()[1]
            n = ("bin", op, n, self.term())
        return n

    def term(self):
        n = self.power()
        while self.is_op("*", "/"):
            op = self.take()[1]
            n = ("bin", op, n, self.power())
        return n

    def power(self):
        n = self.unary()
        while self.is_op("^"):
            self.take()
            n = ("bin", "^", n, self.unary())
        return n

    def unary(self):
        if self.is_op("-"):
            self.take()
            return ("neg", self.unary())
        if self.is_op("+"):
            self.take()
            return self.unary()
        return self.primary()

    def primary(self):
        k, v = self.take()
        if k is None:
            raise FormulaError("Formula ends unexpectedly")
        if k == "sheet":                              # 'Other sheet'!A:A  or  Sales![Price]
            name = v[:-1]
            if name.startswith("'"):
                name = name[1:-1].replace("''", "'")
            return ("sheet", name, self.primary())
        if k == "number":
            if v.endswith("%"):
                return ("num", float(v[:-1]) / 100)
            f = float(v)
            return ("num", int(f) if re.fullmatch(r"\d+", v) else f)
        if k == "string":
            return ("str", v[1:-1].replace('""', '"'))
        if k == "bracket":
            return ("bracket", v[1:-1].strip())
        if k == "range":
            m = re.fullmatch(r"\$?([A-Za-z]{1,3})(\$?)(\d*):\$?([A-Za-z]{1,3})(\$?)(\d*)", v)
            a, ab1, r1, b, ab2, r2 = m.groups()
            return ("range", a.upper(), b.upper(), int(r1) if r1 else None, int(r2) if r2 else None,
                    bool(ab1), bool(ab2))
        if k == "cell":
            m = re.fullmatch(r"(\$?)([A-Za-z]{1,3})(\$?)(\d+)", v)
            return ("cell", m.group(2).upper(), int(m.group(4)), bool(m.group(1)), bool(m.group(3)))
        if k == "ident":
            if self.is_op("("):
                self.take()
                args = []
                if not self.is_op(")"):
                    args.append(("missing",) if self.is_op(",") else self.comparison())
                    while self.is_op(","):
                        self.take()
                        args.append(("missing",) if self.is_op(",", ")") else self.comparison())
                self.expect(")")
                return ("func", v.upper(), args)
            if v.upper() == "TRUE":
                return ("bool", True)
            if v.upper() == "FALSE":
                return ("bool", False)
            return ("name", v)
        if k == "op" and v == "(":
            n = self.comparison()
            self.expect(")")
            return n
        raise FormulaError(f"Unexpected '{v}'")


# --------------------------------------------------------------------------- compiler
_AGG = {
    "SUM": "sum", "AVERAGE": "mean", "AVG": "mean", "MEAN": "mean", "MIN": "min", "MAX": "max",
    "MEDIAN": "median", "STDEV": "std", "STDEV.S": "std", "VAR": "var", "VAR.S": "var",
    "COUNT": "count", "COUNTA": "counta", "COUNTBLANK": "countblank", "PRODUCT": "product",
}
# alternative spellings -> the function that implements them
_ALIASES = {"AVG": "AVERAGE", "MEAN": "AVERAGE", "RANK.EQ": "RANK"}

_TEXT_FUNCS = {"CONCAT", "CONCATENATE", "TEXTJOIN", "UPPER", "LOWER", "PROPER", "TRIM", "LEFT", "RIGHT", "MID",
               "SUBSTITUTE", "TEXT", "TEXTBEFORE", "TEXTAFTER", "REPLACE", "REPT", "CLEAN"}

_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y", "%m/%d/%Y"]


def _workday(start, n):
    if start is None or n is None:
        return None
    step = 1 if n >= 0 else -1
    d, left = start, abs(n)
    while left:
        d += _dt.timedelta(days=step)
        if d.weekday() < 5:
            left -= 1
    return d


def _networkdays(s, e):
    if s is None or e is None:
        return None
    a, b, sign = (s, e, 1) if s <= e else (e, s, -1)
    n = 0
    d = a
    while d <= b:
        if d.weekday() < 5:
            n += 1
        d += _dt.timedelta(days=1)
    return n * sign


def _lookup_key(e):
    """Lookup keys compare like Excel: case-insensitive, ignoring spaces at the ends, and 1 equals 1.0."""
    return (e.cast(pl.String).str.strip_chars().str.replace(r"^(-?\d+)\.0+$", "${1}").str.to_lowercase())


class _LazySheet:
    """Another sheet, read column by column: only the columns a formula uses are loaded
    (a 5 GB sheet with 200 columns is never pulled into memory as a whole)."""

    def __init__(self, doc, lf, collect, cache=None, part=None):
        self._doc, self._lf, self._collect, self._cache = doc, lf, collect, cache if cache is not None else {}
        self._part = part                       # (offset, length) of a slice, None for the whole sheet
        import lookupindex
        self._key = lookupindex.doc_key(doc)    # the data this was made from (for the lookup indexes)

    def index_key(self, *what):
        """Key of a lookup index on this sheet's current data (None when it cannot be told apart)."""
        if self._key is None:
            return None, ()
        return (self._key[0], self._part) + what, self._key[1]

    def get_column(self, name):
        if name not in self._cache:
            import lookupindex
            key, objs = self.index_key("col", name)
            self._cache[name] = lookupindex.cached(
                key, objs, lambda: self._collect(self._doc, self._lf.select(pl.col(name))).get_column(name))
        return self._cache[name]

    def select(self, *exprs):
        return self._collect(self._doc, self._lf.select(*exprs))

    def slice(self, offset, length=None):
        base = self._part[0] if self._part else 0
        return _LazySheet(self._doc, self._lf.slice(offset, length), self._collect, part=(base + offset, length))

    def __getattr__(self, name):                    # anything else: load the whole sheet once
        if name.startswith("__"):
            raise AttributeError(name)
        full = self.__dict__.setdefault("_full", self._collect(self._doc, self._lf))
        return getattr(full, name)


class Compiler:
    def __init__(self, columns, schema, rid_col, cell_lookup=None, frame=None, scalar_eval=None, anchor_row=None):
        self.columns = list(columns)
        self.lower = {c.lower(): c for c in self.columns}
        self.schema = dict(schema)
        self.rid = rid_col
        self.cell_lookup = cell_lookup
        self.frame = frame
        self.deps: set[str] = set()
        self.has_agg = False      # True when the result depends on other rows (SUM, COUNTIF, A2:A9 ...)
        self.scalar_eval = scalar_eval   # large-file mode: evaluate aggregates once, use the number
        self.anchor_row = anchor_row     # row (0-based) the formula text was written for: B5 is then "same row"
        self.needs_order = False         # uses other rows (B4 from row 5, running totals): order matters
        self.array_out = False           # the formula returns a list (UNIQUE / SORT / FILTER): it spills
        self.few_rows = False            # the caller evaluates only a few rows (single cells): lookups binary-search

    def _scalar(self, e):
        if self.scalar_eval is None:
            return e
        return pl.lit(self.scalar_eval(e))

    # ---- column resolution
    def _by_letters(self, letters):
        idx = letters_to_index(letters)
        if not 0 <= idx < len(self.columns):
            raise FormulaError(f"Column {letters} does not exist")
        return self.columns[idx]

    def resolve(self, node) -> str:
        k = node[0]
        if k == "bracket":
            c = self.lower.get(node[1].lower())
            if c is None:
                raise FormulaError(f"Unknown column [{node[1]}]")
            return c
        if k == "name":
            c = self.lower.get(node[1].lower())
            if c is not None:
                return c
            if re.fullmatch(r"[A-Za-z]{1,3}", node[1]):
                return self._by_letters(node[1].upper())
            raise FormulaError(f"Unknown name '{node[1]}' (use [Column Name] for columns)")
        if k == "range":
            if node[1] != node[2]:
                raise FormulaError("Multi-column ranges are only allowed in VLOOKUP")
            return self._by_letters(node[1])
        raise FormulaError("A column reference was expected here")

    @staticmethod
    def colish(node):
        return node[0] in ("bracket", "name", "range")

    def dtype_of(self, node):
        if node[0] == "sheet":
            try:
                frame, other = self._other_sheet(node)
                if node[2][0] == "cell":
                    return other.schema.get(other._by_letters(node[2][1]))
                return other.schema.get(other.resolve(node[2]))
            except FormulaError:
                return None
        if node[0] == "cell":
            try:
                return self.schema.get(self._by_letters(node[1]))
            except FormulaError:
                return None
        if self.colish(node):
            try:
                return self.schema.get(self.resolve(node))
            except FormulaError:
                return None
        return None

    # ---- main compile
    def c(self, n) -> pl.Expr:
        k = n[0]
        if k == "num":
            return pl.lit(n[1])
        if k == "str":
            return pl.lit(n[1], dtype=pl.String)
        if k == "bool":
            return pl.lit(n[1])
        if k == "missing":
            return pl.lit(None)
        if k in ("bracket", "name"):
            col = self.resolve(n)
            self.deps.add(col)
            return pl.col(col)
        if k == "range":
            col = self.resolve(n)
            self.deps.add(col)
            e = pl.col(col)
            start, end = n[3], n[4]
            if start:
                self.has_agg = True
                e = e.slice(start - 1, (end - start + 1) if end else None)
            return e
        if k == "cell":
            col = self._by_letters(n[1])
            row_abs = n[4] if len(n) > 4 else True
            if self.anchor_row is not None and not row_abs:     # relative reference, Excel style
                off = n[2] - 1 - self.anchor_row
                self.deps.add(col)
                if off:
                    self.needs_order = True
                    return pl.col(col).shift(-off)
                return pl.col(col)
            if self.cell_lookup is None:
                raise FormulaError("Cell references are not available here")
            v = self.cell_lookup(col, n[2])
            return pl.lit(v)
        if k == "neg":
            return -self.num(n[1])
        if k == "bin":
            return self._bin(*n[1:])
        if k == "func":
            name = _ALIASES.get(n[1], n[1])
            fn = getattr(self, "f_" + name.replace(".", "_"), None)
            if name in _AGG:
                return self._agg_func(name, n[2])
            if fn is None:
                raise FormulaError(f"Unknown function {n[1]}()")
            return fn(n[2])
        if k == "sheet" and n[2][0] == "cell":
            return self._sheet_cell(n)
        if k == "sheet":
            frame, other = self._other_sheet(n)
            col = other.resolve(n[2])
            s = frame.get_column(col)
            inner = n[2]
            if inner[0] == "range" and inner[3]:
                s = s.slice(inner[3] - 1, (inner[4] - inner[3] + 1) if inner[4] else None)
            self.has_agg = True
            return pl.lit(s)
        raise FormulaError(f"Cannot compile {k}")

    def _sheet_cell(self, n):
        """Sheet2!C5: one cell of another sheet (a relative row moves with the row when the formula is filled down)."""
        frame, other = self._other_sheet(n)
        inner = n[2]
        col = other._by_letters(inner[1])
        ser = frame.get_column(col)
        self.has_agg = True
        row_abs = inner[4] if len(inner) > 4 else True
        if self.anchor_row is not None and not row_abs:
            off = inner[2] - 1 - self.anchor_row
            idx = pl.int_range(pl.len(), dtype=pl.Int64) + off
            return pl.lit(ser).implode().list.get(idx, null_on_oob=True)
        r = inner[2] - 1
        return pl.lit(ser[r] if 0 <= r < ser.len() else None, dtype=ser.dtype)

    @staticmethod
    def txt(e):
        return e.cast(pl.String).fill_null("")

    def shown(self, node, e):
        """A value as text the way the sheet shows it: 1 not 1.0, TRUE not true (used by &, CONCAT…)."""
        dt = self.dtype_of(node)
        s_ = e.cast(pl.String)
        text_result = (node[0] == "bin" and node[1] == "&") or (node[0] == "func" and _ALIASES.get(node[1], node[1]) in _TEXT_FUNCS)
        if text_result or node[0] in ("str", "num") or (dt is not None and (_is_text(dt) or dt.is_integer() or dt.is_temporal())):
            return s_.fill_null("")
        if dt is not None and dt.is_float():
            whole = (e.round(0) == e) & (e.abs() < 1e15)
            return pl.when(whole).then(e.cast(pl.Int64, strict=False).cast(pl.String)) \
                .when(e.is_infinite()).then(pl.lit("#DIV/0!")).otherwise(s_).fill_null("")
        if dt == pl.Boolean:
            return pl.when(e).then(pl.lit("TRUE")).when(~e).then(pl.lit("FALSE")).otherwise(pl.lit(""))
        s_ = s_.str.replace(r"^(-?\d+)\.0$", "${1}").str.replace(r"^true$", "TRUE").str.replace(r"^false$", "FALSE")
        return pl.when(e.cast(pl.Float64, strict=False).is_infinite().fill_null(False)) \
            .then(pl.lit("#DIV/0!")).otherwise(s_).fill_null("")

    _REF = ("cell", "bracket", "name", "range", "sheet")

    def num(self, node, blank0=True):
        """Compile an operand for arithmetic: text columns are read as numbers (bad values -> empty).
        Like Excel, an empty cell counts as 0 (blank0); SUM/AVERAGE/MIN/MAX skip empty cells instead."""
        e = self.c(node)
        if node[0] == "range":
            blank0 = False
        dt = self.dtype_of(node)
        if dt is not None and _is_text(dt):
            conv = pl.coalesce(e.cast(pl.String).str.strip_chars().str.replace(",", ".", literal=True)
                               .cast(pl.Float64, strict=False), text_to_number(e))
            if blank0 and node[0] in self._REF:
                blank = e.is_null() | (e.cast(pl.String).str.strip_chars() == "")
                return pl.when(blank).then(pl.lit(0.0)).otherwise(conv)
            return conv
        if blank0 and node[0] in self._REF and (dt is None and node[0] == "cell" or dt is not None and dt.is_numeric()):
            return e.fill_null(0)
        return e

    def blankable(self, node, e, other_text: bool):
        """An empty cell compared with something: '' next to text, 0 next to numbers (Excel rules)."""
        if node[0] not in self._REF:
            return e
        dt = self.dtype_of(node)
        if other_text or (dt is not None and _is_text(dt)):
            return e.cast(pl.String).fill_null("")
        if dt is None or dt.is_numeric():
            return e.fill_null(0)
        return e

    def _is_temporal(self, node):
        if node[0] == "func":
            n = _ALIASES.get(node[1], node[1])
            if n in ("DATE", "TODAY", "EDATE", "EOMONTH", "DATEVALUE", "NOW", "WORKDAY"):
                return True
            if n in ("MAX", "MIN", "LARGE", "SMALL", "INDEX", "XLOOKUP", "VLOOKUP", "IF", "MEDIAN") and node[2]:
                return any(self._is_temporal(x) for x in node[2] if x[0] != "missing")
        dt = self.dtype_of(node)
        return dt is not None and dt.is_temporal()

    def _date_arith(self, op, a, b):
        """Dates are numbers of days in Excel: date + 5, date - date."""
        ta, tb = self._is_temporal(a), self._is_temporal(b)
        if not (ta or tb) or op not in ("+", "-"):
            return None
        A, B = self.c(a), self.c(b)
        if ta and tb:
            if op == "+":
                raise FormulaError("Two dates cannot be added")
            return (A - B).dt.total_seconds().cast(pl.Float64) / 86400.0
        if ta:
            return A + pl.duration(milliseconds=(self.num(b) * 86400000).cast(pl.Int64)) if op == "+" \
                else A - pl.duration(milliseconds=(self.num(b) * 86400000).cast(pl.Int64))
        if op == "-":
            raise FormulaError("A number minus a date is not a date")
        return B + pl.duration(milliseconds=(self.num(a) * 86400000).cast(pl.Int64))

    def _bin(self, op, a, b):
        r = self._date_arith(op, a, b)
        if r is not None:
            return r
        if op in ("+", "-", "*", "/", "^"):
            A, B = self.num(a), self.num(b)
        elif op == "&":
            A, B = self.c(a), self.c(b)
        elif a[0] == "num" or b[0] == "num":       # "5" typed as text compared with a number: compare numbers
            A = self.num(a) if b[0] == "num" else self.blankable(a, self.c(a), False)
            B = self.num(b) if a[0] == "num" else self.blankable(b, self.c(b), False)
        else:
            ta = a[0] == "str" or (self.dtype_of(a) is not None and _is_text(self.dtype_of(a)))
            tb = b[0] == "str" or (self.dtype_of(b) is not None and _is_text(self.dtype_of(b)))
            A, B = self.blankable(a, self.c(a), tb), self.blankable(b, self.c(b), ta)
        if op == "+":
            return A + B
        if op == "-":
            return A - B
        if op == "*":
            return A * B
        if op == "/":
            return pl.when(B == 0).then(pl.lit(float("inf"))).otherwise(A / B)   # shown as #DIV/0!
        if op == "^":
            return A.pow(B)
        if op == "&":
            return pl.concat_str([self.shown(a, A), self.shown(b, B)])
        # comparisons: text against a text literal is case-insensitive like Excel
        if (a[0] == "str" or b[0] == "str") and op in ("=", "<>"):
            A2, B2 = A.cast(pl.String).str.to_lowercase(), B.cast(pl.String).str.to_lowercase()
            return (A2 == B2) if op == "=" else (A2 != B2)
        return {"=": A.__eq__, "<>": A.__ne__, "<": A.__lt__, ">": A.__gt__,
                "<=": A.__le__, ">=": A.__ge__}[op](B)

    # ---- argument helpers
    def _n(self, args, lo, hi, fname):
        if not lo <= len(args) <= hi:
            want = str(lo) if lo == hi else f"{lo}-{hi}"
            raise FormulaError(f"{fname}() takes {want} arguments, got {len(args)}")

    def _lit(self, node, fname, kind=(int, float)):
        if node[0] == "neg" and node[1][0] == "num":
            return -node[1][1]
        if node[0] in ("num", "str", "bool") and isinstance(node[1], kind):
            return node[1]
        raise FormulaError(f"{fname}(): this argument must be a constant value")

    # ---- aggregates
    @staticmethod
    def _agg(e, how):
        if how == "count":
            return e.cast(pl.Float64, strict=False).count()
        if how == "counta":
            return (e.is_not_null() & (e.cast(pl.String) != "")).sum()
        if how == "countblank":
            return (e.is_null() | (e.cast(pl.String) == "")).sum()
        return getattr(e, how)()

    def _window(self, node, how):
        """Ranges that move with the row in a filled formula: B2:B4 (rolling) or B$2:B2 (running)."""
        if node[0] != "range" or self.anchor_row is None or len(node) < 7 or not node[3] or not node[4]:
            return None
        r1, r2, a1, a2 = node[3], node[4], node[5], node[6]
        if a1 and a2:
            return None
        col = self.resolve(node)
        self.deps.add(col)
        self.needs_order = True
        e = pl.col(col)
        if not a1 and not a2:
            lo, hi = sorted((r1 - 1 - self.anchor_row, r2 - 1 - self.anchor_row))
            w = hi - lo + 1
            num = e.cast(pl.Float64, strict=False)
            if w <= 64:
                # each row looks at rows i+lo .. i+hi; rows past the end of the sheet count as empty (Excel)
                parts = [num.shift(-k) for k in range(lo, hi + 1)]
                cnt = pl.sum_horizontal([p_.is_not_null().cast(pl.Int64) for p_ in parts])
                tot = pl.sum_horizontal(parts)
                fns = {"sum": lambda: tot, "count": lambda: cnt,
                       "mean": lambda: pl.when(cnt == 0).then(pl.lit(float("inf"))).otherwise(tot / cnt),
                       "min": lambda: pl.min_horizontal(parts).fill_null(0),
                       "max": lambda: pl.max_horizontal(parts).fill_null(0)}
                if how not in fns:
                    raise FormulaError("Only SUM, AVERAGE, MIN, MAX and COUNT work on moving ranges")
                return fns[how]()
            fns = {"sum": lambda: num.rolling_sum(w, min_samples=1), "mean": lambda: num.rolling_mean(w, min_samples=1),
                   "min": lambda: num.rolling_min(w, min_samples=1), "max": lambda: num.rolling_max(w, min_samples=1),
                   "count": lambda: num.is_not_null().cast(pl.Int64).rolling_sum(w, min_samples=1)}
            if how not in fns:
                raise FormulaError("Only SUM, AVERAGE, MIN, MAX and COUNT work on moving ranges")
            return fns[how]().shift(-hi)
        if a1 and not a2:
            start, off = r1 - 1, r2 - 1 - self.anchor_row
            idx = pl.int_range(pl.len())
            masked = pl.when(idx >= start).then(e.cast(pl.Float64, strict=False)).otherwise(None)
            cnt = masked.is_not_null().cast(pl.Int64).cum_sum()
            fns = {"sum": lambda: masked.fill_null(0).cum_sum(), "count": lambda: cnt,
                   "mean": lambda: masked.fill_null(0).cum_sum() / cnt,
                   "min": lambda: masked.cum_min().fill_null(strategy="forward"),
                   "max": lambda: masked.cum_max().fill_null(strategy="forward")}
            if how not in fns:
                raise FormulaError("Only SUM, AVERAGE, MIN, MAX and COUNT work on running ranges")
            res = fns[how]().shift(-off) if off else fns[how]()
            return pl.when(idx + off >= start).then(res).otherwise(None)
        raise FormulaError("Ranges like B2:B$10 (moving start, fixed end) are not supported in filled formulas")

    @staticmethod
    def _split_block(args):
        """B2:D2 -> the cells B2, C2, D2 (a row, summed across like Excel); B2:D9 -> B2:B9, C2:C9, D2:D9."""
        out = []
        for a in args:
            if a[0] == "sheet" and a[2][0] == "range" and a[2][1] != a[2][2]:
                out.extend(("sheet", a[1], x) for x in Compiler._split_block([a[2]]))
            elif a[0] == "range" and a[1] != a[2]:
                i0, i1 = sorted((letters_to_index(a[1]), letters_to_index(a[2])))
                for i in range(i0, i1 + 1):
                    L = col_letter(i)
                    if a[3] and a[3] == a[4] and bool(a[5]) == bool(a[6]):
                        out.append(("cell", L, a[3], False, bool(a[5])))
                    else:
                        out.append(("range", L, L) + tuple(a[3:]))
            else:
                out.append(a)
        return out

    def _agg_func(self, name, args):
        how = _AGG[name]
        args = self._split_block(args)
        if len(args) == 1:
            win = self._window(args[0], how)
            if win is not None:
                return win
        elif self.anchor_row is not None and all(x[0] == "range" for x in args) and how in ("sum", "count", "min", "max", "mean"):
            # a moving block such as B$2:D2 (running total over several columns)
            if how == "mean":
                sums = [self._window(x, "sum") for x in args]
                cnts = [self._window(x, "count") for x in args]
                if all(w is not None for w in sums + cnts):
                    return pl.sum_horizontal(sums) / pl.sum_horizontal(cnts)
            else:
                wins = [self._window(x, how) for x in args]
                if all(w is not None for w in wins):
                    return {"sum": pl.sum_horizontal, "count": pl.sum_horizontal, "min": pl.min_horizontal,
                            "max": pl.max_horizontal}[how](wins)
        if len(args) == 1 or any(a[0] in ("range", "sheet") for a in args):
            self.has_agg = True
        if not args:
            raise FormulaError(f"{name}() needs at least one argument")
        if len(args) == 1 or any(a[0] in ("range", "sheet") for a in args):
            return self._scalar(self._agg_combined(how, name, args))
        return self._agg_rows(how, args)

    def _agg_combined(self, how, name, args):
        if True:
            NUMERIC = ("sum", "mean", "min", "max", "product", "median", "std", "var")
            parts = [self._agg(self.num(a, False) if how in NUMERIC else self.c(a), how) for a in args]
            if len(parts) == 1:
                return parts[0]
            if how in ("sum", "count", "counta", "countblank"):
                return reduce(lambda x, y: x + y, parts)
            if how == "product":
                return reduce(lambda x, y: x * y, parts)
            if how == "min":
                return pl.min_horizontal(parts)
            if how == "max":
                return pl.max_horizontal(parts)
            if how == "mean":
                s = reduce(lambda x, y: x + y, [self.num(a, False).sum() for a in args])
                n = reduce(lambda x, y: x + y, [self.num(a, False).count() for a in args])
                return pl.when(n == 0).then(pl.lit(float("inf"))).otherwise(s / n)
            raise FormulaError(f"{name}() works on one range at a time")

    def _agg_rows(self, how, args):
        es = [self.num(a, False) if how not in ("count", "counta", "countblank") else self.c(a) for a in args]
        if how == "sum":
            return pl.sum_horizontal(es)
        if how == "mean":       # AVERAGE of only empty cells is #DIV/0! in Excel
            return pl.when(pl.all_horizontal([e.is_null() for e in es])).then(pl.lit(float("inf"))) \
                .otherwise(pl.mean_horizontal(es))
        if how == "min":        # MIN/MAX of only empty cells is 0 in Excel
            return pl.min_horizontal(es).fill_null(0)
        if how == "max":
            return pl.max_horizontal(es).fill_null(0)
        if how == "product":
            return reduce(lambda x, y: x * y, es)
        if how == "count":
            return pl.sum_horizontal([e.cast(pl.Float64, strict=False).is_not_null().cast(pl.Int64) for e in es])
        if how == "counta":
            return pl.sum_horizontal([(e.is_not_null() & (e.cast(pl.String) != "")).cast(pl.Int64) for e in es])
        if how == "countblank":
            return pl.sum_horizontal([(e.is_null() | (e.cast(pl.String) == "")).cast(pl.Int64) for e in es])
        lst = pl.concat_list([e.cast(pl.Float64) for e in es])
        return {"median": lst.list.median(), "std": lst.list.std(), "var": lst.list.var()}[how]

    def f_SUMPRODUCT(self, args):
        self.has_agg = True
        if not args:
            raise FormulaError("SUMPRODUCT() needs arguments")
        return self._scalar(reduce(lambda x, y: x * y, [self.c(a) for a in args]).sum())

    # ---- conditional aggregates
    def _crit(self, rng_expr, crit_node):
        if crit_node[0] == "str":
            m = re.match(r"^(<=|>=|<>|<|>|=)?(.*)$", crit_node[1], re.S)
            op, val = m.group(1) or "=", m.group(2)
            try:
                num = float(val.replace(",", "."))
                is_num = val.strip() != ""
            except ValueError:
                num, is_num = None, False
            if is_num:
                e = rng_expr.cast(pl.Float64, strict=False)
                return {"=": e == num, "<>": e != num, "<": e < num, ">": e > num,
                        "<=": e <= num, ">=": e >= num}[op]
            s = rng_expr.cast(pl.String)
            if val == "" and op in ("=", "<>"):
                blank = s.is_null() | (s == "")
                return blank if op == "=" else ~blank
            if op in ("=", "<>"):
                if "*" in val or "?" in val:
                    pat = "(?i)^" + re.escape(val).replace(r"\*", ".*").replace(r"\?", ".") + "$"
                    cond = s.str.contains(pat)
                else:
                    cond = s.str.to_lowercase() == val.lower()
                return cond if op == "=" else ~cond
            return {"<": s < val, ">": s > val, "<=": s <= val, ">=": s >= val}[op]
        return _lookup_key(rng_expr) == _lookup_key(self.c(crit_node))

    def _has_row_ref(self, node):
        """True when an expression uses a value from the current row (a [Column], or a relative cell like A2)."""
        if isinstance(node, (list, tuple)):
            if node and node[0] in ("bracket", "name", "cell") and isinstance(node[0], str):
                return self._per_row(node) if node[0] != "name" or self.lower.get(node[1].lower()) is not None else False
            return any(self._has_row_ref(x) for x in node if isinstance(x, (list, tuple)))
        return False

    def _per_row(self, node):
        """True when a criterion changes from row to row (A2 in a filled formula, [Column])."""
        if node[0] in ("bin", "func", "neg"):
            return self._has_row_ref(node[1:])
        if node[0] in ("bracket", "name"):
            return node[0] == "bracket" or self.lower.get(node[1].lower()) is not None or \
                bool(re.fullmatch(r"[A-Za-z]{1,3}", node[1]))
        return node[0] == "cell" and self.anchor_row is not None and not (len(node) > 4 and node[4])

    def _grouped_if(self, how, pairs, target=None, fname="COUNTIF"):
        """COUNTIF(A:A, A2) filled down: for every row, count/sum/average the rows whose A equals this row's A.
        Computed once per formula with a group-by, then looked up per row (fast on millions of rows).
        The ranges may also be columns of ONE other sheet: SUMIFS(Sales!C:C, Sales!A:A, [Product])."""
        if self.frame is None:
            raise FormulaError(f"{fname}() with a criterion from each row is not available here")
        if any(c_[0] in ("bin", "func", "neg") for _, c_ in pairs):
            return self._dyn_ifs(how, pairs, target, fname)
        nodes = [r for r, _ in pairs] + ([target] if target is not None else [])
        sheets = {n[1].lower() for n in nodes if n[0] == "sheet"}
        if sheets and (len(sheets) > 1 or any(n[0] != "sheet" for n in nodes)):
            raise FormulaError(f"{fname}(): all the ranges must be on the same sheet")
        if sheets:
            src, comp = self._other_sheet(next(n for n in nodes if n[0] == "sheet"))
            first = next(n for n in nodes if n[0] == "sheet")[2]
            if first[0] == "range" and first[3]:
                src = src.slice(first[3] - 1, (first[4] - first[3] + 1) if first[4] else None)
            res_ = lambda n: comp.resolve(n[2])
            local = False
        else:
            src, comp, local = self.frame, self, True
            res_ = self.resolve
        keys_all, keys_row, conds = [], [], []
        for rng, crit in pairs:
            col = res_(rng)
            if local:
                self.deps.add(col)
            if self._per_row(crit):
                keys_all.append(_lookup_key(pl.col(col)))
                keys_row.append(_lookup_key(self.c(crit)))
            else:
                conds.append(self._crit(pl.col(col), crit).fill_null(False))
        sel = [pl.concat_str(keys_all, separator="\x1f").alias("k")]
        if target is not None:
            tcol = res_(target)
            if local:
                self.deps.add(tcol)
            sel.append(pl.col(tcol).cast(pl.Float64, strict=False).alias("v"))
        if conds:
            sel.append(pl.all_horizontal(conds).alias("c"))
        tbl = src.lazy().select(*sel) if isinstance(src, pl.DataFrame) else src.select(*sel)
        if conds:
            tbl = tbl.filter(pl.col("c"))
        tbl = tbl.filter(pl.col("k").is_not_null() & (pl.col("k") != ""))
        agg = {"count": pl.len().cast(pl.Float64), "sum": pl.col("v").sum(), "mean": pl.col("v").mean(),
               "max": pl.col("v").max(), "min": pl.col("v").min()}[how]
        tbl = tbl.group_by("k").agg(agg.alias("r"))
        if isinstance(tbl, pl.LazyFrame):
            tbl = tbl.collect()
        default = {"count": 0.0, "sum": 0.0, "mean": float("inf"), "max": 0.0, "min": 0.0}[how]
        key = pl.concat_str(keys_row, separator="\x1f")
        res = key.replace_strict(tbl["k"], tbl["r"].cast(pl.Float64), default=default, return_dtype=pl.Float64)
        return res.cast(pl.Int64) if how == "count" else res

    def _dyn_ifs(self, how, pairs, target, fname):
        """Criteria built from the row, like ">="&[Date] or "<"&B2: evaluated once per DISTINCT combination."""
        frame = self.frame
        if isinstance(frame, pl.LazyFrame):
            frame = frame.collect()
        nodes = [r for r, _ in pairs] + ([target] if target is not None else [])
        sheets = {n[1].lower() for n in nodes if n[0] == "sheet"}
        if sheets and (len(sheets) > 1 or any(n[0] != "sheet" for n in nodes)):
            raise FormulaError(f"{fname}(): all the ranges must be on the same sheet")
        if sheets:
            src, comp = self._other_sheet(next(n for n in nodes if n[0] == "sheet"))
            res_ = lambda n: comp.resolve(n[2])
            local = False
        else:
            src, comp, local = frame, self, True
            res_ = self.resolve
        cols = [res_(r) for r, _ in pairs]
        tcol = res_(target) if target is not None else None
        if local:
            self.deps.update(cols + ([tcol] if tcol else []))
        crit_exprs = [self.c(c_).cast(pl.String) if c_[0] != "str" else pl.lit(c_[1]) for _, c_ in pairs]
        crit_exprs = [e.cast(pl.String) for e in crit_exprs]
        uniq = frame.select([e.alias(f"c{i}") for i, e in enumerate(crit_exprs)]).unique()
        if uniq.height * max(src.height, 1) > 400_000_000:
            raise FormulaError(f"{fname}(): too many different criteria for this size; use a plain column as criterion")
        rows_out = []
        for vals in uniq.iter_rows():
            if any(v is None for v in vals):
                rows_out.append(None)
                continue
            conds = [self._crit(pl.col(c_), ("str", v)).fill_null(False) for c_, v in zip(cols, vals)]
            sub = src.filter(pl.all_horizontal(conds))
            if how == "count":
                rows_out.append(float(sub.height))
            else:
                v_ = sub.get_column(tcol).cast(pl.Float64, strict=False)
                r_ = {"sum": v_.sum, "mean": v_.mean, "max": v_.max, "min": v_.min}[how]()
                rows_out.append(r_)
        default = {"count": 0.0, "sum": 0.0, "mean": float("inf"), "max": 0.0, "min": 0.0}[how]
        rows_out = [default if (r_ is None) else r_ for r_ in rows_out]
        keys = [("\x1f".join("" if v is None else v for v in vals)) for vals in uniq.iter_rows()]
        key = pl.concat_str([e.fill_null("") for e in crit_exprs], separator="\x1f")
        res = key.replace_strict(pl.Series(keys, dtype=pl.String), pl.Series(rows_out, dtype=pl.Float64),
                                 default=default, return_dtype=pl.Float64)
        return res.cast(pl.Int64) if how == "count" else res

    def f_COUNTIF(self, args):
        self._n(args, 2, 2, "COUNTIF")
        if self._per_row(args[1]):
            return self._grouped_if("count", [(args[0], args[1])])
        self.has_agg = True
        return self._scalar(self._crit(self.c(args[0]), args[1]).fill_null(False).sum())

    def f_SUMIF(self, args):
        self._n(args, 2, 3, "SUMIF")
        if self._per_row(args[1]):
            return self._grouped_if("sum", [(args[0], args[1])], args[2] if len(args) == 3 else args[0], "SUMIF")
        self.has_agg = True
        cond = self._crit(self.c(args[0]), args[1]).fill_null(False)
        target = self.c(args[2] if len(args) == 3 else args[0])
        return self._scalar(target.filter(cond).sum())

    def f_AVERAGEIF(self, args):
        self._n(args, 2, 3, "AVERAGEIF")
        if self._per_row(args[1]):
            return self._grouped_if("mean", [(args[0], args[1])], args[2] if len(args) == 3 else args[0], "AVERAGEIF")
        self.has_agg = True
        cond = self._crit(self.c(args[0]), args[1]).fill_null(False)
        target = self.c(args[2] if len(args) == 3 else args[0])
        return self._scalar(target.filter(cond).mean())

    def _multi_cond(self, pairs, fname):
        self.has_agg = True
        if len(pairs) % 2 or not pairs:
            raise FormulaError(f"{fname}() needs range/criteria pairs")
        conds = [self._crit(self.c(pairs[i]), pairs[i + 1]).fill_null(False) for i in range(0, len(pairs), 2)]
        return pl.all_horizontal(conds)

    def _pairs_per_row(self, pairs):
        if len(pairs) % 2 == 0 and any(self._per_row(pairs[i + 1]) for i in range(0, len(pairs), 2)):
            return [(pairs[i], pairs[i + 1]) for i in range(0, len(pairs), 2)]
        return None

    def f_COUNTIFS(self, args):
        pr = self._pairs_per_row(args)
        if pr:
            return self._grouped_if("count", pr, fname="COUNTIFS")
        return self._scalar(self._multi_cond(args, "COUNTIFS").sum())

    def f_SUMIFS(self, args):
        pr = self._pairs_per_row(args[1:])
        if pr:
            return self._grouped_if("sum", pr, args[0], "SUMIFS")
        return self._scalar(self.c(args[0]).filter(self._multi_cond(args[1:], "SUMIFS")).sum())

    def f_AVERAGEIFS(self, args):
        pr = self._pairs_per_row(args[1:])
        if pr:
            return self._grouped_if("mean", pr, args[0], "AVERAGEIFS")
        return self._scalar(self.c(args[0]).filter(self._multi_cond(args[1:], "AVERAGEIFS")).mean())

    def f_MAXIFS(self, args):
        pr = self._pairs_per_row(args[1:])
        if pr:
            return self._grouped_if("max", pr, args[0], "MAXIFS")
        return self._scalar(self.c(args[0]).filter(self._multi_cond(args[1:], "MAXIFS")).max())

    def f_MINIFS(self, args):
        pr = self._pairs_per_row(args[1:])
        if pr:
            return self._grouped_if("min", pr, args[0], "MINIFS")
        return self._scalar(self.c(args[0]).filter(self._multi_cond(args[1:], "MINIFS")).min())

    # ---- logic
    def f_IF(self, args):
        self._n(args, 2, 3, "IF")
        other = self.c(args[2]) if len(args) == 3 else pl.lit(None)
        return pl.when(self.c(args[0])).then(self.c(args[1])).otherwise(other)

    def f_IFS(self, args):
        if len(args) < 2 or len(args) % 2:
            raise FormulaError("IFS() needs condition/value pairs")
        chain = pl.when(self.c(args[0])).then(self.c(args[1]))
        for i in range(2, len(args), 2):
            chain = chain.when(self.c(args[i])).then(self.c(args[i + 1]))
        return chain.otherwise(None)

    def f_AND(self, args):
        if len(args) == 1 and self.colish(args[0]):
            self.has_agg = True
            return self._scalar(self.c(args[0]).all())
        return pl.all_horizontal([self.c(a) for a in args])

    def f_OR(self, args):
        if len(args) == 1 and self.colish(args[0]):
            self.has_agg = True
            return self._scalar(self.c(args[0]).any())
        return pl.any_horizontal([self.c(a) for a in args])

    def f_NOT(self, args):
        self._n(args, 1, 1, "NOT")
        return ~self.c(args[0])

    def f_XOR(self, args):
        return reduce(lambda x, y: x ^ y, [self.c(a) for a in args])

    def f_IFERROR(self, args):
        self._n(args, 2, 2, "IFERROR")
        v = self.c(args[0])
        return pl.coalesce([pl.when(v.cast(pl.Float64, strict=False).is_infinite().fill_null(False)).then(None).otherwise(v), self.c(args[1])])

    f_IFNA = f_IFERROR

    # ---- dynamic arrays (Excel 365): the list is written into the cells below the formula
    def _array(self, node):
        """A list argument. Nested array functions return their list unpadded."""
        if node[0] == "func" and _ALIASES.get(node[1], node[1]) in SPILL_FUNCS:
            return getattr(self, "f_" + _ALIASES.get(node[1], node[1]))(node[2])
        return self.c(node)

    def spill(self, arr):
        """Pad a list to the table height; with an anchor row the list starts at that row."""
        self.has_agg = True
        idx = pl.int_range(pl.len())
        if self.anchor_row:
            idx = idx - self.anchor_row
        # one extra null at the end stands for "past the end of the list"; gather is linear in the table height
        # (a list broadcast to every row would need memory for height x height values)
        padded = arr.extend_constant(None, 1)
        slot = pl.min_horizontal(idx.clip(lower_bound=0), padded.len() - 1)
        return pl.when(idx >= 0).then(padded.gather(slot))

    def _mark(self, arr, top=None):
        self.has_agg = True
        return arr

    def _arr_keys(self, arr):
        """Text compares without regard to case (like Excel's UNIQUE and SORT)."""
        return arr.cast(pl.String).str.to_lowercase() if self._is_textish(arr) else arr

    def _is_textish(self, arr):
        try:
            return pl.select(arr.head(1)).to_series().dtype == pl.String
        except Exception:  # noqa: BLE001       # a list made from a column: ask the table for its type
            if self.frame is None:
                return False
            try:
                return self._fsel(arr.head(1).alias("__t")).schema["__t"] == pl.String
            except Exception:  # noqa: BLE001
                return False

    def f_UNIQUE(self, a):
        """UNIQUE(range, [by_col], [exactly_once]): distinct values in order of appearance (blanks left out)."""
        self._n(a, 1, 3, "UNIQUE")
        if a[0][0] in ("range", "sheet") and len(self._col_nodes(a[0])) > 1:
            raise FormulaError("UNIQUE works on one column at a time (a list can only fill one column of cells)")
        arr = self._array(a[0]).drop_nulls()
        once = len(a) > 2 and a[2][0] in ("bool", "num") and bool(a[2][1])
        key = self._arr_keys(arr)
        return self._mark(arr.filter(key.is_unique() if once else key.is_first_distinct()))

    def f_SORT(self, a):
        """SORT(range, [sort_index], [sort_order], [by_col]): order 1 = ascending (default), -1 = descending."""
        self._n(a, 1, 4, "SORT")
        desc = False
        if len(a) >= 3 and a[2][0] != "missing":
            desc = float(self._lit(a[2], "SORT")) < 0
        arr = self._array(a[0]).drop_nulls()
        return self._mark(arr.sort_by(self._arr_keys(arr), descending=desc, maintain_order=True))

    def f_FILTER(self, a):
        """FILTER(range, condition, [if_empty]): the values of range where condition is TRUE."""
        self._n(a, 2, 3, "FILTER")
        cond = self._array(a[1])
        out = self._array(a[0]).filter(cond.fill_null(False))
        if len(a) == 3 and a[2][0] != "missing":
            alt = self.c(a[2])
            if a[2][0] == "str" and not self._is_textish(out):
                out = out.cast(pl.String)
            elif a[2][0] == "num" and self._is_textish(out):
                alt = alt.cast(pl.String)
            return self._mark(out.append(alt).head(pl.max_horizontal(out.len(), 1)))
        return self._mark(out)

    def f_SEQUENCE(self, a):
        """SEQUENCE(rows, [columns], [start], [step]): 1, 2, 3 … down from the formula cell."""
        self._n(a, 1, 4, "SEQUENCE")
        n = int(self._lit(a[0], "SEQUENCE"))
        start = self._lit(a[2], "SEQUENCE") if len(a) > 2 else 1
        step = self._lit(a[3], "SEQUENCE") if len(a) > 3 else 1
        if n < 0 or n > 100_000_000:
            raise FormulaError("SEQUENCE(): rows must be between 0 and 100,000,000")
        self.has_agg = True
        return pl.int_range(0, n, dtype=pl.Int64) * step + start

    def f_TEXTBEFORE(self, a):
        """TEXTBEFORE(text, delimiter, [instance]): the text before the delimiter (empty when not found)."""
        self._n(a, 2, 3, "TEXTBEFORE")
        d = self._lit(a[1], "TEXTBEFORE", str)
        k = int(self._lit(a[2], "TEXTBEFORE")) if len(a) > 2 else 1
        parts = self._s(a[0]).str.split(d)
        return pl.when(parts.list.len() > k).then(parts.list.slice(0, k).list.join(d))

    def f_TEXTAFTER(self, a):
        """TEXTAFTER(text, delimiter, [instance]): the text after the delimiter (empty when not found)."""
        self._n(a, 2, 3, "TEXTAFTER")
        d = self._lit(a[1], "TEXTAFTER", str)
        k = int(self._lit(a[2], "TEXTAFTER")) if len(a) > 2 else 1
        parts = self._s(a[0]).str.split(d)
        return pl.when(parts.list.len() > k).then(parts.list.slice(k).list.join(d))

    def f_SWITCH(self, a):
        """SWITCH(value, match1, result1, [match2, result2, …], [default])."""
        if len(a) < 3:
            raise FormulaError("SWITCH() needs a value and at least one match/result pair")
        v = self.c(a[0])
        pairs, default = a[1:], None
        if len(pairs) % 2:
            default = pairs[-1]
            pairs = pairs[:-1]
        e = None
        for i in range(0, len(pairs), 2):
            m, r = self.c(pairs[i]), self.c(pairs[i + 1])
            e = pl.when(v == m).then(r) if e is None else e.when(v == m).then(r)
        return e.otherwise(self.c(default)) if default is not None else e.otherwise(None)

    def f_CHOOSE(self, a):
        """CHOOSE(index, value1, value2, …): value number index."""
        if len(a) < 2:
            raise FormulaError("CHOOSE() needs an index and at least one value")
        idx = self.c(a[0]).cast(pl.Int64, strict=False)
        e = None
        for i, node in enumerate(a[1:], 1):
            r = self.c(node)
            e = pl.when(idx == i).then(r) if e is None else e.when(idx == i).then(r)
        return e.otherwise(None)

    def f_RANK(self, a):
        """RANK(value, column, [order]): 1 = the largest (order 0) or the smallest (order 1)."""
        self._n(a, 2, 3, "RANK")
        asc = bool(self._lit(a[2], "RANK")) if len(a) > 2 else False
        self.has_agg = True
        if a[1][0] == "sheet":
            srt = self.num(a[1], False).drop_nulls().sort()
            ser = pl.select(srt).to_series()
            v = self.num(a[0])
            if asc:
                return pl.lit(ser).search_sorted(v, side="left").cast(pl.Int64) + 1
            return (ser.len() - pl.lit(ser).search_sorted(v, side="right")).cast(pl.Int64) + 1
        col = self.num(a[1])
        return col.rank("min", descending=not asc).cast(pl.Int64)

    def _series_of(self, node, fname):
        """The values of a column (this sheet or another one) as a plain Series, for INDEX / MATCH."""
        if node[0] == "sheet":
            if node[2][0] == "cell":
                return pl.select(self.c(node)).to_series()
            frame, other = self._other_sheet(node)
            ser = frame.get_column(other.resolve(node[2]))
            inner = node[2]
            if inner[0] == "range" and inner[3]:
                ser = ser.slice(inner[3] - 1, (inner[4] - inner[3] + 1) if inner[4] else None)
            return ser
        if node[0] == "func" and _ALIASES.get(node[1], node[1]) in SPILL_FUNCS:
            return pl.select(self._array(node)).to_series()
        if self.colish(node):
            col = self.resolve(node)
            if self.frame is None:
                raise FormulaError(f"{fname}() is not available here")
            self.deps.add(col)
            key, objs = self._frame_index_key(self.frame, "col", col)
            import lookupindex
            ser = lookupindex.cached(key, objs, lambda: self._fsel(pl.col(col)).get_column(col))
            if node[0] == "range" and node[3]:
                ser = ser.slice(node[3] - 1, (node[4] - node[3] + 1) if node[4] else None)
            return ser
        raise FormulaError(f"{fname}() needs a column like [Name] or A:A")

    # ===================================================================== 2D lists (several columns)
    MAX_SPILL_COLS = 1000

    def _eval_series(self, node, fname):
        """Any list-like argument as an eager Series (a column, a nested list, or a per-row expression)."""
        if node[0] in ("sheet", "range", "bracket", "name") or (node[0] == "func" and
                                                                 _ALIASES.get(node[1], node[1]) in SPILL_FUNCS):
            return self._series_of(node, fname)
        e = self.c(node)
        if self.frame is None:
            return pl.select(e).to_series()
        return self._fsel(e.alias("__v")).get_column("__v")

    def _fsel(self, *exprs):
        """Evaluate expressions on this sheet's data (memory table, lazy plan or the large-file proxy)."""
        fr = self.frame
        if isinstance(fr, pl.LazyFrame):
            return fr.select(*exprs).collect()
        return fr.select(*exprs)

    @staticmethod
    def _frame_of(cols):
        cols = list(cols)
        n = max((c.len() for c in cols), default=0)
        out = []
        for i, c in enumerate(cols):
            c = c.rename(f"c{i}")
            if c.len() < n:
                c = c.extend_constant(None, n - c.len()) if c.dtype != pl.Null else pl.Series(f"c{i}", [None] * n)
            out.append(c)
        return pl.DataFrame(out) if out else pl.DataFrame()

    def _grid(self, node, fname="list"):
        """A rectangular list (eager DataFrame, columns c0, c1 ...) for the 2D list functions."""
        self.has_agg = True
        if node[0] == "func":
            name = _ALIASES.get(node[1], node[1])
            fn = getattr(self, "g_" + name, None)
            if fn is not None:
                df = fn(node[2])
                return df.rename({c: f"c{i}" for i, c in enumerate(df.columns)})
        if node[0] in ("range", "sheet"):
            return self._frame_of(self._series_of(c, fname) for c in self._col_nodes(node))
        return self._frame_of([self._eval_series(node, fname)])

    def _row_keys(self, df):
        """Text compares without regard to case (like Excel)."""
        return [pl.col(c).cast(pl.String).str.to_lowercase() if df.schema[c] == pl.String else pl.col(c)
                for c in df.columns]

    def _nonblank_rows(self, df):
        if not df.width:
            return df
        return df.filter(~pl.all_horizontal([pl.col(c).is_null() for c in df.columns]))

    def g_UNIQUE(self, a):
        self._n(a, 1, 3, "UNIQUE")
        df = self._nonblank_rows(self._grid(a[0], "UNIQUE"))
        by_col = len(a) > 1 and a[1][0] in ("bool", "num") and bool(a[1][1])
        once = len(a) > 2 and a[2][0] in ("bool", "num") and bool(a[2][1])
        if by_col:
            df = self._transpose(df)
        k = df.with_columns([e.alias(f"__k{i}") for i, e in enumerate(self._row_keys(df))])
        keys = [f"__k{i}" for i in range(df.width)]
        if once:
            k = k.filter(pl.len().over(keys) == 1)
        else:
            k = k.unique(subset=keys, keep="first", maintain_order=True)
        out = k.select(df.columns)
        return self._transpose(out) if by_col else out

    def g_SORT(self, a):
        self._n(a, 1, 4, "SORT")
        df = self._nonblank_rows(self._grid(a[0], "SORT"))
        idx = int(self._lit(a[1], "SORT")) if len(a) > 1 and a[1][0] != "missing" else 1
        desc = len(a) > 2 and a[2][0] != "missing" and float(self._lit(a[2], "SORT")) < 0
        by_col = len(a) > 3 and a[3][0] in ("bool", "num") and bool(a[3][1])
        if by_col:
            df = self._transpose(df)
        if not 1 <= idx <= max(df.width, 1):
            raise FormulaError("SORT(): the sort column is outside the list")
        if df.width:
            key = self._row_keys(df)[idx - 1]
            df = df.with_columns(key.alias("__k")).sort("__k", descending=desc, nulls_last=True,
                                                       maintain_order=True).drop("__k")
        return self._transpose(df) if by_col else df

    def g_SORTBY(self, a):
        if len(a) < 2:
            raise FormulaError("SORTBY(array, by_array, [sort_order], …)")
        df = self._grid(a[0], "SORTBY")
        by, desc, i = [], [], 1
        while i < len(a):
            by.append(self._key_series(self._eval_series(a[i], "SORTBY"))[0])
            order = a[i + 1] if i + 1 < len(a) else None
            desc.append(bool(order is not None and order[0] in ("num", "neg") and self._lit(order, "SORTBY") < 0))
            i += 2
        if any(b.len() != df.height for b in by):
            raise FormulaError("SORTBY(): the lists must have the same number of rows")
        tmp = df.with_columns([b.alias(f"__b{j}") for j, b in enumerate(by)])
        return tmp.sort([f"__b{j}" for j in range(len(by))], descending=desc, maintain_order=True).select(df.columns)

    def g_FILTER(self, a):
        self._n(a, 2, 3, "FILTER")
        df = self._grid(a[0], "FILTER")
        cond = self._eval_series(a[1], "FILTER")
        if cond.len() != df.height:
            n = min(cond.len(), df.height)
            df, cond = df.head(n), cond.head(n)
        out = df.filter(cond.cast(pl.Boolean, strict=False).fill_null(False))
        if out.height == 0 and len(a) == 3 and a[2][0] != "missing":
            v = self._lit(a[2], "FILTER", (int, float, str, bool))
            return pl.DataFrame({c: [v if i == 0 else None] for i, c in enumerate(df.columns)},
                                schema={c: (pl.String if isinstance(v, str) and i == 0 else
                                            (pl.Float64 if i == 0 else df.schema[c])) for i, c in enumerate(df.columns)})
        return out

    def g_TAKE(self, a):
        self._n(a, 2, 3, "TAKE")
        df = self._grid(a[0], "TAKE")
        if a[1][0] != "missing":
            n = int(self._lit(a[1], "TAKE"))
            df = df.head(n) if n >= 0 else df.tail(-n)
        if len(a) > 2 and a[2][0] != "missing":
            k = int(self._lit(a[2], "TAKE"))
            df = df.select(df.columns[:k] if k >= 0 else df.columns[k:])
        return df

    def g_DROP(self, a):
        self._n(a, 2, 3, "DROP")
        df = self._grid(a[0], "DROP")
        if a[1][0] != "missing":
            n = int(self._lit(a[1], "DROP"))
            df = df.slice(n) if n >= 0 else df.head(max(df.height + n, 0))
        if len(a) > 2 and a[2][0] != "missing":
            k = int(self._lit(a[2], "DROP"))
            df = df.select(df.columns[k:] if k >= 0 else df.columns[:k])
        return df

    def g_CHOOSECOLS(self, a):
        if len(a) < 2:
            raise FormulaError("CHOOSECOLS(array, col_num1, [col_num2], …)")
        df = self._grid(a[0], "CHOOSECOLS")
        out = []
        for i, n in enumerate(a[1:]):
            k = int(self._lit(n, "CHOOSECOLS"))
            j = k - 1 if k > 0 else df.width + k
            if k == 0 or not 0 <= j < df.width:
                raise FormulaError(f"CHOOSECOLS(): column {k} is outside the list ({df.width} columns)")
            out.append(df.to_series(j).rename(f"c{i}"))
        return pl.DataFrame(out)

    def g_CHOOSEROWS(self, a):
        if len(a) < 2:
            raise FormulaError("CHOOSEROWS(array, row_num1, [row_num2], …)")
        df = self._grid(a[0], "CHOOSEROWS")
        idx = []
        for n in a[1:]:
            k = int(self._lit(n, "CHOOSEROWS"))
            j = k - 1 if k > 0 else df.height + k
            if k == 0 or not 0 <= j < df.height:
                raise FormulaError(f"CHOOSEROWS(): row {k} is outside the list ({df.height:,} rows)")
            idx.append(j)
        return df[idx]

    def _transpose(self, df):
        if df.height > self.MAX_SPILL_COLS:
            raise FormulaError(f"TRANSPOSE(): {df.height:,} rows would become {df.height:,} columns – the limit "
                               f"is {self.MAX_SPILL_COLS:,}. Use TAKE or FILTER to make the list shorter first.")
        if not df.width or not df.height:
            return pl.DataFrame()
        if len(set(df.dtypes)) > 1:
            df = df.with_columns([pl.col(c).cast(pl.String) for c in df.columns])
        return df.transpose()

    def g_TRANSPOSE(self, a):
        self._n(a, 1, 1, "TRANSPOSE")
        return self._transpose(self._grid(a[0], "TRANSPOSE"))

    def g_HSTACK(self, a):
        if not a:
            raise FormulaError("HSTACK(array1, [array2], …)")
        cols = []
        for n in a:
            g = self._grid(n, "HSTACK")
            cols += [g.to_series(i) for i in range(g.width)]
        return self._frame_of(cols)

    def g_VSTACK(self, a):
        if not a:
            raise FormulaError("VSTACK(array1, [array2], …)")
        parts = [self._grid(n, "VSTACK") for n in a]
        w = max(p.width for p in parts)
        fixed = []
        for p in parts:
            p = p.rename({c: f"c{i}" for i, c in enumerate(p.columns)})
            for i in range(p.width, w):
                p = p.with_columns(pl.lit(None).alias(f"c{i}"))
            fixed.append(p)
        try:
            return pl.concat(fixed, how="vertical_relaxed")
        except Exception:  # noqa: BLE001        # mixed text and numbers in one column: show all as text
            return pl.concat([p.with_columns([pl.col(c).cast(pl.String) for c in p.columns]) for p in fixed],
                             how="vertical")

    def g_SEQUENCE(self, a):
        self._n(a, 1, 4, "SEQUENCE")
        n = int(self._lit(a[0], "SEQUENCE"))
        k = int(self._lit(a[1], "SEQUENCE")) if len(a) > 1 and a[1][0] != "missing" else 1
        start = self._lit(a[2], "SEQUENCE") if len(a) > 2 and a[2][0] != "missing" else 1
        step = self._lit(a[3], "SEQUENCE") if len(a) > 3 and a[3][0] != "missing" else 1
        if n < 0 or k < 1 or n * k > 100_000_000 or k > self.MAX_SPILL_COLS:
            raise FormulaError("SEQUENCE(): too many values")
        return pl.DataFrame([pl.Series(f"c{j}", [start + (i * k + j) * step for i in range(n)]) for j in range(k)])

    def g_TOCOL(self, a):
        self._n(a, 1, 3, "TOCOL")
        g = self._grid(a[0], "TOCOL")
        parts = [g.to_series(i) for i in range(g.width)]
        if len({p.dtype for p in parts}) > 1:
            parts = [p.cast(pl.String) for p in parts]
        s = pl.concat([p.rename("c0") for p in parts]) if parts else pl.Series("c0", [])
        if len(a) > 1 and a[1][0] == "num" and a[1][1] in (1, 3):
            s = s.drop_nulls()
        return pl.DataFrame([s])

    def f_TRANSPOSE(self, a):
        return self._mark(pl.lit(self.g_TRANSPOSE(a).to_series(0)))

    def f_CHOOSECOLS(self, a):
        return self._mark(pl.lit(self.g_CHOOSECOLS(a).to_series(0)))

    def f_CHOOSEROWS(self, a):
        return self._mark(pl.lit(self.g_CHOOSEROWS(a).to_series(0)))

    def f_HSTACK(self, a):
        return self._mark(pl.lit(self.g_HSTACK(a).to_series(0)))

    def f_VSTACK(self, a):
        return self._mark(pl.lit(self.g_VSTACK(a).to_series(0)))

    def f_SPILLCOL(self, a):
        """Internal: column k of a list that is several columns wide (written by Gigarow in the cells to the right)."""
        self._n(a, 2, 2, "SPILLCOL")
        k = int(self._lit(a[0], "SPILLCOL"))
        g = self._grid(a[1])
        if 1 <= k <= g.width:
            return self._mark(pl.lit(g.to_series(k - 1)))
        return self._mark(pl.lit(pl.Series([], dtype=pl.String)))

    def _kth(self, a, fname, desc):
        self._n(a, 2, 2, fname)
        k = int(self._lit(a[1], fname))
        if k < 1:
            raise FormulaError(f"{fname}(): k must be 1 or more")
        self.has_agg = True
        return self._scalar(self.num(a[0], False).drop_nulls().sort(descending=desc).slice(k - 1, 1).first())

    def f_LARGE(self, a):
        return self._kth(a, "LARGE", True)

    def f_SMALL(self, a):
        return self._kth(a, "SMALL", False)

    def f_PERCENTILE(self, a):
        self._n(a, 2, 2, "PERCENTILE")
        q = float(self._lit(a[1], "PERCENTILE"))
        if not 0 <= q <= 1:
            raise FormulaError("PERCENTILE(): k must be between 0 and 1")
        self.has_agg = True
        return self._scalar(self.num(a[0], False).quantile(q, "linear"))

    def f_QUARTILE(self, a):
        self._n(a, 2, 2, "QUARTILE")
        q = int(self._lit(a[1], "QUARTILE"))
        if not 0 <= q <= 4:
            raise FormulaError("QUARTILE(): quart must be 0 to 4")
        self.has_agg = True
        return self._scalar(self.num(a[0], False).quantile(q / 4, "linear"))

    def f_SUBTOTAL(self, a):
        """SUBTOTAL(9, range): 1 AVERAGE, 2 COUNT, 3 COUNTA, 4 MAX, 5 MIN, 6 PRODUCT, 7 STDEV, 9 SUM (+100 = same)."""
        if len(a) < 2:
            raise FormulaError("SUBTOTAL(function_num, range)")
        n = int(self._lit(a[0], "SUBTOTAL")) % 100
        names = {1: "AVERAGE", 2: "COUNT", 3: "COUNTA", 4: "MAX", 5: "MIN", 6: "PRODUCT", 7: "STDEV", 9: "SUM",
                 10: "VAR", 11: "MEDIAN"}
        if n not in names:
            raise FormulaError("SUBTOTAL: function number must be 1-7, 9 or 101-107, 109")
        return self._agg_func(names[n], a[1:])

    def f_ISDUPLICATE(self, args):
        """ISDUPLICATE(col1, [col2], …): TRUE on rows whose values appear more than once (filter for duplicates)."""
        if not args:
            raise FormulaError("ISDUPLICATE() needs at least one column")
        self.has_agg = True
        es = [self.c(a) for a in args]
        return (pl.struct(es) if len(es) > 1 else es[0]).is_duplicated()

    def f_INLIST(self, args):
        """INLIST(value, "a", "b", ...): TRUE when the value (as text) is one of the listed texts.
        Used by the column filter menu (ticked values)."""
        if not args:
            raise FormulaError("INLIST() needs a value and a list")
        vals = []
        for n in args[1:]:
            if n[0] not in ("str", "num", "bool"):
                raise FormulaError("INLIST() takes a value followed by fixed texts or numbers")
            vals.append(str(n[1]))
        e = self.c(args[0]).cast(pl.String)
        return e.is_in(pl.Series(vals, dtype=pl.String).implode())

    def f_INLISTI(self, args):
        """INLISTI(value, "a", "b", ...): like INLIST but ignores case and end spaces, and 1 equals 1.0.
        Used by the column filter's "list of values" (pasted from Excel)."""
        if not args:
            raise FormulaError("INLISTI() needs a value and a list")
        vals = []
        for n in args[1:]:
            if n[0] not in ("str", "num", "bool"):
                raise FormulaError("INLISTI() takes a value followed by fixed texts or numbers")
            vals.append(str(n[1]))
        ser = pl.Series("k", vals, dtype=pl.String).to_frame().select(_lookup_key(pl.col("k"))).to_series()
        return _lookup_key(self.c(args[0])).is_in(ser.implode())

    def f_ISBLANK(self, args):
        e = self.c(args[0])
        return e.is_null() | (e.cast(pl.String) == "")

    def f_ISNUMBER(self, args):
        return self.c(args[0]).cast(pl.Float64, strict=False).is_not_null()

    def f_ISTEXT(self, args):
        e = self.c(args[0])
        return e.is_not_null() & e.cast(pl.Float64, strict=False).is_null()

    def f_NA(self, args):
        return pl.lit(None)

    # ---- math
    def _one(self, args, fname):
        self._n(args, 1, 1, fname)
        return self.num(args[0])

    def f_ABS(self, a): return self._one(a, "ABS").abs()
    def f_SQRT(self, a): return self._one(a, "SQRT").sqrt()
    def f_EXP(self, a): return self._one(a, "EXP").exp()
    def f_LN(self, a): return self._one(a, "LN").log()
    def f_LOG10(self, a): return self._one(a, "LOG10").log10()
    def f_SIGN(self, a): return self._one(a, "SIGN").sign()
    def f_INT(self, a): return self._one(a, "INT").floor()
    def f_PI(self, a): return pl.lit(math.pi)

    def f_TRUNC(self, a):
        e = self._one(a, "TRUNC")
        return e.sign() * e.abs().floor()

    def f_LOG(self, args):
        self._n(args, 1, 2, "LOG")
        base = float(self._lit(args[1], "LOG")) if len(args) == 2 else 10.0
        return self.num(args[0]).log(base)

    def f_POWER(self, args):
        self._n(args, 2, 2, "POWER")
        return self.num(args[0]).pow(self.num(args[1]))

    def f_MOD(self, args):
        self._n(args, 2, 2, "MOD")
        return self.num(args[0]) % self.num(args[1])

    def f_ROUND(self, args):
        self._n(args, 1, 2, "ROUND")
        d = int(self._lit(args[1], "ROUND")) if len(args) == 2 else 0
        e = self.num(args[0]).cast(pl.Float64, strict=False)
        if d >= 0:
            return e.round(d)
        f = 10 ** (-d)
        return (e / f).round(0) * f

    def _round_dir(self, args, fname, up):
        self._n(args, 1, 2, fname)
        d = int(self._lit(args[1], fname)) if len(args) == 2 else 0
        e = self.num(args[0]).cast(pl.Float64, strict=False)
        f = 10.0 ** d
        mag = (e.abs() * f)
        mag = mag.ceil() if up else mag.floor()
        return e.sign() * mag / f

    def f_ROUNDUP(self, a): return self._round_dir(a, "ROUNDUP", True)
    def f_ROUNDDOWN(self, a): return self._round_dir(a, "ROUNDDOWN", False)

    def f_CEILING(self, args):
        self._n(args, 1, 2, "CEILING")
        sig = self.c(args[1]) if len(args) == 2 else pl.lit(1)
        return (self.c(args[0]) / sig).ceil() * sig

    def f_FLOOR(self, args):
        self._n(args, 1, 2, "FLOOR")
        sig = self.c(args[1]) if len(args) == 2 else pl.lit(1)
        return (self.c(args[0]) / sig).floor() * sig

    # ---- text
    def _s(self, node):
        return self.c(node).cast(pl.String)

    def f_LEN(self, a): self._n(a, 1, 1, "LEN"); return self._s(a[0]).fill_null("").str.len_chars()
    def f_UPPER(self, a): self._n(a, 1, 1, "UPPER"); return self._s(a[0]).str.to_uppercase()
    def f_LOWER(self, a): self._n(a, 1, 1, "LOWER"); return self._s(a[0]).str.to_lowercase()
    def f_PROPER(self, a): self._n(a, 1, 1, "PROPER"); return self._s(a[0]).str.to_titlecase()

    def f_TRIM(self, a):
        self._n(a, 1, 1, "TRIM")
        return self._s(a[0]).str.strip_chars().str.replace_all(r"\s+", " ")

    def f_LEFT(self, a):
        self._n(a, 1, 2, "LEFT")
        n = self.c(a[1]) if len(a) == 2 else pl.lit(1)
        return self._s(a[0]).str.head(n)

    def f_RIGHT(self, a):
        self._n(a, 1, 2, "RIGHT")
        n = self.c(a[1]) if len(a) == 2 else pl.lit(1)
        return self._s(a[0]).str.tail(n)

    def f_MID(self, a):
        self._n(a, 3, 3, "MID")
        return self._s(a[0]).str.slice(self.c(a[1]) - 1, self.c(a[2]))

    def f_CONCATENATE(self, a):
        return pl.concat_str([self.shown(x, self.c(x)) for x in self._split_block(a)])

    f_CONCAT = f_CONCATENATE

    def f_TEXTJOIN(self, a):
        if len(a) < 3:
            raise FormulaError("TEXTJOIN(delimiter, ignore_empty, text1, ...)")
        sep = self._lit(a[0], "TEXTJOIN", str)
        if any(x[0] == "sheet" for x in a[2:]):          # a whole column of another sheet -> one text
            keep = not (a[1][0] == "bool" and a[1][1] is False)
            items = []
            for x in a[2:]:
                ser = pl.select(self.c(x)).to_series() if x[0] == "sheet" else None
                if ser is None:
                    raise FormulaError("TEXTJOIN: mix of other-sheet columns and this sheet is not supported")
                items += [("" if v is None else (str(int(v)) if isinstance(v, float) and v == int(v) else str(v)))
                          for v in ser.to_list()]
            if keep:
                items = [i for i in items if i != ""]
            return pl.lit(sep.join(items))
        parts = [self.shown(x, self.c(x)) for x in self._split_block(a[2:])]
        if a[1][0] == "bool" and a[1][1] is False:
            return pl.concat_str(parts, separator=sep)
        return pl.concat_str([pl.when(p_ == "").then(None).otherwise(p_) for p_ in parts], separator=sep,
                             ignore_nulls=True)

    def f_SUBSTITUTE(self, a):
        self._n(a, 3, 3, "SUBSTITUTE")
        return self._s(a[0]).str.replace_all(self.c(a[1]).cast(pl.String), self.c(a[2]).cast(pl.String), literal=True)

    def f_FIND(self, a):
        self._n(a, 2, 2, "FIND")
        return self._s(a[1]).str.find(self.c(a[0]).cast(pl.String), literal=True) + 1

    def f_SEARCH(self, a):
        self._n(a, 2, 2, "SEARCH")
        return self._s(a[1]).str.to_lowercase().str.find(self.c(a[0]).cast(pl.String).str.to_lowercase(), literal=True) + 1

    def f_CONTAINS(self, a):
        self._n(a, 2, 2, "CONTAINS")
        return self._s(a[0]).str.to_lowercase().str.contains(self.c(a[1]).cast(pl.String).str.to_lowercase(), literal=True)

    def f_STARTSWITH(self, a):
        self._n(a, 2, 2, "STARTSWITH")
        return self._s(a[0]).str.starts_with(self.c(a[1]).cast(pl.String))

    def f_ENDSWITH(self, a):
        self._n(a, 2, 2, "ENDSWITH")
        return self._s(a[0]).str.ends_with(self.c(a[1]).cast(pl.String))

    def f_EXACT(self, a):
        self._n(a, 2, 2, "EXACT")
        return self._s(a[0]) == self._s(a[1])

    def f_VALUE(self, a):
        self._n(a, 1, 1, "VALUE")
        return self._s(a[0]).str.strip_chars().cast(pl.Float64, strict=False)

    def f_TEXT(self, a):
        """TEXT(value, format): Excel number and date formats ("0.00", "#,##0", "0%", "dd/mm/yyyy", "hh:mm AM/PM")."""
        self._n(a, 2, 2, "TEXT")
        import numfmt
        fmt = self._lit(a[1], "TEXT", str)
        dt = self.dtype_of(a[0])
        e = self.c(a[0])
        if dt is not None and _is_text(dt) and numfmt._is_date_fmt(numfmt._split_sections(fmt)[0]):
            e = self._as_date(a[0])

        def batch(ser):
            u = ser.unique()
            out = pl.Series([numfmt.format_value(v, fmt) for v in u.to_list()], dtype=pl.String)
            return ser.replace_strict(u, out, default=None, return_dtype=pl.String)
        return e.map_batches(batch, return_dtype=pl.String, is_elementwise=True)

    # ---- dates
    def _as_date(self, node):
        e = self.c(node)
        dt = self.dtype_of(node)
        if node[0] == "str" or (dt is not None and _is_text(dt)):
            s = e.cast(pl.String)
            return pl.coalesce([s.str.to_datetime(f, strict=False) for f in
                                ["%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"]]
                               + [s.str.to_date(f, strict=False).cast(pl.Datetime) for f in _DATE_FORMATS])
        return e

    def f_TODAY(self, a): return pl.lit(_dt.date.today())
    def f_NOW(self, a): return pl.lit(_dt.datetime.now())
    def f_YEAR(self, a): return self._as_date(a[0]).dt.year()
    def f_MONTH(self, a): return self._as_date(a[0]).dt.month()
    def f_DAY(self, a): return self._as_date(a[0]).dt.day()
    def f_HOUR(self, a): return self._as_date(a[0]).dt.hour()
    def f_MINUTE(self, a): return self._as_date(a[0]).dt.minute()
    def f_SECOND(self, a): return self._as_date(a[0]).dt.second()
    def f_QUARTER(self, a): return self._as_date(a[0]).dt.quarter()
    def f_WEEKNUM(self, a): return self._as_date(a[0]).dt.week()

    def f_WEEKDAY(self, a):  # Excel default: Sunday = 1
        return (self._as_date(a[0]).dt.weekday() % 7) + 1

    def f_DATE(self, a):
        self._n(a, 3, 3, "DATE")
        return pl.date(self.c(a[0]), self.c(a[1]), self.c(a[2]))

    def f_DATEVALUE(self, a):
        return self._as_date(a[0]).cast(pl.Date)

    def f_DAYS(self, a):
        self._n(a, 2, 2, "DAYS")
        return (self._as_date(a[0]).cast(pl.Datetime) - self._as_date(a[1]).cast(pl.Datetime)).dt.total_days()

    def f_DATEDIF(self, a):
        self._n(a, 3, 3, "DATEDIF")
        s, e = self._as_date(a[0]).cast(pl.Datetime), self._as_date(a[1]).cast(pl.Datetime)
        unit = self._lit(a[2], "DATEDIF", str).upper()
        months = (e.dt.year() - s.dt.year()) * 12 + (e.dt.month().cast(pl.Int32) - s.dt.month().cast(pl.Int32)) \
            - (e.dt.day() < s.dt.day()).cast(pl.Int32)
        if unit == "D":
            return (e - s).dt.total_days()
        if unit == "M":
            return months
        if unit == "Y":
            return months // 12
        raise FormulaError('DATEDIF unit must be "D", "M" or "Y"')

    def f_EDATE(self, a):
        self._n(a, 2, 2, "EDATE")
        m = int(self._lit(a[1], "EDATE"))
        return self._as_date(a[0]).dt.offset_by(f"{m}mo")

    def f_EOMONTH(self, a):
        self._n(a, 2, 2, "EOMONTH")
        m = int(self._lit(a[1], "EOMONTH"))
        return self._as_date(a[0]).dt.offset_by(f"{m}mo").dt.month_end()

    # ---- misc / lookup
    def f_ROW(self, a):
        return pl.col(self.rid).cast(pl.Int64) + 1

    def _other_sheet(self, node):
        """(frame, compiler) of the sheet a 'Sheet'!… reference points to."""
        cache = self.__dict__.setdefault("_sheet_cache", {})
        if node[1].lower() in cache:
            return cache[node[1].lower()]
        doc = SHEET_LOOKUP(node[1]) if SHEET_LOOKUP else None
        if doc is None:
            names = SHEET_NAMES() if SHEET_NAMES else []
            hint = (" Open sheets: " + ", ".join(f"'{n}'" for n in names[:12]) + ". Put names with spaces or "
                    "symbols in single quotes: 'My sheet'!A:A.") if names else ""
            raise FormulaError(f"There is no open sheet called '{node[1]}'.{hint}")
        from autofilter import _base_lazy, _collect
        frame = _LazySheet(doc, _base_lazy(doc), _collect)
        cache[node[1].lower()] = (frame, Compiler(doc.columns, doc.schema, self.rid))
        return cache[node[1].lower()]

    def _lookup(self, value_node, key_col, ret_col, default_node=None, frame=None):
        frame = frame if frame is not None else self.frame
        if frame is None:
            raise FormulaError("Lookup not available here")
        if frame is self.frame:
            self.deps.update({key_col, ret_col})
        import lookupindex

        def build():
            return frame.select(_lookup_key(pl.col(key_col)).alias("k"), pl.col(ret_col).alias("v")) \
                .drop_nulls("k").unique(subset="k", keep="first", maintain_order=True)
        key, objs = self._frame_index_key(frame, "map", key_col, ret_col)
        table = lookupindex.cached(key, objs, build)
        val = _lookup_key(self.c(value_node))
        if self.few_rows and table.height > 1000:
            # a few cells: binary search in the sorted index (no hash table of the whole column per evaluation)
            srt = lookupindex.cached(None if key is None else key + ("sorted",), objs, lambda: table.sort("k"))
            n = srt.height
            ks, vs = pl.lit(srt["k"]), pl.lit(srt["v"])
            pos = ks.search_sorted(val).cast(pl.Int64).clip(0, n - 1)
            found = val.is_not_null() & (ks.gather(pos) == val)
            res = pl.when(found).then(vs.gather(pos))
            if default_node is not None:
                res = pl.when(found).then(vs.gather(pos)).otherwise(self.c(default_node))
            return res
        res = val.replace_strict(table["k"], table["v"], default=None, return_dtype=table["v"].dtype)
        if default_node is not None:   # only for keys that are really missing, not for empty results
            res = pl.when(val.is_in(table["k"].implode())).then(res).otherwise(self.c(default_node))
        return res

    @staticmethod
    def _frame_index_key(frame, *what):
        """Lookup-index key for a table: another sheet, the large-file data, or this sheet's memory table."""
        import lookupindex
        if isinstance(frame, _LazySheet):
            return frame.index_key(*what)
        doc = getattr(frame, "doc", None)
        if doc is not None and getattr(frame, "base", None) is None:        # the large-file proxy of this sheet
            k = lookupindex.doc_key(doc)
            return ((k[0],) + what, k[1]) if k else (None, ())
        if isinstance(frame, pl.DataFrame):
            return ("df", id(frame), frame.height) + what, (frame,)
        return None, ()

    @staticmethod
    def _series_index(ser, what, build):
        """A lookup table built from a Series, kept while that same Series object is in use."""
        import lookupindex
        return lookupindex.cached(("ser", id(ser), ser.len()) + what, (ser,), build)

    # ===================================================================== lookups like Excel
    def _key_series(self, ser):
        """Series -> comparable keys: numbers/dates as floats, everything else as lower-case text."""
        if ser.dtype.is_numeric() or ser.dtype.is_temporal():
            return ser.to_physical().cast(pl.Float64), True
        return ser.cast(pl.String).str.strip_chars().str.to_lowercase(), False

    def _key_expr(self, e, numeric):
        if numeric:
            return e.to_physical().cast(pl.Float64) if False else e.cast(pl.Float64, strict=False)
        return e.cast(pl.String).str.strip_chars().str.to_lowercase()

    def _exact_pos(self, vnode, ser, last=False):
        tbl = self._series_index(ser, ("exact", last), lambda: pl.DataFrame({"k": ser}).select(
            _lookup_key(pl.col("k")).alias("k")).with_row_index("p").drop_nulls("k")
            .unique(subset="k", keep="last" if last else "first"))
        self.has_agg = True
        return _lookup_key(self.c(vnode)).replace_strict(tbl["k"], (tbl["p"] + 1).cast(pl.Int64), default=None,
                                                         return_dtype=pl.Int64)

    def _approx_pos(self, vnode, ser, larger=False):
        """Position of the largest value <= v (or the smallest >= v when larger), like Excel's approximate match."""
        keys, numeric = self._key_series(ser)
        df = self._series_index(ser, ("approx",), lambda: pl.DataFrame({"k": keys}).with_row_index("p")
                                .drop_nulls("k").unique(subset="k", keep="first", maintain_order=True)
                                .sort("k", maintain_order=True))
        n = df.height
        self.has_agg = True
        if n == 0:
            return pl.lit(None, dtype=pl.Int64)
        v = self._key_expr(self.c(vnode), numeric)
        ks, ps = pl.lit(df["k"]), pl.lit(df["p"].cast(pl.Int64))
        if larger:
            i = ks.search_sorted(v, side="left").cast(pl.Int64)
            return pl.when(v.is_not_null() & (i < n)).then(ps.gather(i.clip(0, n - 1)) + 1).otherwise(None)
        i = ks.search_sorted(v, side="right").cast(pl.Int64) - 1
        return pl.when(v.is_not_null() & (i >= 0)).then(ps.gather(i.clip(0, n - 1)) + 1).otherwise(None)

    def _xmatch_pos(self, vnode, ser, match_mode=0, search_mode=1):
        if match_mode == 0:
            return self._exact_pos(vnode, ser, last=search_mode == -1)
        if match_mode in (-1, 1):
            exact = self._exact_pos(vnode, ser, last=search_mode == -1)
            near = self._approx_pos(vnode, ser, larger=match_mode == 1)
            return pl.coalesce([exact, near])
        if match_mode == 2:                       # wildcards * ? ~
            return self._wild_pos(vnode, ser)
        raise FormulaError("match_mode must be 0, 1, -1 or 2")

    def _wild_pos(self, vnode, ser):
        import re as _re
        lst = ser.cast(pl.String).fill_null("").to_list()

        def rx(p):
            out, i = "", 0
            while i < len(p):
                ch = p[i]
                if ch == "~" and i + 1 < len(p):
                    out += _re.escape(p[i + 1]); i += 2; continue
                out += ".*" if ch == "*" else "." if ch == "?" else _re.escape(ch)
                i += 1
            return "(?is)^" + out + "$"
        key = self.c(vnode)
        if not self._has_row_ref(vnode):
            val = pl.select(key.cast(pl.String)).item()
            for i, s in enumerate(lst):
                if val is not None and _re.match(rx(str(val)), s):
                    return pl.lit(i + 1)
            return pl.lit(None, dtype=pl.Int64)
        raise FormulaError("Wildcard matching with a value from each row is not supported")

    def _num_arg(self, node, default):
        if node is None or node[0] == "missing":
            return default
        return int(self._lit(node, "function"))

    def f_MATCH(self, a):
        """MATCH(value, range, [0 exact | 1 largest <= value | -1 smallest >= value])."""
        self._n(a, 2, 3, "MATCH")
        t = self._num_arg(a[2] if len(a) > 2 else None, 1)
        ser = self._series_of(a[1], "MATCH")
        if t == 0:
            return self._exact_pos(a[0], ser)
        return self._approx_pos(a[0], ser, larger=t < 0)

    def f_XMATCH(self, a):
        """XMATCH(value, range, [match_mode], [search_mode])."""
        self._n(a, 2, 4, "XMATCH")
        mm = self._num_arg(a[2] if len(a) > 2 else None, 0)
        sm = self._num_arg(a[3] if len(a) > 3 else None, 1)
        return self._xmatch_pos(a[0], self._series_of(a[1], "XMATCH"), mm, sm)

    def f_LOOKUP(self, a):
        """LOOKUP(value, lookup_range, [result_range]): approximate match on sorted data."""
        self._n(a, 2, 3, "LOOKUP")
        ser = self._series_of(a[1], "LOOKUP")
        res = self._series_of(a[2] if len(a) > 2 else a[1], "LOOKUP")
        pos = self._approx_pos(a[0], ser)
        return pl.when(pos.is_not_null()).then(pl.lit(res).gather((pos - 1).fill_null(0))).otherwise(None)

    def f_XLOOKUP(self, a):
        """XLOOKUP(value, lookup, return, [if_not_found], [match_mode], [search_mode])."""
        self._n(a, 3, 6, "XLOOKUP")
        mm = self._num_arg(a[4] if len(a) > 4 else None, 0)
        sm = self._num_arg(a[5] if len(a) > 5 else None, 1)
        nf = a[3] if len(a) > 3 and a[3][0] != "missing" else None
        same_sheet_fast = mm == 0 and sm == 1 and (a[1][0] == "sheet") == (a[2][0] == "sheet")
        if same_sheet_fast and a[1][0] == "sheet" and a[1][1].lower() == a[2][1].lower() \
                and a[1][2][0] != "cell" and a[2][2][0] != "cell":
            frame, other = self._other_sheet(a[1])
            return self._lookup(a[0], other.resolve(a[1][2]), other.resolve(a[2][2]), nf, frame=frame)
        if same_sheet_fast and a[1][0] != "sheet" and self.frame is not None and a[1][0] in ("bracket", "name") \
                and a[2][0] in ("bracket", "name"):
            return self._lookup(a[0], self.resolve(a[1]), self.resolve(a[2]), nf)
        ser = self._series_of(a[1], "XLOOKUP")
        ret = self._series_of(a[2], "XLOOKUP")
        pos = self._xmatch_pos(a[0], ser, mm, sm)
        if ret.len() == 0:
            return pl.lit(None)
        hit = pl.lit(ret).gather((pos - 1).fill_null(0).clip(0, ret.len() - 1))
        miss = self.c(nf) if nf is not None else pl.lit(None)
        return pl.when(pos.is_not_null()).then(hit).otherwise(miss)

    def f_VLOOKUP(self, a):
        """VLOOKUP(value, table, col_index, [range_lookup]): exact with FALSE; approximate on sorted numbers otherwise."""
        self._n(a, 3, 4, "VLOOKUP")
        cols = self._col_nodes(a[1])
        idx = int(self._lit(a[2], "VLOOKUP"))
        if not 1 <= idx <= len(cols):
            raise FormulaError("VLOOKUP column index is outside the range")
        exact = len(a) > 3 and a[3][0] in ("bool", "num") and not a[3][1]
        key_ser = self._series_of(cols[0], "VLOOKUP")
        if not exact and (key_ser.dtype.is_numeric() or key_ser.dtype.is_temporal()):
            res = self._series_of(cols[idx - 1], "VLOOKUP")
            pos = self._approx_pos(a[0], key_ser)
            return pl.when(pos.is_not_null()).then(pl.lit(res).gather((pos - 1).fill_null(0))).otherwise(None)
        if cols[0][0] == "sheet" and cols[0][2][0] != "cell":
            frame, other = self._other_sheet(cols[0])
            return self._lookup(a[0], other.resolve(cols[0][2]), other.resolve(cols[idx - 1][2]), frame=frame)
        if cols[0][0] != "sheet":
            return self._lookup(a[0], self.resolve(cols[0]), self.resolve(cols[idx - 1]))
        raise FormulaError("VLOOKUP needs a range like A:D as 2nd argument")

    def f_HLOOKUP(self, a):
        """HLOOKUP(value, table, row_index, [range_lookup]): the table is read across (first row = keys)."""
        self._n(a, 3, 4, "HLOOKUP")
        grid = self._grid_of(a[1], "HLOOKUP")
        r = int(self._lit(a[2], "HLOOKUP"))
        if not grid or not 1 <= r <= len(grid[0]):
            raise FormulaError("HLOOKUP row index is outside the range")
        keys = pl.Series([col[0] for col in grid], strict=False)
        res = pl.Series([col[r - 1] for col in grid], strict=False)
        exact = len(a) > 3 and a[3][0] in ("bool", "num") and not a[3][1]
        pos = self._exact_pos(a[0], keys) if exact else self._approx_pos(a[0], keys)
        return pl.when(pos.is_not_null()).then(pl.lit(res).gather((pos - 1).fill_null(0))).otherwise(None)

    def _grid_of(self, node, fname):
        """A rectangular range as a list of columns (each a list of values), for small lookups."""
        cols = self._col_nodes(node)
        return [self._series_of(c, fname).to_list() for c in cols]

    def _col_nodes(self, node):
        """A (possibly multi-column) range -> one single-column node per column (other sheets included)."""
        if node[0] == "sheet":
            return [("sheet", node[1], x) for x in self._col_nodes(node[2])]
        if node[0] == "range" and node[1] != node[2]:
            i0, i1 = sorted((letters_to_index(node[1]), letters_to_index(node[2])))
            return [("range", col_letter(i), col_letter(i)) + tuple(node[3:]) for i in range(i0, i1 + 1)]
        return [node]

    def f_INDEX(self, a):
        """INDEX(range, row, [column]): the value at a position of a range (several columns allowed)."""
        self._n(a, 2, 3, "INDEX")
        cols = self._col_nodes(a[0])
        c = 1
        if len(a) == 3 and a[2][0] != "missing":
            c = int(self._lit(a[2], "INDEX"))
        if len(cols) == 1 and c == 0:
            c = 1
        if not 1 <= c <= len(cols):
            raise FormulaError("INDEX: the column number is outside the range")
        node = cols[c - 1]
        if a[1][0] == "num" and a[1][1] == 0:
            return self.c(node)                       # INDEX(range, 0, c): the whole column
        ser = self._series_of(node, "INDEX")
        self.has_agg = True
        if not self._has_row_ref(a[1]):
            k = pl.select(self.num(a[1])).item()
            k = None if k is None else int(k)
            return pl.lit(ser[k - 1] if k is not None and 1 <= k <= ser.len() else None, dtype=ser.dtype)
        idx = self.num(a[1]).cast(pl.Int64, strict=False) - 1
        ok = idx.is_not_null() & (idx >= 0) & (idx < ser.len())
        return pl.when(ok).then(pl.lit(ser).gather(pl.when(ok).then(idx).otherwise(0))).otherwise(None)

    def f_ROWS(self, a):
        self._n(a, 1, 1, "ROWS")
        n = a[0][2] if a[0][0] == "sheet" else a[0]
        if n[0] == "range" and n[3]:
            return pl.lit((n[4] or n[3]) - n[3] + 1 if n[4] else self._series_of(a[0], "ROWS").len() - n[3] + 1)
        if n[0] == "cell":
            return pl.lit(1)
        return pl.lit(self._series_of(self._col_nodes(a[0])[0], "ROWS").len())

    def f_COLUMNS(self, a):
        self._n(a, 1, 1, "COLUMNS")
        return pl.lit(len(self._col_nodes(a[0])))

    def f_COLUMN(self, a):
        if a and a[0][0] in ("cell", "range", "name"):
            n = a[0]
            return pl.lit(letters_to_index(n[1]) + 1)
        raise FormulaError("COLUMN(reference)")

    def f_SORTBY(self, a):
        """SORTBY(range, by_range, [order], …): the range ordered by another range."""
        if len(a) < 2:
            raise FormulaError("SORTBY(array, by_array, [sort_order], …)")
        arr = self._series_of(a[0], "SORTBY")
        by, desc = [], []
        i = 1
        while i < len(a):
            by.append(self._key_series(self._series_of(a[i], "SORTBY"))[0])
            order = a[i + 1] if i + 1 < len(a) else None
            desc.append(bool(order is not None and order[0] in ("num", "neg") and self._lit(order, "SORTBY") < 0))
            i += 2
        df = pl.DataFrame({f"b{j}": s for j, s in enumerate(by)}).with_columns(pl.Series("v", arr))
        out = df.sort([f"b{j}" for j in range(len(by))], descending=desc, maintain_order=True)["v"]
        return self._mark(pl.lit(out))

    def f_TAKE(self, a):
        """TAKE(range, rows): the first rows (or the last ones when negative)."""
        self._n(a, 2, 3, "TAKE")
        ser = self._series_of(self._col_nodes(a[0])[0], "TAKE")
        n = int(self._lit(a[1], "TAKE"))
        return self._mark(pl.lit(ser.head(n) if n >= 0 else ser.tail(-n)))

    def f_DROP(self, a):
        self._n(a, 2, 3, "DROP")
        ser = self._series_of(self._col_nodes(a[0])[0], "DROP")
        n = int(self._lit(a[1], "DROP"))
        return self._mark(pl.lit(ser.slice(n) if n >= 0 else ser.head(max(ser.len() + n, 0))))

    def f_TOCOL(self, a):
        self._n(a, 1, 3, "TOCOL")
        parts = [self._series_of(c, "TOCOL") for c in self._col_nodes(a[0])]
        return self._mark(pl.lit(pl.concat([p.cast(pl.String) if len({q.dtype for q in parts}) > 1 else p
                                            for p in parts])))

    # ===================================================================== errors and information
    def f_ISNA(self, a):
        self._n(a, 1, 1, "ISNA")
        return self.c(a[0]).is_null()

    def f_ISERROR(self, a):
        self._n(a, 1, 1, "ISERROR")
        e = self.c(a[0])
        return e.is_null() | e.cast(pl.Float64, strict=False).is_infinite().fill_null(False)

    def f_ISERR(self, a):
        self._n(a, 1, 1, "ISERR")
        return self.c(a[0]).cast(pl.Float64, strict=False).is_infinite().fill_null(False)

    def f_ISEVEN(self, a): return (self._one(a, "ISEVEN").floor() % 2) == 0
    def f_ISODD(self, a): return (self._one(a, "ISODD").floor() % 2) == 1

    def f_ISLOGICAL(self, a):
        self._n(a, 1, 1, "ISLOGICAL")
        dt = self.dtype_of(a[0])
        return pl.lit(dt == pl.Boolean) if dt is not None else self.c(a[0]).cast(pl.String).str.to_lowercase().is_in(["true", "false"])

    def f_ISNONTEXT(self, a): return ~self.f_ISTEXT(a)
    def f_N(self, a): return self.num(a[0]).fill_null(0)
    def f_T(self, a): return self._s(a[0]).fill_null("")
    def f_TRUE(self, a): return pl.lit(True)
    def f_FALSE(self, a): return pl.lit(False)

    # ===================================================================== math
    def f_SUMSQ(self, a):
        parts = [self.num(x, False).pow(2) for x in self._split_block(a)]
        self.has_agg = True
        return self._scalar(reduce(lambda x, y: x + y, [p.sum() for p in parts]))

    def f_MROUND(self, a):
        self._n(a, 2, 2, "MROUND")
        m = self.num(a[1])
        return (self.num(a[0]) / m).round(0) * m

    def f_EVEN(self, a):
        e = self._one(a, "EVEN")
        return e.sign() * (e.abs() / 2).ceil() * 2

    def f_ODD(self, a):
        e = self._one(a, "ODD")
        return pl.when(e < 0).then(-(((e.abs() - 1) / 2).ceil() * 2 + 1)).otherwise(((e - 1) / 2).ceil().clip(lower_bound=0) * 2 + 1)

    def f_FACT(self, a):
        return self._one(a, "FACT").map_elements(lambda v: float(math.factorial(int(v))) if v is not None and v >= 0 else None,
                                                  return_dtype=pl.Float64)

    def f_QUOTIENT(self, a):
        self._n(a, 2, 2, "QUOTIENT")
        q = self.num(a[0]) / self.num(a[1])
        return q.sign() * q.abs().floor()

    def f_GCD(self, a):
        parts = [self.num(x) for x in a]
        return reduce(lambda x, y: pl.struct([x, y]).map_elements(
            lambda s: float(math.gcd(int(s["a"] or 0), int(s["b"] or 0))), return_dtype=pl.Float64), parts) if False else \
            self._fold2(parts, lambda p, q: math.gcd(int(p), int(q)))

    def f_LCM(self, a):
        return self._fold2([self.num(x) for x in a], lambda p, q: abs(int(p) * int(q)) // math.gcd(int(p), int(q)) if p and q else 0)

    def _fold2(self, parts, fn):
        out = parts[0]
        for q in parts[1:]:
            out = pl.struct([out.alias("p"), q.alias("q")]).map_elements(
                lambda s, fn=fn: float(fn(s["p"], s["q"])) if s["p"] is not None and s["q"] is not None else None,
                return_dtype=pl.Float64)
        return out

    def f_SIN(self, a): return self._one(a, "SIN").sin()
    def f_COS(self, a): return self._one(a, "COS").cos()
    def f_TAN(self, a): return self._one(a, "TAN").tan()
    def f_ASIN(self, a): return self._one(a, "ASIN").arcsin()
    def f_ACOS(self, a): return self._one(a, "ACOS").arccos()
    def f_ATAN(self, a): return self._one(a, "ATAN").arctan()
    def f_SINH(self, a): return self._one(a, "SINH").sinh()
    def f_COSH(self, a): return self._one(a, "COSH").cosh()
    def f_TANH(self, a): return self._one(a, "TANH").tanh()
    def f_DEGREES(self, a): return self._one(a, "DEGREES") * (180.0 / math.pi)
    def f_RADIANS(self, a): return self._one(a, "RADIANS") * (math.pi / 180.0)

    def f_ATAN2(self, a):
        self._n(a, 2, 2, "ATAN2")
        return pl.struct([self.num(a[1]).alias("x"), self.num(a[0]).alias("y")]).map_batches(
            lambda s: pl.Series([math.atan2(r["y"], r["x"]) if r["x"] is not None and r["y"] is not None else None
                                 for r in s.to_list()], dtype=pl.Float64), return_dtype=pl.Float64)

    def f_RAND(self, a):
        return pl.int_range(pl.len()).map_batches(lambda s: pl.Series(__import__("numpy_free_random").rand(s.len())),
                                                  return_dtype=pl.Float64) if False else \
            pl.int_range(pl.len()).map_batches(lambda s: pl.Series([_random.random() for _ in range(s.len())]),
                                               return_dtype=pl.Float64)

    def f_RANDBETWEEN(self, a):
        self._n(a, 2, 2, "RANDBETWEEN")
        lo, hi = int(self._lit(a[0], "RANDBETWEEN")), int(self._lit(a[1], "RANDBETWEEN"))
        return pl.int_range(pl.len()).map_batches(lambda s: pl.Series([_random.randint(lo, hi) for _ in range(s.len())]),
                                                  return_dtype=pl.Int64)

    def f_CEILING_MATH(self, a): return self.f_CEILING(a[:2])
    def f_FLOOR_MATH(self, a): return self.f_FLOOR(a[:2])

    # ===================================================================== statistics
    def f_STDEV_P(self, a): return self._stat(a, "STDEV.P", lambda e: e.std(ddof=0))
    f_STDEVP = f_STDEV_P
    def f_VAR_P(self, a): return self._stat(a, "VAR.P", lambda e: e.var(ddof=0))
    f_VARP = f_VAR_P
    def f_STDEVA(self, a): return self._stat(a, "STDEVA", lambda e: e.std())
    def f_AVERAGEA(self, a): return self._stat(a, "AVERAGEA", lambda e: e.mean())
    def f_MAXA(self, a): return self._stat(a, "MAXA", lambda e: e.max())
    def f_MINA(self, a): return self._stat(a, "MINA", lambda e: e.min())
    def f_GEOMEAN(self, a): return self._stat(a, "GEOMEAN", lambda e: e.log().mean().exp())
    def f_HARMEAN(self, a): return self._stat(a, "HARMEAN", lambda e: pl.lit(1.0) / (pl.lit(1.0) / e).mean())
    def f_AVEDEV(self, a): return self._stat(a, "AVEDEV", lambda e: (e - e.mean()).abs().mean())
    def f_DEVSQ(self, a): return self._stat(a, "DEVSQ", lambda e: ((e - e.mean()) ** 2).sum())
    def f_MODE(self, a): return self._stat(a, "MODE", lambda e: e.mode().first())
    f_MODE_SNGL = f_MODE
    def f_PERCENTILE_INC(self, a): return self.f_PERCENTILE(a)
    def f_QUARTILE_INC(self, a): return self.f_QUARTILE(a)
    def f_PERCENTRANK(self, a): return self._percentrank(a)

    def _stat(self, a, fname, fn):
        if not a:
            raise FormulaError(f"{fname}() needs at least one argument")
        parts = [self.num(x, False) for x in self._split_block(a)]
        self.has_agg = True
        e = parts[0] if len(parts) == 1 else pl.concat_list(parts).explode()
        return self._scalar(fn(e.drop_nulls()))

    def _percentrank(self, a):
        self._n(a, 2, 3, "PERCENTRANK")
        ser = pl.select(self.num(a[0], False).drop_nulls().sort()).to_series()
        n = ser.len()
        v = self.num(a[1])
        self.has_agg = True
        lo = pl.lit(ser).search_sorted(v, side="left").cast(pl.Float64)
        return (lo / (n - 1)).round(3)

    def _pair(self, a, fname):
        self._n(a, 2, 2, fname)
        y = pl.select(self.num(a[0], False)).to_series().cast(pl.Float64)
        x = pl.select(self.num(a[1], False)).to_series().cast(pl.Float64)
        df = pl.DataFrame({"y": y, "x": x}).drop_nulls()
        return df["y"], df["x"]

    def f_CORREL(self, a):
        y, x = self._pair(a, "CORREL")
        self.has_agg = True
        return pl.lit(pl.DataFrame({"y": y, "x": x}).select(pl.corr("y", "x")).item())

    def f_SLOPE(self, a):
        y, x = self._pair(a, "SLOPE")
        self.has_agg = True
        return pl.lit(pl.DataFrame({"y": y, "x": x}).select(pl.cov("y", "x") / pl.col("x").var()).item())

    def f_INTERCEPT(self, a):
        y, x = self._pair(a, "INTERCEPT")
        self.has_agg = True
        b = pl.DataFrame({"y": y, "x": x}).select(pl.cov("y", "x") / pl.col("x").var()).item()
        return pl.lit(y.mean() - b * x.mean())

    def f_FORECAST(self, a):
        self._n(a, 3, 3, "FORECAST")
        y, x = self._pair(a[1:], "FORECAST")
        b = pl.DataFrame({"y": y, "x": x}).select(pl.cov("y", "x") / pl.col("x").var()).item()
        self.has_agg = True
        return (y.mean() - b * x.mean()) + b * self.num(a[0])

    f_FORECAST_LINEAR = f_FORECAST

    # ===================================================================== text
    def f_CHAR(self, a):
        return self._one(a, "CHAR").map_elements(lambda v: chr(int(v)) if v is not None and 1 <= v < 1114112 else None,
                                                 return_dtype=pl.String)

    f_UNICHAR = f_CHAR

    def f_CODE(self, a):
        self._n(a, 1, 1, "CODE")
        return self._s(a[0]).map_elements(lambda s: ord(s[0]) if s else None, return_dtype=pl.Int64)

    f_UNICODE = f_CODE

    def f_REPT(self, a):
        self._n(a, 2, 2, "REPT")
        t = self._s(a[0])
        n = self.num(a[1]).cast(pl.Int64, strict=False)
        return pl.struct([t.alias("t"), n.alias("n")]).map_elements(
            lambda s: s["t"] * s["n"] if s["t"] is not None and s["n"] is not None and s["n"] >= 0 else None,
            return_dtype=pl.String)

    def f_REPLACE(self, a):
        """REPLACE(text, start, count, new_text)."""
        self._n(a, 4, 4, "REPLACE")
        st = self.num(a[1]).cast(pl.Int64, strict=False)
        n = self.num(a[2]).cast(pl.Int64, strict=False)
        t = self._s(a[0])
        return pl.concat_str([t.str.head(st - 1), self._s(a[3]), t.str.slice(st - 1 + n)])

    def f_CLEAN(self, a):
        self._n(a, 1, 1, "CLEAN")
        return self._s(a[0]).str.replace_all(r"[\x00-\x1f]", "")

    def f_NUMBERVALUE(self, a):
        self._n(a, 1, 3, "NUMBERVALUE")
        dec = self._lit(a[1], "NUMBERVALUE", str) if len(a) > 1 and a[1][0] != "missing" else "."
        grp = self._lit(a[2], "NUMBERVALUE", str) if len(a) > 2 and a[2][0] != "missing" else ","
        return self._s(a[0]).str.replace_all(grp, "", literal=True).str.replace_all(dec, ".", literal=True) \
            .str.strip_chars().cast(pl.Float64, strict=False)

    def f_FIXED(self, a):
        self._n(a, 1, 3, "FIXED")
        d = int(self._lit(a[1], "FIXED")) if len(a) > 1 else 2
        nocomma = len(a) > 2 and a[2][0] == "bool" and a[2][1]
        fmt = ("{:." + str(max(d, 0)) + "f}") if nocomma else ("{:,." + str(max(d, 0)) + "f}")
        return self.num(a[0]).map_elements(lambda v: fmt.format(round(v, d)) if v is not None else None,
                                           return_dtype=pl.String)

    def f_DOLLAR(self, a):
        self._n(a, 1, 2, "DOLLAR")
        d = int(self._lit(a[1], "DOLLAR")) if len(a) > 1 else 2
        return self.num(a[0]).map_elements(
            lambda v: (("-" if v < 0 else "") + "$" + f"{abs(round(v, d)):,.{max(d, 0)}f}") if v is not None else None,
            return_dtype=pl.String)

    # ===================================================================== dates
    def f_TIME(self, a):
        self._n(a, 3, 3, "TIME")
        return (self.num(a[0]) * 3600 + self.num(a[1]) * 60 + self.num(a[2])) / 86400.0

    def f_ISOWEEKNUM(self, a):
        self._n(a, 1, 1, "ISOWEEKNUM")
        return self._as_date(a[0]).dt.week()

    def f_YEARFRAC(self, a):
        """YEARFRAC(start, end, [basis]): basis 0/4 = 30/360, 1/2/3 = actual days / 365.25|360|365."""
        self._n(a, 2, 3, "YEARFRAC")
        basis = int(self._lit(a[2], "YEARFRAC")) if len(a) > 2 else 0
        s, e = self._as_date(a[0]), self._as_date(a[1])
        days = (e - s).dt.total_days().abs().cast(pl.Float64)
        if basis in (1,):
            return days / 365.25
        if basis == 2:
            return days / 360.0
        if basis == 3:
            return days / 365.0
        d1, d2 = s.dt.day().clip(upper_bound=30), e.dt.day().clip(upper_bound=30)
        d360 = (e.dt.year() - s.dt.year()) * 360 + (e.dt.month() - s.dt.month()) * 30 + (d2 - d1)
        return d360.abs().cast(pl.Float64) / 360.0

    def f_WORKDAY(self, a):
        """WORKDAY(start, days): the date `days` working days (Mon-Fri) from start."""
        self._n(a, 2, 3, "WORKDAY")
        return pl.struct([self._as_date(a[0]).cast(pl.Date).alias("s"), self.num(a[1]).cast(pl.Int64, strict=False).alias("n")]) \
            .map_elements(lambda r: _workday(r["s"], r["n"]), return_dtype=pl.Date)

    def f_NETWORKDAYS(self, a):
        """NETWORKDAYS(start, end): working days (Mon-Fri) between two dates, both included."""
        self._n(a, 2, 3, "NETWORKDAYS")
        return pl.struct([self._as_date(a[0]).cast(pl.Date).alias("s"), self._as_date(a[1]).cast(pl.Date).alias("e")]) \
            .map_elements(lambda r: _networkdays(r["s"], r["e"]), return_dtype=pl.Int64)

    # ===================================================================== finance
    def f_PMT(self, a):
        """PMT(rate, nper, pv, [fv], [type])."""
        self._n(a, 3, 5, "PMT")
        r, n, pv = self.num(a[0]), self.num(a[1]), self.num(a[2])
        fv = self.num(a[3]) if len(a) > 3 and a[3][0] != "missing" else pl.lit(0.0)
        t = self.num(a[4]) if len(a) > 4 and a[4][0] != "missing" else pl.lit(0.0)
        f = (1 + r).pow(n)
        return pl.when(r == 0).then(-(pv + fv) / n).otherwise(-(r * (pv * f + fv)) / ((1 + r * t) * (f - 1)))

    def f_FV(self, a):
        """FV(rate, nper, pmt, [pv], [type])."""
        self._n(a, 3, 5, "FV")
        r, n, p = self.num(a[0]), self.num(a[1]), self.num(a[2])
        pv = self.num(a[3]) if len(a) > 3 and a[3][0] != "missing" else pl.lit(0.0)
        t = self.num(a[4]) if len(a) > 4 and a[4][0] != "missing" else pl.lit(0.0)
        f = (1 + r).pow(n)
        return pl.when(r == 0).then(-(pv + p * n)).otherwise(-(pv * f + p * (1 + r * t) * (f - 1) / r))

    def f_PV(self, a):
        """PV(rate, nper, pmt, [fv], [type])."""
        self._n(a, 3, 5, "PV")
        r, n, p = self.num(a[0]), self.num(a[1]), self.num(a[2])
        fv = self.num(a[3]) if len(a) > 3 and a[3][0] != "missing" else pl.lit(0.0)
        t = self.num(a[4]) if len(a) > 4 and a[4][0] != "missing" else pl.lit(0.0)
        f = (1 + r).pow(n)
        return pl.when(r == 0).then(-(fv + p * n)).otherwise(-(fv + p * (1 + r * t) * (f - 1) / r) / f)

    def f_NPER(self, a):
        """NPER(rate, pmt, pv, [fv], [type])."""
        self._n(a, 3, 5, "NPER")
        r, p, pv = self.num(a[0]), self.num(a[1]), self.num(a[2])
        fv = self.num(a[3]) if len(a) > 3 and a[3][0] != "missing" else pl.lit(0.0)
        t = self.num(a[4]) if len(a) > 4 and a[4][0] != "missing" else pl.lit(0.0)
        k = p * (1 + r * t)
        return pl.when(r == 0).then(-(pv + fv) / p).otherwise(((k - fv * r) / (k + pv * r)).log() / (1 + r).log())

    def f_NPV(self, a):
        """NPV(rate, value1, [value2], …): values may be a column."""
        if len(a) < 2:
            raise FormulaError("NPV(rate, value1, …)")
        rate = float(pl.select(self.num(a[0])).item())
        vals = []
        for x in a[1:]:
            vals += [v for v in pl.select(self.num(x, False)).to_series().to_list() if v is not None] \
                if x[0] in ("range", "sheet", "bracket", "name") else [pl.select(self.num(x)).item()]
        self.has_agg = True
        return pl.lit(sum(v / (1 + rate) ** (i + 1) for i, v in enumerate(vals)))

    def f_IRR(self, a):
        """IRR(values, [guess])."""
        self._n(a, 1, 2, "IRR")
        vals = [v for v in pl.select(self.num(a[0], False)).to_series().to_list() if v is not None]
        guess = float(self._lit(a[1], "IRR")) if len(a) > 1 else 0.1
        self.has_agg = True
        r = guess
        try:
            for _ in range(200):
                f = sum(v / (1 + r) ** i for i, v in enumerate(vals))
                d = sum(-i * v / (1 + r) ** (i + 1) for i, v in enumerate(vals))
                if d == 0:
                    return pl.lit(None, dtype=pl.Float64)
                nr = r - f / d
                if abs(nr - r) < 1e-12:
                    r = nr
                    break
                r = nr
            else:
                return pl.lit(None, dtype=pl.Float64)
        except (OverflowError, ZeroDivisionError):
            return pl.lit(None, dtype=pl.Float64)
        return pl.lit(r)



SPILL_FUNCS = ("UNIQUE", "SORT", "FILTER", "SEQUENCE", "SORTBY", "TAKE", "DROP", "TOCOL", "TRANSPOSE", "CHOOSECOLS",
               "CHOOSEROWS", "HSTACK", "VSTACK", "SPILLCOL")
GRID_ONLY = ("TRANSPOSE", "CHOOSECOLS", "CHOOSEROWS", "HSTACK", "VSTACK")
SHEET_NAMES = None       # set by the window: () -> list of open sheet names (for the error message)
SHEET_LOOKUP = None      # set by the window: sheet name -> open document (for 'Sheet'!A:A in lookups)
_SPILL_RE = re.compile(r"^\s*=?\s*[+]?\s*(UNIQUE|SORT|FILTER|SEQUENCE|SORTBY|TAKE|DROP|TOCOL|TRANSPOSE|CHOOSECOLS|"
                       r"CHOOSEROWS|HSTACK|VSTACK|SPILLCOL)\s*\(", re.I)
_PART_RE = re.compile(r"^\s*=\s*SPILLCOL\(\s*(\d+)\s*,(.*)\)\s*$", re.I | re.S)


def spill_part(text, k):
    """The formula Gigarow keeps in column k (2, 3 …) of a list that is several columns wide."""
    body = text.strip()
    body = body[1:] if body.startswith("=") else body
    return f"=SPILLCOL({k},{body})"


def spill_owner(text):
    """(k, formula) for a SPILLCOL part, else None."""
    m = _PART_RE.match(text or "") if isinstance(text, str) else None
    return (int(m.group(1)), "=" + m.group(2).strip()) if m else None


def shown_formula(text):
    """What the formula bar shows: the parts of a wide list show the formula that made the list."""
    o = spill_owner(text)
    return o[1] if o else text


def _is_2d(node):
    """True when a list formula can produce several columns (it is then computed as a table)."""
    if node[0] == "sheet":
        return _is_2d(node[2])
    if node[0] == "range":
        return node[1] != node[2]
    if node[0] != "func":
        return False
    name = _ALIASES.get(node[1], node[1])
    args = node[2]
    if name in GRID_ONLY or name == "SPILLCOL":
        return True
    if name == "SEQUENCE":
        return len(args) > 1 and args[1][0] == "num" and args[1][1] != 1
    if name in ("TAKE", "DROP") and len(args) > 2 and args[2][0] != "missing":
        return True
    if name in ("UNIQUE", "SORT", "FILTER", "SORTBY", "TAKE", "DROP") and args:
        return _is_2d(args[0])
    return False


def is_spill_formula(text) -> bool:
    """=UNIQUE(…), =SORT(…), =FILTER(…): the result is a list that fills the cells below (Excel 'spill')."""
    return isinstance(text, str) and bool(_SPILL_RE.match(text))


def compile_formula_ex(text, columns, schema, rid_col, cell_lookup=None, frame=None, scalar_eval=None,
                       anchor_row=None, few_rows=False):
    """Return (polars expression, compiler) - compiler.deps / compiler.has_agg describe the formula."""
    t = (text or "").strip()
    if t.startswith("="):
        t = t[1:]
    if not t:
        raise FormulaError("Empty formula")
    tree = _Parser(tokenize(t)).parse()
    comp = Compiler(columns, schema, rid_col, cell_lookup, frame, scalar_eval, anchor_row)
    comp.few_rows = few_rows
    comp.array_out = tree[0] == "func" and _ALIASES.get(tree[1], tree[1]) in SPILL_FUNCS
    comp.width = 1
    if comp.array_out and _is_2d(tree):
        part, inner = 1, tree
        if _ALIASES.get(tree[1], tree[1]) == "SPILLCOL":
            comp._n(tree[2], 2, 2, "SPILLCOL")
            part, inner = int(comp._lit(tree[2][0], "SPILLCOL")), tree[2][1]
        g = comp._grid(inner)
        if g.width > Compiler.MAX_SPILL_COLS:
            raise FormulaError(f"The list is {g.width:,} columns wide – the limit is {Compiler.MAX_SPILL_COLS:,}.")
        comp.width = g.width
        expr = pl.lit(g.to_series(part - 1) if 1 <= part <= g.width else pl.Series([], dtype=pl.String))
    else:
        expr = comp.c(tree)
    comp.raw_list = expr if comp.array_out else None      # the list before it is padded to the table height
    if comp.array_out:
        expr = comp.spill(expr)
    return expr, comp


def compile_formula(text, columns, schema, rid_col, cell_lookup=None, frame=None, anchor_row=None):
    """Return (polars expression, set of referenced columns)."""
    expr, comp = compile_formula_ex(text, columns, schema, rid_col, cell_lookup, frame, anchor_row=anchor_row)
    return expr, comp.deps


FUNCTION_HELP = """\
FORMULA REFERENCE

References
  [Column Name]  Price   C   A:A   A2:A100   C15 (one cell)   ; or , between arguments

Operators
  + - * / ^   &(join text)   = <> < > <= >=

Aggregates  (one column → a single value repeated on every row)
  SUM AVERAGE MIN MAX COUNT COUNTA COUNTBLANK MEDIAN STDEV VAR PRODUCT SUMPRODUCT
  With several arguments they work across the row:  SUM([Q1],[Q2],[Q3])
Conditional
  COUNTIF(range, ">10")  SUMIF(range, "Madrid", sum_range)  AVERAGEIF
  COUNTIFS SUMIFS AVERAGEIFS MAXIFS MINIFS   (criteria like ">=5", "<>x", "ab*", ">="&[Date])
  Other sheets work in all of them:  =SUMIFS(Sales![Amount], Sales![Product], [Product])
  MATCH INDEX LARGE SMALL PERCENTILE QUARTILE SUBTOTAL RANK TEXTJOIN
Logic
  IF IFS AND OR NOT XOR IFERROR IFNA ISBLANK ISNUMBER ISTEXT NA
Math
  ABS SQRT EXP LN LOG LOG10 POWER MOD INT TRUNC ROUND ROUNDUP ROUNDDOWN CEILING FLOOR SIGN PI
Text
  LEN UPPER LOWER PROPER TRIM LEFT RIGHT MID CONCAT CONCATENATE TEXTJOIN SUBSTITUTE
  FIND SEARCH CONTAINS STARTSWITH ENDSWITH EXACT VALUE TEXT(x,"0.00" | "dd/mm/yyyy")
Dates
  TODAY NOW DATE YEAR MONTH DAY HOUR MINUTE SECOND WEEKDAY WEEKNUM QUARTER
  DATEVALUE DAYS DATEDIF(start,end,"D"|"M"|"Y") EDATE EOMONTH
Lookup
  XLOOKUP(value, [KeyCol], [ResultCol], if_not_found)   VLOOKUP(value, A:D, 3)
  Other open sheets:  XLOOKUP([SKU], Prices![SKU], Prices![Price])   VLOOKUP([SKU], 'Price list'!A:C, 3)
  XLOOKUP / XMATCH / MATCH support match modes (exact, next smaller, next larger); LOOKUP, HLOOKUP, INDEX(range, row, col)
  Every function accepts other sheets:  =SUM(Sales!C:C)  =Sales!B2  =UNIQUE(Sales!A:A)  =SORT(Sales![City])  =INDEX(Sales!A1:C9, 2, 3)
  Lists (spill):  UNIQUE SORT SORTBY FILTER SEQUENCE TAKE DROP TOCOL TRANSPOSE CHOOSECOLS CHOOSEROWS HSTACK VSTACK
                  – several columns too, e.g. UNIQUE(A:B); text compares without regard to case like Excel
  Keys match like Excel: capitals, spaces at the ends and 1 / 1.0 make no difference.
  ROW()   CHOOSE   SWITCH   RANK([Sales], [Sales])   SEQUENCE(10)   TEXTBEFORE([Email], "@")   TEXTAFTER
Lists that fill the cells below (dynamic arrays)
  UNIQUE(A:A)   SORT(A2:A100, 1, -1)   FILTER(A2:A100, B2:B100>50)   SORT(UNIQUE([City]))
  COUNTA(UNIQUE([City]))  = number of different values

Examples
  =[Price]*[Qty]
  =IF([Sales]>1000, "Big", "Small")
  =[Sales]/SUM([Sales])
  =ROUND(AVERAGE([Price]), 2)
  =LEFT([Postcode], 2) & "-" & UPPER([City])
  =COUNTIF([Country], "Spain")
  =DATEDIF([Start], TODAY(), "Y")
"""
