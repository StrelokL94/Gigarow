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
                    args.append(self.comparison())
                    while self.is_op(","):
                        self.take()
                        args.append(self.comparison())
                self.expect(")")
                return ("func", v.upper(), args)
            if v.upper() in ("TRUE", "VERDADERO"):
                return ("bool", True)
            if v.upper() in ("FALSE", "FALSO"):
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
# Spanish Excel names -> English
_ALIASES = {
    "SUMA": "SUM", "PROMEDIO": "AVERAGE", "CONTAR": "COUNT", "CONTARA": "COUNTA", "SI": "IF",
    "Y": "AND", "O": "OR", "NO": "NOT", "REDONDEAR": "ROUND", "CONTAR.SI": "COUNTIF",
    "SUMAR.SI": "SUMIF", "PROMEDIO.SI": "AVERAGEIF", "CONTAR.SI.CONJUNTO": "COUNTIFS",
    "SUMAR.SI.CONJUNTO": "SUMIFS", "BUSCARV": "VLOOKUP", "BUSCARX": "XLOOKUP", "SI.ERROR": "IFERROR",
    "CONCATENAR": "CONCATENATE", "IZQUIERDA": "LEFT", "DERECHA": "RIGHT", "EXTRAE": "MID",
    "LARGO": "LEN", "MAYUSC": "UPPER", "MINUSC": "LOWER", "ESPACIOS": "TRIM", "HOY": "TODAY",
    "AHORA": "NOW", "AÑO": "YEAR", "MES": "MONTH", "DIA": "DAY", "DÍA": "DAY", "ABS": "ABS",
    "RAIZ": "SQRT", "POTENCIA": "POWER", "RESIDUO": "MOD", "ENTERO": "INT", "MEDIANA": "MEDIAN",
    "SUSTITUIR": "SUBSTITUTE", "ESBLANCO": "ISBLANK", "ESNUMERO": "ISNUMBER", "VALOR": "VALUE",
    "TEXTO": "TEXT", "FECHA": "DATE", "FILA": "ROW", "HALLAR": "SEARCH", "ENCONTRAR": "FIND",
    "UNICOS": "UNIQUE", "ÚNICOS": "UNIQUE", "ORDENAR": "SORT", "FILTRAR": "FILTER", "SECUENCIA": "SEQUENCE",
    "TEXTOANTES": "TEXTBEFORE", "TEXTODESPUES": "TEXTAFTER", "TEXTODESPUÉS": "TEXTAFTER", "CAMBIAR": "SWITCH",
    "ELEGIR": "CHOOSE", "INDICE": "INDEX", "COINCIDIR": "MATCH", "K.ESIMO.MAYOR": "LARGE",
    "K.ESIMO.MENOR": "SMALL", "PERCENTIL": "PERCENTILE", "CUARTIL": "QUARTILE", "SUBTOTALES": "SUBTOTAL",
    "JERARQUIA": "RANK", "JERARQUIA.EQV": "RANK", "RANK.EQ": "RANK",
}

_TEXT_FUNCS = {"CONCAT", "CONCATENATE", "TEXTJOIN", "UPPER", "LOWER", "PROPER", "TRIM", "LEFT", "RIGHT", "MID",
               "SUBSTITUTE", "TEXT", "TEXTBEFORE", "TEXTAFTER", "REPLACE", "REPT", "CLEAN"}

_DATE_FORMATS = ["%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y", "%m/%d/%Y"]


def _lookup_key(e):
    """Lookup keys compare like Excel: case-insensitive, ignoring spaces at the ends, and 1 equals 1.0."""
    return (e.cast(pl.String).str.strip_chars().str.replace(r"^(-?\d+)\.0+$", "${1}").str.to_lowercase())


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

    _REF = ("cell", "bracket", "name", "range")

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

    def _bin(self, op, a, b):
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
            if a[0] == "range" and a[1] != a[2]:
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
        return pl.when(idx >= 0).then(arr.implode().list.get(idx, null_on_oob=True))

    def _mark(self, arr, top=None):
        self.has_agg = True
        return arr

    def f_UNIQUE(self, a):
        """UNIQUE(range): the distinct values, in the order they first appear (blanks left out)."""
        self._n(a, 1, 3, "UNIQUE")
        return self._mark(self._array(a[0]).drop_nulls().unique(maintain_order=True))

    def f_SORT(self, a):
        """SORT(range, [sort_index], [order]): order 1 = ascending (default), -1 = descending."""
        self._n(a, 1, 4, "SORT")
        desc = False
        if len(a) >= 3:
            desc = float(self._lit(a[2], "SORT")) < 0
        return self._mark(self._array(a[0]).drop_nulls().sort(descending=desc))

    def f_FILTER(self, a):
        """FILTER(range, condition, [if_empty]): the values of range where condition is TRUE."""
        self._n(a, 2, 3, "FILTER")
        cond = self._array(a[1])
        return self._mark(self._array(a[0]).filter(cond.fill_null(False)))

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
            return pl.select(self.c(node)).to_series()
        if self.colish(node):
            col = self.resolve(node)
            if self.frame is None:
                raise FormulaError(f"{fname}() is not available here")
            self.deps.add(col)
            fr = self.frame.collect() if isinstance(self.frame, pl.LazyFrame) else self.frame
            ser = fr.get_column(col)
            if node[0] == "range" and node[3]:
                ser = ser.slice(node[3] - 1, (node[4] - node[3] + 1) if node[4] else None)
            return ser
        raise FormulaError(f"{fname}() needs a column like [Name] or A:A")

    def f_MATCH(self, a):
        """MATCH(value, column, 0): the position (1 = first row) of the value in the column; exact match."""
        self._n(a, 2, 3, "MATCH")
        if len(a) == 3 and self._lit(a[2], "MATCH") != 0:
            raise FormulaError("MATCH: only exact matches are supported (use 0 as third argument)")
        ser = self._series_of(a[1], "MATCH")
        tbl = pl.DataFrame({"k": ser}).select(_lookup_key(pl.col("k")).alias("k")) \
            .with_row_index("p").drop_nulls("k").unique(subset="k", keep="first")
        self.has_agg = True
        return _lookup_key(self.c(a[0])).replace_strict(tbl["k"], (tbl["p"] + 1).cast(pl.Int64), default=None,
                                                        return_dtype=pl.Int64)

    def f_INDEX(self, a):
        """INDEX(column, row): the value at that position of the column (works with MATCH)."""
        self._n(a, 2, 3, "INDEX")
        if len(a) == 3 and not (a[2][0] == "num" and a[2][1] in (0, 1)):
            raise FormulaError("INDEX(column, row): only one column at a time")
        ser = self._series_of(a[0], "INDEX")
        self.has_agg = True
        if not self._has_row_ref(a[1]):                      # one fixed position -> one value for every row
            k = pl.select(self.num(a[1])).item()
            k = None if k is None else int(k)
            return pl.lit(ser[k - 1] if k is not None and 1 <= k <= ser.len() else None)
        idx = self.num(a[1]).cast(pl.Int64, strict=False) - 1
        ok = idx.is_not_null() & (idx >= 0) & (idx < ser.len())
        self.has_agg = True
        return pl.when(ok).then(pl.lit(ser).gather(pl.when(ok).then(idx).otherwise(0))).otherwise(None)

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
        self._n(a, 1, 2, "TEXT")
        e = self.c(a[0])
        if len(a) == 2:
            fmt = self._lit(a[1], "TEXT", str)
            if re.search(r"[yd]", fmt, re.I):
                f = fmt
                for x, y in (("yyyy", "%Y"), ("yy", "%y"), ("dd", "%d"), ("hh", "%H"), ("ss", "%S"), ("mm", "%m")):
                    f = re.sub(x, y, f, flags=re.I)
                return self._as_date(a[0]).dt.strftime(f)
            m = re.fullmatch(r"0(?:[.,](0+))?", fmt)
            if m:
                return e.cast(pl.Float64).round(len(m.group(1) or "")).cast(pl.String)
        return e.cast(pl.String)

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
        frame = _collect(doc, _base_lazy(doc))
        cache[node[1].lower()] = (frame, Compiler(doc.columns, doc.schema, self.rid))
        return cache[node[1].lower()]

    def _lookup(self, value_node, key_col, ret_col, default_node=None, frame=None):
        frame = frame if frame is not None else self.frame
        if frame is None:
            raise FormulaError("Lookup not available here")
        if frame is self.frame:
            self.deps.update({key_col, ret_col})
        table = frame.select(_lookup_key(pl.col(key_col)).alias("k"), pl.col(ret_col).alias("v")) \
            .drop_nulls("k").unique(subset="k", keep="first", maintain_order=True)
        val = _lookup_key(self.c(value_node))
        res = val.replace_strict(table["k"], table["v"], default=None, return_dtype=table["v"].dtype)
        if default_node is not None:   # only for keys that are really missing, not for empty results
            res = pl.when(val.is_in(table["k"].implode())).then(res).otherwise(self.c(default_node))
        return res

    def f_XLOOKUP(self, a):
        self._n(a, 3, 6, "XLOOKUP")
        if len(a) >= 5 and not (a[4][0] == "num" and a[4][1] == 0):
            raise FormulaError("XLOOKUP: only exact matches are supported (match_mode 0)")
        a = a[:4]
        if a[1][0] == "sheet" or a[2][0] == "sheet":
            if a[1][0] != "sheet" or a[2][0] != "sheet" or a[1][1].lower() != a[2][1].lower():
                raise FormulaError("XLOOKUP: the lookup and result columns must be on the same sheet")
            frame, other = self._other_sheet(a[1])
            return self._lookup(a[0], other.resolve(a[1][2]), other.resolve(a[2][2]), a[3] if len(a) == 4 else None,
                                frame=frame)
        return self._lookup(a[0], self.resolve(a[1]), self.resolve(a[2]), a[3] if len(a) == 4 else None)

    def f_VLOOKUP(self, a):
        self._n(a, 3, 4, "VLOOKUP")
        rng, frame, cols = a[1], None, self.columns
        if rng[0] == "sheet":
            frame, other = self._other_sheet(rng)
            rng, cols = rng[2], other.columns
        if rng[0] != "range":
            raise FormulaError("VLOOKUP needs a range like A:D as 2nd argument")
        first = letters_to_index(rng[1])
        idx = int(self._lit(a[2], "VLOOKUP"))
        if first + idx - 1 >= len(cols):
            raise FormulaError("VLOOKUP column index is outside the range")
        return self._lookup(a[0], cols[first], cols[first + idx - 1], frame=frame)


SPILL_FUNCS = ("UNIQUE", "SORT", "FILTER", "SEQUENCE")
SHEET_NAMES = None       # set by the window: () -> list of open sheet names (for the error message)
SHEET_LOOKUP = None      # set by the window: sheet name -> open document (for 'Sheet'!A:A in lookups)
_SPILL_RE = re.compile(r"^\s*=?\s*[+]?\s*(UNIQUE|SORT|FILTER|SEQUENCE|UNICOS|ÚNICOS|ORDENAR|FILTRAR|SECUENCIA)\s*\(", re.I)


def is_spill_formula(text) -> bool:
    """=UNIQUE(…), =SORT(…), =FILTER(…): the result is a list that fills the cells below (Excel 'spill')."""
    return isinstance(text, str) and bool(_SPILL_RE.match(text))


def compile_formula_ex(text, columns, schema, rid_col, cell_lookup=None, frame=None, scalar_eval=None,
                       anchor_row=None):
    """Return (polars expression, compiler) - compiler.deps / compiler.has_agg describe the formula."""
    t = (text or "").strip()
    if t.startswith("="):
        t = t[1:]
    if not t:
        raise FormulaError("Empty formula")
    tree = _Parser(tokenize(t)).parse()
    comp = Compiler(columns, schema, rid_col, cell_lookup, frame, scalar_eval, anchor_row)
    comp.array_out = tree[0] == "func" and _ALIASES.get(tree[1], tree[1]) in SPILL_FUNCS
    expr = comp.c(tree)
    if comp.array_out:
        expr = comp.spill(expr)
    return expr, comp


def compile_formula(text, columns, schema, rid_col, cell_lookup=None, frame=None, anchor_row=None):
    """Return (polars expression, set of referenced columns)."""
    expr, comp = compile_formula_ex(text, columns, schema, rid_col, cell_lookup, frame, anchor_row=anchor_row)
    return expr, comp.deps


FUNCTION_HELP = """\
FORMULA REFERENCE  (also accepts Spanish names: SUMA, SI, BUSCARV, CONTAR.SI ...)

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
