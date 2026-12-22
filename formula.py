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
import decimal
import math
import os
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


# "1,234" on its own: 1.234 where the comma is the decimal sign, 1234 where it is the point. Gigarow.py sets this from
# the computer's number format or the setting. (1,5 is 1.5 everywhere, and the point is always a decimal sign.)
DECIMAL_COMMA = os.environ.get("GIGAROW_DECIMAL", ",") != "."
THOUSANDS = re.compile(r"^[-+]?[1-9]\d{0,2}(,\d{3})+(\.\d*)?$")


def dot_decimal(e, comma=None):
    """Text with commas -> text Polars can read as a number."""
    dec = e.str.replace(",", ".", literal=True)
    if DECIMAL_COMMA if comma is None else comma:
        return dec
    return pl.when(e.str.contains(THOUSANDS.pattern)).then(e.str.replace_all(",", "", literal=True)).otherwise(dec)


def to_float(text) -> float:
    """One typed number (a criterion, a limit): 1500  12.5  12,5  1,234 (see DECIMAL_COMMA). ValueError if it is none."""
    t = str(text).strip()
    if THOUSANDS.match(t) and ("." in t or t.count(",") > 1 or not DECIMAL_COMMA):
        t = t.replace(",", "")
    elif re.match(r"^[-+]?\d{1,3}(\.\d{3})+,\d*$", t):                       # 1.234,56
        t = t.replace(".", "")
    return float(t.replace(",", "."))


def text_to_number(e, comma=None):
    """Text read as a number, the way people write them: 1234.5  1,5  1.234,56  1,234.56  12%  5,50 €  (bad -> null).
    One separator is a decimal point/comma; with both, the last one is the decimal; repeated ones are thousands.
    comma: whether 1,234 is 1.234 (None: see DECIMAL_COMMA)."""
    s = e.cast(pl.String).str.strip_chars().str.replace_all(r"[\s\u00a0€$£]", "") \
        .str.replace(r"^\(([\d.,]+%?)\)$", "-${1}")                 # (1,234.50) in accounts
    pct = s.str.ends_with("%")
    s = s.str.strip_chars_end("%")
    nd = s.str.count_matches(".", literal=True)
    nc = s.str.count_matches(",", literal=True)
    rev = s.str.reverse()
    last_dot, last_com = rev.str.find(".", literal=True), rev.str.find(",", literal=True)
    one_comma = (nd == 0) & (nc == 1)
    if not (DECIMAL_COMMA if comma is None else comma):
        one_comma = one_comma & ~s.str.contains(THOUSANDS.pattern)
    comma_dec = (nc > 0) & (one_comma | ((nd > 0) & (last_com < last_dot)))
    cleaned = (pl.when(comma_dec).then(s.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True))
               .when((nd > 1) & (nc == 0)).then(s.str.replace_all(".", "", literal=True))
               .otherwise(s.str.replace_all(",", "", literal=True)))
    val = cleaned.cast(pl.Float64, strict=False)
    # signs that repeat separate groups of three digits; 1.5.2, 192.168.1.10 and 1,2,3 are no numbers
    groups = (nd + nc <= 1) | s.str.contains(r"^[-+]?\d+(,\d{2,3})*,\d{3}(\.\d*)?$") | \
        s.str.contains(r"^[-+]?\d+(\.\d{3})+(,\d*)?$")
    return pl.when(groups).then(pl.when(pct).then(val / 100).otherwise(val))


# 01/02/2024 is 1 February or 2 January: the other values of the column tell (13/02/2024). When they do not, it is read
# as on this computer (or as the setting says). Gigarow.py sets this too.
DAY_FIRST = os.environ.get("GIGAROW_DATES", "dmy") != "mdy"
_MONTHS = ("january enero janvier januar gennaio janeiro januari jänner", "february febrero février fevrier februar febbraio "
           "fevereiro februari", "march marzo mars märz maerz mrz março marco maart", "april abril avril aprile",
           "may mayo mai maggio maio mei", "june junio juin juni giugno junho", "july julio juillet juli luglio julho",
           "august agosto août aout augustus", "september septiembre setiembre septembre settembre setembro",
           "october octubre octobre oktober ottobre outubro", "november noviembre novembre novembro",
           "december diciembre décembre decembre dezember dicembre dezembro")
_MONTH_NAMES = {}                          # also shortened: jan, sept … (not "jui", which is June or July)
for _i, _names in enumerate(_MONTHS, 1):
    for _k in {w[:n] for w in _names.split() for n in range(3, len(w) + 1)}:
        _MONTH_NAMES[_k] = None if _k in _MONTH_NAMES else _i
_WHEN = (r"(?i)^(?:(?P<y1>\d{4})[-/.](?P<m1>\d{1,2})[-/.](?P<d1>\d{1,2})"
         r"|(?P<a>\d{1,2})[-/.](?P<b>\d{1,2})[-/.](?P<y2>\d{4}|\d{2})"
         r"|(?P<d3>\d{1,2})(?:st|nd|rd|th|\.)?[-/ ]?(?:de )?(?P<n3>[a-zà-ÿ]{3,12})\.?[-/, ]+(?:de )?(?P<y3>\d{4}|\d{2})"
         r"|(?P<n4>[a-zà-ÿ]{3,12})\.? (?P<d4>\d{1,2})(?:st|nd|rd|th)?,? (?P<y4>\d{4})"
         r"|(?P<c>(?:19|20)\d{6}))"
         r"(?:[T ,]+(?P<h>\d{1,2}):(?P<mi>\d{2})(?::(?P<s>\d{2})(?:[.,](?P<f>\d{1,9}))?)?\s*(?:(?P<p>[ap])\.?m\.?)?"
         r"\s*(?:Z|[+-]\d{2}:?\d{2})?)?$")


def month_first(e):
    """Whether the dates of a text column are written like 01/31/2024 (looks at all of the rows)."""
    g = e.cast(pl.String).str.strip_chars().str.extract_groups(r"^(\d{1,2})[-/.](\d{1,2})[-/.]\d{2}(?:\d{2})?(?:\D|$)")
    a, b = ((g.struct.field(k).cast(pl.Int32, strict=False) > 12).any() for k in "12")
    return pl.when(b & ~a).then(True).when(a & ~b).then(False).otherwise(not DAY_FIRST)


def text_to_datetime(e, us=None):
    """Dates the way people write them, with or without a time: 2024-01-31  31/01/2024  31.1.24  01/31/2024 3:04 PM
    5-Jan-24  Jan 5, 2024  20240131  (anything else -> empty). Two digits are 2000-2029 or 1930-1999, like Excel.
    us: month before day (None: see DAY_FIRST); a value that only fits the other way is read the other way."""
    g = e.cast(pl.String).str.strip_chars().str.extract_groups(_WHEN)
    us = pl.lit(not DAY_FIRST) if us is None else us if isinstance(us, pl.Expr) else pl.lit(bool(us))

    def t(k):
        return g.struct.field(k)

    def n(k):
        return t(k).cast(pl.Int64, strict=False)
    year = pl.coalesce(t("y1"), t("y2"), t("y3"), t("y4"), t("c").str.slice(0, 4))
    y = year.cast(pl.Int64, strict=False)
    y = pl.when(year.str.len_bytes() == 2).then(y + pl.when(y < 30).then(2000).otherwise(1900)).otherwise(y)
    named = pl.coalesce(t("n3"), t("n4")).str.to_lowercase() \
        .replace_strict(_MONTH_NAMES, default=None, return_dtype=pl.Int64)
    a, b = n("a"), n("b")
    flip = (us & ~((a > 12) & (b <= 12))) | (~us & (b > 12) & (a <= 12))
    m = pl.coalesce(n("m1"), pl.when(flip).then(a).otherwise(b), named, t("c").str.slice(4, 2).cast(pl.Int64, strict=False))
    d = pl.coalesce(n("d1"), pl.when(flip).then(b).otherwise(a), n("d3"), n("d4"),
                    t("c").str.slice(6, 2).cast(pl.Int64, strict=False))
    day = pl.concat_str([y.cast(pl.String), m.cast(pl.String), d.cast(pl.String)], separator="-") \
        .str.to_date("%Y-%m-%d", strict=False)
    h, pm = n("h"), t("p").str.to_lowercase()
    h = pl.when(pm == "p").then(h % 12 + 12).when(pm == "a").then(h % 12).otherwise(h)
    mi, s = n("mi"), n("s").fill_null(0)
    micro = t("f").str.slice(0, 6).str.pad_end(6, "0").cast(pl.Int64, strict=False).fill_null(0)
    clock = pl.when(h.is_null()).then(0).when((h < 24) & (mi < 60) & (s < 60)) \
        .then(((h * 60 + mi) * 60 + s) * 1_000_000 + micro)
    return day.cast(pl.Datetime("us")) + clock.cast(pl.Duration("us"))


def number_to_datetime(e):
    """Numbers as dates: Excel's day numbers (45322), 20240131, seconds or milliseconds since 1970 (anything else -> empty)."""
    x = e.cast(pl.Float64, strict=False)
    x = pl.when(x.is_finite()).then(x)

    def unix(ms):
        return ms.round(0).cast(pl.Int64, strict=False).cast(pl.Datetime("ms")).cast(pl.Datetime("us"))
    return pl.when(x.is_between(1, 2958466, closed="left")).then(unix((x - 25569) * 86_400_000)) \
        .when(x.is_between(19000101, 21001231)).then(x.cast(pl.Int64, strict=False).cast(pl.String)
                                                     .str.to_date("%Y%m%d", strict=False).cast(pl.Datetime("us"))) \
        .when(x.is_between(1e8, 1e11, closed="left")).then(unix(x * 1000)) \
        .when(x.is_between(1e11, 1e14, closed="left")).then(unix(x))


def read_when(text):
    """One typed date or date and time as a Python value, else None."""
    return pl.select(text_to_datetime(pl.lit(str(text), dtype=pl.String))).item()


def _textnum(e):
    """Text cells as numbers: 5  1.5  1,5  12%  5,50 € (anything else, also the words "nan" and "inf" -> empty)."""
    s = e.cast(pl.String)
    v = pl.coalesce(dot_decimal(s.str.strip_chars()).cast(pl.Float64, strict=False), text_to_number(e))
    return pl.when(v.is_finite()).then(v)


def _maybe_float(text):
    try:
        v = to_float(text)
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def _has_wild(node):
    """True when a fixed text in this part of the formula has a wildcard (* or ?)."""
    if node[0] == "str":
        return any(ch in node[1] for ch in "*?~")
    return any(_has_wild(x) for x in node if isinstance(x, tuple) and x)


def _is_text(dtype) -> bool:
    return dtype == pl.String or dtype == pl.Categorical


_EPOCH = _dt.datetime(1899, 12, 30)              # day 0 of Excel's date numbers


_SMALL_INTS = (pl.Int8, pl.Int16, pl.Int32, pl.UInt8, pl.UInt16, pl.UInt32)


_MAX_INT = 9.2e18                                # whole numbers have 64 bits: larger results are decimal numbers


def _is_clock(dtype) -> bool:
    return dtype == pl.Time or dtype == pl.Duration


def _is_temp(dtype) -> bool:
    return dtype is not None and dtype.is_temporal()


def _serial(e, dtype):
    """Dates and times as Excel's numbers of days (2024-01-31 -> 45322, 12:00 -> 0.5)."""
    if dtype == pl.Date:
        return e.cast(pl.Int32).cast(pl.Int64) + 25569
    if dtype == pl.Time:
        return e.cast(pl.Int64) / 86_400_000_000_000
    if dtype == pl.Duration:
        return e.dt.total_milliseconds() / 86_400_000
    if getattr(dtype, "time_zone", None):
        e = e.dt.replace_time_zone(None)
    return (e.cast(pl.Datetime("ms")) - pl.lit(_EPOCH, dtype=pl.Datetime("ms"))).dt.total_milliseconds() / 86_400_000


def _long_number(v: float) -> str:
    """A very small or large number as text, like Excel: written out with up to 18 decimals and below 1E+20."""
    if v != v:
        return "#NUM!"
    if abs(v) == float("inf"):
        return "#DIV/0!"
    m, _, e = f"{abs(v):.14e}".partition("e")
    digits, exp = m.replace(".", "").rstrip("0") or "0", int(e)
    sign = "-" if v < 0 else ""
    if 0 <= exp < 20:
        return sign + digits[:exp + 1].ljust(exp + 1, "0") + ("." + digits[exp + 1:] if digits[exp + 1:] else "")
    if exp < 0 and len(digits) - 1 - exp <= 18:
        return sign + "0." + "0" * (-exp - 1) + digits
    return f"{sign}{digits[0]}{'.' + digits[1:] if digits[1:] else ''}E{'-' if exp < 0 else '+'}{abs(exp):02d}"


def _shown_text(e, dtype):
    """A value as the text the sheet shows: 2 not 2.0, TRUE not true, 15 digits like Excel (empty stays empty)."""
    if dtype is None:
        s = e.cast(pl.String).str.replace(r"^(-?\d+)\.0$", "${1}").str.replace(r"^true$", "TRUE").str.replace(r"^false$", "FALSE")
        return pl.when(e.cast(pl.Float64, strict=False).is_infinite().fill_null(False)).then(pl.lit("#DIV/0!")).otherwise(s)
    if dtype.is_float():
        x = e.cast(pl.Float64)
        whole = (x.round(0) == x) & (x.abs() < 1e15)
        digits = e.cast(pl.String) if dtype == pl.Float32 else x.round_sig_figs(15).cast(pl.String)

        def rare(s):
            far = s.filter(s.is_not_null() & ((s.abs() >= 1e15) | (s.abs() < 1e-3) | s.is_nan())).unique()
            return s.replace_strict(far, pl.Series([_long_number(v) for v in far.to_list()], dtype=pl.String), default=None,
                                    return_dtype=pl.String) if far.len() else pl.Series([None], dtype=pl.String).new_from_index(0, s.len())
        return pl.when(whole).then(x.cast(pl.Int64, strict=False).cast(pl.String)) \
            .when(x.abs().is_between(1e-3, 1e15, closed="left")).then(digits) \
            .otherwise(x.map_batches(rare, return_dtype=pl.String, is_elementwise=True))
    if dtype == pl.Boolean:
        return pl.when(e).then(pl.lit("TRUE")).when(~e).then(pl.lit("FALSE"))
    if dtype == pl.Datetime:
        return e.dt.to_string("%Y-%m-%d %H:%M:%S%.f")
    if dtype == pl.Time:
        return e.dt.to_string("%H:%M:%S%.f")
    return e.cast(pl.String)


def _parse_when(s):
    """A date, date-time or time typed as text (2024-01-31, 31/01/2024 13:45, 08:30) as a Python value, else None."""
    s = s.strip()
    if not re.match(r"^\d{1,4}[-/.:]\d", s):
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        try:
            return _dt.time(int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
        except ValueError:
            return None
    d = read_when(s)
    return d if d is None or ":" in s else d.date()


def _wild_rx(p, whole=True):
    """Excel's wildcards * ? (and ~* ~? for the characters themselves) as a regular expression without case."""
    out, i = "", 0
    while i < len(p):
        ch = p[i]
        if ch == "~" and i + 1 < len(p) and p[i + 1] in "*?~":
            ch, i = p[i + 1], i + 1
            out += re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", ch)
        else:
            out += ".*" if ch == "*" else "." if ch == "?" else re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", ch)
        i += 1
    return "(?is)^" + out + "$" if whole else out


# --------------------------------------------------------------------------- tokenizer
# [Column]. The name may have brackets in it: [Price [EUR]]; single ones get an apostrophe, like in Excel: [a']b]
BRACKET = r"\[(?:'[\[\]]|\[(?:[^\[\]]|\[[^\[\]]*\])*\]|[^\[\]])+\]"
_TOKEN_RE = re.compile(
    r"""
     (?P<ws>\s+)
    |(?P<string>"(?:[^"]|"")*")
    |(?P<sheet>'(?:[^']|'')+'!|[A-Za-z_À-ɏ][A-Za-z0-9_.À-ɏ]*!)
    |(?P<bracket>""" + BRACKET + r""")
    |(?P<range>\$?[A-Za-z]{1,3}\$?\d*:\$?[A-Za-z]{1,3}\$?\d*)
    |(?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?%?)
    |(?P<cell>\$?[A-Za-z]{1,3}\$?\d+(?![A-Za-z0-9_.(]))
    |(?P<ident>[A-Za-z_À-ɏ][A-Za-z0-9_.À-ɏ]*)
    |(?P<op><>|<=|>=|!=|==|[-+*/^&=<>(),;%])
    """,
    re.X,
)


_STRUCT_REF = re.compile(r'"(?:[^"]|"")*"|' + BRACKET + r"|(?<![!\w.'])([A-Za-z_][\w.]*)(" + BRACKET + ")")


def column_ref(name: str) -> str:
    """A column the way a formula writes it: [Price], [Price [EUR]], [a']b]."""
    ref = f"[{name}]"
    m = _TOKEN_RE.match(ref + "+[x]")
    if m and m.group("bracket") == ref and "'[" not in name and "']" not in name:
        return ref
    return "[" + re.sub(r"([\[\]])", r"'\1", str(name)) + "]"


def bracket_name(text: str) -> str:
    """The column name of a [reference]."""
    return re.sub(r"'([\[\]])", r"\1", text[1:-1])


def _structured_refs(text: str) -> str:
    """Table[Column] (Excel's structured reference) -> Table![Column], the way other tables are already referenced."""
    if "[" not in text:
        return text
    return _STRUCT_REF.sub(lambda m: f"{m.group(1)}!{m.group(2)}" if m.group(1) else m.group(0), text)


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
        n = self.operand()
        while self.is_op("%"):                        # A1%  (B1+C1)%
            self.take()
            n = ("bin", "/", n, ("num", 100))
        return n

    def operand(self):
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
            return ("num", int(v) if re.fullmatch(r"\d+", v) else f)
        if k == "string":
            return ("str", v[1:-1].replace('""', '"'))
        if k == "bracket":
            return ("bracket", bracket_name(v))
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


_ALL = lambda i: True  # noqa: E731


# functions that work on whole ranges: which of their arguments are ranges (the others are values of the row)
_RANGE_ARGS = {**{f: _ALL for f in (
    "SUMPRODUCT", "SUMSQ", "STDEV.P", "STDEVP", "VAR.P", "VARP", "STDEVA", "AVERAGEA", "MAXA", "MINA", "GEOMEAN",
    "HARMEAN", "AVEDEV", "DEVSQ", "MODE", "MODE.SNGL", "CORREL", "SLOPE", "INTERCEPT", "NPV", "IRR", "SUBTOTAL",
    "COLUMNS", "COLUMN")},
    **{f: (lambda i: i == 0) for f in ("COUNTIF", "INDEX", "LARGE", "SMALL", "PERCENTILE", "QUARTILE", "PERCENTILE.INC",
                                       "QUARTILE.INC", "PERCENTILE.EXC", "QUARTILE.EXC", "PERCENTRANK")},
    **{f: (lambda i: i in (0, 2)) for f in ("SUMIF", "AVERAGEIF")},
    **{f: (lambda i: i % 2 == 1 or i == 0) for f in ("SUMIFS", "AVERAGEIFS", "MAXIFS", "MINIFS")},
    "COUNTIFS": lambda i: i % 2 == 0,
    **{f: (lambda i: i in (1, 2)) for f in ("XLOOKUP", "LOOKUP", "FORECAST", "FORECAST.LINEAR")},
    **{f: (lambda i: i == 1) for f in ("MATCH", "XMATCH", "VLOOKUP", "HLOOKUP", "RANK", "RANK.AVG")}}
# alternative spellings -> the function that implements them
_ALIASES = {"AVG": "AVERAGE", "MEAN": "AVERAGE", "RANK.EQ": "RANK", "CEILING.PRECISE": "CEILING.MATH",
            "FLOOR.PRECISE": "FLOOR.MATH"}

_TEXT_FUNCS = {"CONCAT", "CONCATENATE", "TEXTJOIN", "UPPER", "LOWER", "PROPER", "TRIM", "LEFT", "RIGHT", "MID",
               "SUBSTITUTE", "TEXT", "TEXTBEFORE", "TEXTAFTER", "REPLACE", "REPT", "CLEAN"}



def _lookup_key(e, dtype=None):
    """Lookup keys compare like Excel: case-insensitive, ignoring spaces at the ends, and 1 equals 1.0."""
    if dtype is not None:
        if dtype.is_integer() or dtype == pl.Date or dtype == pl.Boolean:
            return e.cast(pl.String)
        if dtype.is_float():
            x = e.cast(pl.Float64)
            whole = (x.round(0) == x) & (x.abs() < 9e18)
            return pl.when(whole).then(x.cast(pl.Int64, strict=False).cast(pl.String)).otherwise(x.cast(pl.String))
        if dtype == pl.Datetime:                        # midnight is the plain date
            return e.dt.to_string("%Y-%m-%d %H:%M:%S%.f").str.strip_suffix(" 00:00:00")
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
        self.lower = {}                                 # (two columns "ID" and "id": the exact name wins, see _named)
        for c in self.columns:
            self.lower.setdefault(c.lower(), c)
        self._exact = set(self.columns)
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
        self.row = None                  # the one row (0-based) that is calculated; None: many rows at once
        self.arr = False                 # inside a function that reads ranges: a cell like D1 is one value there
        self.moving = False              # a range moves with the row (A1:A5 filled down): see row_by_row
        self._memo, self._types = {}, {}

    def _scalar(self, e):
        if self.scalar_eval is None:
            return e
        v = self.scalar_eval(e)
        return pl.lit(None, dtype=self.etype(e)) if v is None else self._const_expr(v)

    @staticmethod
    def _const_expr(v):
        """A fixed value; whole numbers always with 64 bits (Polars would calculate small ones with 32)."""
        if isinstance(v, int) and not isinstance(v, bool):
            return pl.lit(v, dtype=pl.Int64) if abs(v) < _MAX_INT else pl.lit(float(v))
        return pl.lit(v)

    def etype(self, e):
        """The data type an expression gives (None when that cannot be told)."""
        sch = {c: self.schema[c] for c in self.deps if c in self.schema}
        sch[self.rid] = pl.UInt32
        try:
            return pl.LazyFrame(schema=sch).select(e.alias("\x00t")).collect_schema()["\x00t"]
        except Exception:  # noqa: BLE001
            return None

    def ty(self, node):
        """The data type of any part of the formula."""
        key = (id(node), self.arr)
        if key not in self._types:
            t = self.dtype_of(node)
            self._types[key] = (node, t if t is not None else self.etype(self.c(node)))
        return self._types[key][1]

    def _is_int(self, node):
        """Whole numbers (after num(): TRUE/FALSE and plain dates are whole numbers too)."""
        t = self.ty(node)
        return t is not None and (t == pl.Boolean or t == pl.Date or t == pl.Int64 or t in _SMALL_INTS)

    # ---- column resolution
    def _by_letters(self, letters):
        idx = letters_to_index(letters)
        if not 0 <= idx < len(self.columns):
            raise FormulaError(f"Column {letters} does not exist")
        return self.columns[idx]

    def _named(self, name):
        """The column with this name, else None. Spaces around it and Excel's @ (this row) do not matter."""
        if name in self._exact:
            return name
        for n in (name, name.strip(), name.strip().lstrip("@").strip()):
            c = self.lower.get(n.lower())
            if c is not None:
                return c
        n = name.strip().lstrip("@").strip()
        if n[:1] == "[" and n[-1:] == "]":                      # [@[Unit price]]
            return self._named(n[1:-1])
        return next((c for low, c in self.lower.items() if low.strip() == n.lower()), None)

    def resolve(self, node) -> str:
        k = node[0]
        if k == "bracket":
            c = self._named(node[1])
            if c is None:
                raise FormulaError(f"Unknown column [{node[1].strip()}]")
            return c
        if k == "name":
            c = node[1] if node[1] in self._exact else self.lower.get(node[1].lower())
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
        key = (id(n), self.arr)
        hit = self._memo.get(key)
        if hit is None:
            hit = self._memo[key] = (n, self._compile(n))
        return hit[1]

    def _compile(self, n) -> pl.Expr:
        k = n[0]
        if k == "num":
            return self._const_expr(n[1])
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
            rows = self._rows(n)
            if rows:
                self.has_agg = True
                e = e.slice(*rows)
            return e
        if k == "cell":
            col = self._by_letters(n[1])
            row_abs = n[4] if len(n) > 4 else True
            if self.anchor_row is not None and not row_abs:     # relative reference, Excel style
                off = n[2] - 1 - self.anchor_row
                self.deps.add(col)
                if self.arr:                                    # next to a range: one value, not the whole column
                    if self.row is not None:
                        return self._cell_const(col, self.row + off)
                    self.moving = self.needs_order = True
                if off:
                    self.needs_order = True
                    return pl.col(col).shift(-off)
                return pl.col(col)
            if self.cell_lookup is None:
                raise FormulaError("Cell references are not available here")
            return self._const_expr(self.cell_lookup(col, n[2]))
        if k == "neg":
            return -self.num(n[1])
        if k == "bin":
            return self._bin(*n[1:])
        if k == "func":
            name = _ALIASES.get(n[1], n[1])
            fn = getattr(self, "f_" + name.replace(".", "_"), None)
            if fn is None and name not in _AGG:
                raise FormulaError(f"Unknown function {n[1]}()")
            was = self.arr
            self.arr = was or ((name in _AGG or name in SPILL_FUNCS or name == "SUMPRODUCT" or _RANGE_ARGS.get(name) is _ALL)
                               and self._has_range(n[2]))
            try:
                e = self._agg_func(name, n[2]) if name in _AGG else fn(n[2])
            finally:
                self.arr = was
            if self.etype(e) in _SMALL_INTS:                    # MONTH, LEN, COUNT …: 8 or 32 bits overflow in MONTH()*100
                e = e.cast(pl.Int64)
            return e
        if k == "sheet" and n[2][0] == "cell":
            return self._sheet_cell(n)
        if k == "sheet":
            frame, other = self._other_sheet(n)
            s = frame.get_column(other.resolve(n[2]))
            rows = self._rows(n[2])
            if rows:
                s = s.slice(*rows)
            self.has_agg = True
            return pl.lit(s)
        raise FormulaError(f"Cannot compile {k}")

    def _cell_const(self, col, r):
        """The value of row r (0-based) of a column of this sheet; empty outside the sheet."""
        if self.cell_lookup is None:
            raise FormulaError("Cell references are not available here")
        if r < 0:
            raise FormulaError("#REF! The formula refers to a cell above the first row")
        try:
            v = self.cell_lookup(col, r + 1)
        except FormulaError:
            v = None
        return pl.lit(None, dtype=self.schema.get(col)) if v is None else self._const_expr(v)

    def _rows(self, node):
        """(first row, number of rows) of a range such as A2:A100, None for a whole column. Without $ the range moves
        with the row the formula is in."""
        if node[0] != "range" or not (node[3] or node[4]):
            return None
        r1, r2 = node[3] or 1, node[4]
        a1, a2 = (node[5], node[6]) if len(node) > 6 else (True, True)
        if self.anchor_row is not None and not (a1 and (a2 or not r2)):
            if self.row is None:
                self.moving = self.needs_order = True
            else:
                move = self.row - self.anchor_row
                r1 += 0 if a1 else move
                r2 = r2 if a2 or not r2 else r2 + move
        if not r2:
            return max(r1, 1) - 1, None
        r1, r2 = max(min(r1, r2), 1), max(r1, r2)
        return r1 - 1, max(r2 - r1 + 1, 0)

    def _moves(self, node):
        """True for a range that is another one on every row (A$1:A1 or A1:A5, filled down)."""
        n = node[2] if node[0] == "sheet" else node
        if n[0] != "range" or len(n) < 7 or self.anchor_row is None or self.row is not None or not (n[3] or n[4]):
            return False
        return bool((n[3] and not n[5]) or (n[4] and not n[6]))

    def _has_range(self, node):
        """True when a part of the formula reads a range (A1:A9, A:A, a column of another sheet)."""
        if isinstance(node, tuple) and node and isinstance(node[0], str):
            if node[0] == "range":                             # (B2:D2 is a row: three cells)
                return not (node[3] and node[3] == node[4] and bool(node[5]) == bool(node[6]))
            if node[0] == "sheet":
                return node[2][0] != "cell"
        return any(self._has_range(x) for x in node if isinstance(x, (list, tuple)))

    def _row_dep(self, node):
        """True when the value can be another one on every row; False for one value such as MAX(A:A) or $B$1*2."""
        k = node[0]
        if k in ("bracket", "name", "range"):
            return True
        if k == "cell":
            return self.anchor_row is not None and not (len(node) > 4 and node[4]) and not (self.arr and self.row is not None)
        if k == "sheet":
            return node[2][0] != "cell" or self._row_dep(node[2])
        if k == "neg":
            return self._row_dep(node[1])
        if k == "bin":
            return self._row_dep(node[2]) or self._row_dep(node[3])
        if k != "func":
            return False
        name, args = _ALIASES.get(node[1], node[1]), node[2]
        if name in ("RAND", "RANDBETWEEN") or (name == "ROW" and not args):
            return True
        if name in _AGG:
            args = self._split_block(args)
            if len(args) > 1 and not any(a[0] in ("range", "sheet") for a in args):
                return any(self._row_dep(a) for a in args)
            is_range = _ALL
        elif name in SPILL_FUNCS or (name in ("AND", "OR") and len(args) == 1 and self.colish(args[0])):
            is_range = _ALL
        elif name in ("TEXTJOIN", "CONCAT", "CONCATENATE") and self._joins_column(name, args):
            is_range = _ALL
        elif name == "ROWS":
            return any(self._moves(a) for a in args)
        else:
            is_range = _RANGE_ARGS.get(name, lambda i: False)
        for i, a in enumerate(args):
            if is_range(i) and (self.colish(a) or a[0] == "sheet" and a[2][0] != "cell"):
                if self._moves(a):
                    return True
            elif is_range(i) and is_range is _ALL and a[0] != "cell":      # SUM(A1:A5*B1:B5), MAX(IF(A:A=D1,B:B))
                if self._rel_cell(a):
                    return True
            elif self._row_dep(a):
                return True
        return False

    def _rel_cell(self, node):
        """True when a part of the formula is a cell (or range) that moves with the row."""
        if isinstance(node, tuple) and node and node[0] == "cell":
            return self._row_dep(node)
        if isinstance(node, tuple) and node and node[0] == "range":
            return self._moves(node)
        return any(self._rel_cell(x) for x in node if isinstance(x, (list, tuple)))

    def _const(self, node):
        """The value of a part of the formula that is the same on every row, as a Python value."""
        e = self.c(node)
        s = pl.select(e.alias("v")).to_series() if self.frame is None or not self.deps else \
            self._fsel(e.alias("v")).get_column("v")
        return s[0] if s.len() else None

    def _by_row(self, rids, vals):
        """The values worked out for some rows, put next to those rows."""
        self.has_agg = True
        key = pl.col(self.rid).cast(pl.Int64)
        rids = rids.cast(pl.Int64)
        if rids.len() and rids[0] == 0 and rids[-1] == rids.len() - 1 and rids.is_sorted() and rids.n_unique() == rids.len():
            return pl.lit(vals).gather(pl.when(key < rids.len()).then(key))
        return key.replace_strict(rids, vals, default=None, return_dtype=vals.dtype)

    ROW_BY_ROW = 3000

    def row_by_row(self, tree, rids):
        """A filled formula with ranges that move (MEDIAN(A1:A5), VLOOKUP(D1,A1:B9,2)): every row has its own range, so
        it is worked out cell by cell, like Excel does."""
        need = [c for c in self.columns if c in self.deps]
        n = rids.len() if rids is not None else self._height()
        if n > self.ROW_BY_ROW or n * self._height() > 2_000_000_000:
            raise FormulaError(f"This formula has a range without $ (like A1:A9), which moves down with every row; that is "
                               f"possible for at most {self.ROW_BY_ROW:,} rows. Write $A$1:$A$9 to keep the range in place, "
                               f"or A:A for the whole column.")
        df = self._fsel(pl.col(self.rid), *[pl.col(c) for c in need])
        if rids is None:
            rids = df.get_column(self.rid)

        def cell(col, row):
            return df.get_column(col)[row - 1] if 1 <= row <= df.height else None
        sheets, out = self.__dict__.setdefault("_sheet_cache", {}), []
        for r in rids.to_list():
            one = Compiler(self.columns, self.schema, self.rid, cell, df, None, self.anchor_row)
            one.row, one.arr, one._sheet_cache = r, self.arr, sheets
            try:
                v = df.select(one.c(tree).alias("v"))
            except FormulaError as e:
                if not str(e).startswith("#REF!"):
                    raise
                v = pl.DataFrame({"v": [None]})
            out.append(v if v.height == 1 else v.slice(r, 1))
        return self._by_row(rids, pl.concat(out, how="vertical_relaxed").get_column("v").rechunk())

    def _height(self):
        fr = self.frame
        if isinstance(fr, pl.DataFrame):
            return fr.height
        doc = getattr(fr, "doc", None)
        return getattr(doc, "total_rows", 10 ** 9) if doc is not None else 10 ** 9

    def _col_bound(self, col):
        """The largest absolute value in a column of whole numbers (kept while the data stays the same)."""
        import lookupindex
        fr = self.frame
        if fr is None:
            return 2 ** 40
        if getattr(fr, "base", None) is not None:       # a large file being recalculated: the values before it tell enough
            fr = type(fr)(fr.doc)
        ends = [pl.col(col).min().alias("a"), pl.col(col).max().alias("b")]

        def build():
            got = fr.select(*ends)
            got = got.collect() if isinstance(got, pl.LazyFrame) else got
            return (max(abs(int(v or 0)) for v in got.row(0)),)
        try:
            key, objs = self._frame_index_key(fr, "bound", col)
            return lookupindex.cached(key, objs, build)[0]
        except Exception:  # noqa: BLE001        # a column that is just being made
            return 2 ** 40

    def _bound(self, node):
        """How large a whole number can get: only then is it worth calculating with decimals (which keep 15 digits)."""
        k = node[0]
        if k == "num":
            return abs(node[1])
        if k == "neg":
            return self._bound(node[1])
        if k == "bin" and node[1] in ("+", "-", "*"):
            x, y = self._bound(node[2]), self._bound(node[3])
            return x * y if node[1] == "*" else x + y
        if k in ("bracket", "name", "range", "cell") and self.schema.get(self._by_letters(node[1]) if k == "cell" else
                                                                        self.resolve(node)) == pl.Int64:
            return self._col_bound(self._by_letters(node[1]) if k == "cell" else self.resolve(node))
        if k == "sheet" and node[2][0] != "cell" and self.ty(node) == pl.Int64:
            s = self._series_of(node, "")
            return max(abs(s.min() or 0), abs(s.max() or 0))
        if k == "func" and node[1] not in ("LEN", "ROW", "COUNT", "COUNTA", "COUNTIF", "COUNTIFS", "YEAR", "MONTH", "DAY"):
            size = 2 ** 31                               # MAX([id]), IF(…, [id], 0): as large as what goes in
            for a in node[2]:
                try:
                    if a[0] != "missing" and self._is_int(a):
                        size = max(size, self._bound(a) * (self._height() if node[1].startswith("SUM") else 1))
                except FormulaError:                     # a range of several columns
                    pass
            return size
        return 2 ** 31

    def _sum_of(self, node, e):
        """The sum; as a decimal number when whole numbers of that size could overflow (19-digit codes)."""
        if self._is_int(node) and self._bound(node) * self._height() >= _MAX_INT:
            e = e.cast(pl.Float64)
        return e.sum()

    def _sheet_cell(self, n):
        """Sheet2!C5: one cell of another sheet (a relative row moves with the row when the formula is filled down)."""
        frame, other = self._other_sheet(n)
        inner = n[2]
        ser = frame.get_column(other._by_letters(inner[1]))
        self.has_agg = True
        r = inner[2] - 1
        if self.anchor_row is not None and not (inner[4] if len(inner) > 4 else True):
            off = r - self.anchor_row
            if not self.arr:
                return self._at(ser, pl.col(self.rid).cast(pl.Int64) + off + 1, ("cell", "A", 1, False, False))
            if self.row is None:
                self.moving = self.needs_order = True
            else:
                r = self.row + off
        return pl.lit(ser[r] if 0 <= r < ser.len() else None, dtype=ser.dtype)

    @staticmethod
    def txt(e):
        return e.cast(pl.String).fill_null("")

    def shown(self, node, e):
        """A value as text the way the sheet shows it: 1 not 1.0, TRUE not true (used by &, CONCAT…)."""
        return _shown_text(e, self.ty(node)).fill_null("")

    _REF = ("cell", "bracket", "name", "range", "sheet")

    def num(self, node, blank0=True, dates=False):
        """Compile an operand for arithmetic: text columns are read as numbers (bad values -> empty).
        Like Excel, an empty cell counts as 0 (blank0); SUM/AVERAGE/MIN/MAX skip empty cells instead.
        Dates and times become Excel's numbers of days, unless dates=True (MAX of a date column is a date)."""
        e = self.c(node)
        if node[0] == "range":
            blank0 = False
        t = self.ty(node)
        if _is_text(t):
            conv = _textnum(e)
            if blank0 and node[0] in self._REF:
                blank = e.is_null() | (e.cast(pl.String).str.strip_chars() == "")
                return pl.when(blank).then(pl.lit(0.0)).otherwise(conv)
            return conv
        if _is_temp(t):
            if dates:
                return e
            e = _serial(e, t)
        elif t == pl.Boolean or t in _SMALL_INTS:
            e = e.cast(pl.Int64)
        elif t is not None and t.is_numeric() and t != pl.Int64 and t != pl.Float64:      # 128 bits, decimals of a database
            e = e.cast(pl.Float64)
        if blank0 and node[0] in self._REF and (t is not None and t != pl.Null or node[0] == "cell"):
            return e.fill_null(0)
        return e

    def blankable(self, node, e, other_text: bool):
        """An empty cell compared with something: '' next to text, 0 next to numbers (Excel rules)."""
        t = self.ty(node)
        if other_text or _is_text(t):
            return _shown_text(e, t).fill_null("")
        if node[0] in self._REF and (t is None or t.is_numeric()):
            return e.fill_null(0)
        return e

    def _is_temporal(self, node):
        return _is_temp(self.ty(node))

    def _date_arith(self, op, a, b):
        """Dates are numbers of days in Excel: date + 5, date - date, date + time."""
        ta, tb = self.ty(a), self.ty(b)
        da, db = _is_temp(ta), _is_temp(tb)
        if not (da or db) or op not in ("+", "-"):
            return None
        A, B = self.c(a), self.c(b)
        ms = pl.Datetime("ms")
        if da and db:
            ca, cb = _is_clock(ta), _is_clock(tb)
            if op == "-" and ta == pl.Date and tb == pl.Date:
                return (A - B).dt.total_days()
            if ca == cb:
                if op == "+" and not ca:
                    raise FormulaError("Two dates cannot be added")
                A, B = _serial(A, ta), _serial(B, tb)
                return A + B if op == "+" else A - B
            if ca and op == "-":
                raise FormulaError("A time minus a date is not a date")
            day, clock, tc = (B, A, ta) if ca else (A, B, tb)
            part = pl.duration(milliseconds=(_serial(clock, tc) * 86_400_000).round(0).cast(pl.Int64))
            return day.cast(ms) + part if op == "+" else day.cast(ms) - part
        if db and op == "-":
            raise FormulaError("A number minus a date is not a date")
        day, td, n = (A, ta, b) if da else (B, tb, a)
        if _is_clock(td):
            x = _serial(day, td)
            return x + self.num(n) if op == "+" else x - self.num(n)
        if self._is_int(n):
            part = pl.duration(days=self.num(n))
        else:                                                    # half a day: the result has a time of day too
            part = pl.duration(milliseconds=(self.num(n) * 86_400_000).round(0).cast(pl.Int64))
            if td == pl.Date and not (n[0] == "num" and float(n[1]).is_integer()):
                day = day.cast(ms)
        return day + part if op == "+" else day - part

    def _bin(self, op, a, b):
        r = self._date_arith(op, a, b)
        if r is not None:
            return r
        if op == "&":
            return pl.concat_str([self.shown(a, self.c(a)), self.shown(b, self.c(b))])
        if op not in ("+", "-", "*", "/", "^"):
            return self._compare(op, a, b)
        A, B = self.num(a), self.num(b)
        ints = self._is_int(a) and self._is_int(b)
        if op == "/":
            return pl.when(B == 0).then(pl.lit(float("inf"))).otherwise(self._div(A, B, self._row_dep(b)))   # #DIV/0!
        if op == "^":
            if ints and b[0] == "num" and 0 <= b[1] <= 60 and self._bound(a) ** b[1] < 2 ** 53:
                return A.pow(pl.lit(b[1], dtype=pl.UInt32))
            return A.cast(pl.Float64).pow(B.cast(pl.Float64))
        if ints:
            x, y = self._bound(a), self._bound(b)
            if (x * y if op == "*" else x + y) >= _MAX_INT:
                A, B, ints = A.cast(pl.Float64), B.cast(pl.Float64), False
        if op == "*":
            return A * B
        r = A + B if op == "+" else A - B
        if ints:
            return r
        # 0.1+0.2-0.3 is 0 in Excel, not 0.00000000000000006: what is left after 15 equal digits is only rounding noise
        return pl.when(r.abs() < A.abs() * 1e-15).then(pl.lit(0.0)).otherwise(r)

    @staticmethod
    def _div(a, b, column=False):
        """a / b. For a column divided by one number Polars multiplies by 1/b, which makes 33/10 3.3000000000000003."""
        return a / b if column else a / (b + a.is_null().cast(pl.Float64) * 0)

    def _compare(self, op, a, b):
        """= <> < > <= >= by Excel's rules: text without regard to case, numbers with 15 digits, dates as dates."""
        def cmp(x, y):
            return {"=": x.__eq__, "<>": x.__ne__, "<": x.__lt__, ">": x.__gt__, "<=": x.__le__, ">=": x.__ge__}[op](y)
        ta, tb = self.ty(a), self.ty(b)
        da, db, xa, xb = _is_temp(ta), _is_temp(tb), _is_text(ta), _is_text(tb)

        def plain(t):
            return t is not None and (t.is_numeric() or t == pl.Boolean)
        if da != db and not (plain(ta) or plain(tb)):
            r = self._compare_date_text(cmp, a, b, da)
            if r is not None:
                return r.fill_null(op == "<>")
        elif da and db:
            if _is_clock(ta) != _is_clock(tb):
                return cmp(self.num(a), self.num(b))
            return cmp(self.c(a), self.c(b))
        elif (da or plain(ta)) and (db or plain(tb)):
            A, B = self.num(a), self.num(b)
            if not (self._is_int(a) and self._is_int(b)) and any(n[0] in ("bin", "func", "neg") for n in (a, b)):
                A, B = A.cast(pl.Float64).round_sig_figs(15), B.cast(pl.Float64).round_sig_figs(15)   # 0.1+0.2 = 0.3
            return cmp(A, B)
        elif (xa and plain(tb)) or (xb and plain(ta)):
            t, n = (a, b) if xa else (b, a)
            if n[0] == "num" or (op not in ("=", "<>") and not (t[0] == "str" and _maybe_float(t[1]) is None)):
                return cmp(self.num(a), self.num(b)).fill_null(op == "<>")       # "5" typed as text is a number here
        A, B = self.blankable(a, self.c(a), xb), self.blankable(b, self.c(b), xa)
        if xa or xb:
            A, B = A.str.to_lowercase(), B.str.to_lowercase()
        return cmp(A, B)

    def _compare_date_text(self, cmp, a, b, date_first):
        d, x = (a, b) if date_first else (b, a)
        td, D = self.ty(d), self.c(d)
        if x[0] == "str":
            v = _parse_when(x[1])
            if v is None or isinstance(v, _dt.time) != (td == pl.Time) or td == pl.Duration:
                return None
            X = pl.lit(v)
        elif _is_text(self.ty(x)) and not _is_clock(td):
            X, D = self._as_date(x), D.cast(pl.Datetime("us"))
        else:
            return None
        return cmp(D, X) if date_first else cmp(X, D)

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
        if node[0] in ("cell", "sheet", "bin", "func", "neg") and not self._row_dep(node):     # $B$1, 1+1, COUNT(A:A)
            v = self._const(node)
            if kind == (int, float) and isinstance(v, str):
                v = _maybe_float(v)
            if isinstance(v, kind):
                return v
        raise FormulaError(f"{fname}(): this argument must be a constant value")

    def _join_types(self, nodes):
        """The results of IF, IFS, SWITCH …: a column holds one type, so numbers next to text become text written the way
        the sheet shows them (2 not 2.0). "" next to numbers or dates is simply an empty cell."""
        es, ts = [self.c(n) for n in nodes], [self.ty(n) for n in nodes]
        if any(t is None for t in ts):
            return es
        empty = [n[0] == "str" and n[1] == "" or t == pl.Null for n, t in zip(nodes, ts)]
        kinds = {"x" if _is_text(t) else "d" if _is_temp(t) and not _is_clock(t) else "c" if _is_clock(t) else "n"
                 for t, z in zip(ts, empty) if not z}
        if not kinds:
            return es
        if "x" not in kinds:
            if "n" in kinds and len(kinds) > 1:                                   # IF(…, date, 0): no date at all
                empty = [z or n == ("num", 0) for n, z in zip(nodes, empty)]
                kinds = {"n" if t.is_numeric() or t == pl.Boolean else "d" for t, z in zip(ts, empty) if not z}
            es = [pl.lit(None) if z else e for e, z in zip(es, empty)]
            if len(kinds) == 1:
                return es
            return [e if z else _shown_text(e, t) for e, t, z in zip(es, ts, empty)]
        return [e if _is_text(t) else _shown_text(e, t) for e, t in zip(es, ts)]

    def _cond(self, node, fill=True):
        """A condition: TRUE/FALSE, or a number (0 is FALSE, anything else TRUE); empty is FALSE."""
        e, t = self.c(node), self.ty(node)
        if t == pl.Boolean or t is None:
            r = e
        elif _is_text(t):
            r = e.cast(pl.String).str.strip_chars().str.to_lowercase() == "true"
            r = r | (_textnum(e) != 0).fill_null(False)
        elif t == pl.Null:
            r = pl.lit(None, dtype=pl.Boolean)
        else:
            r = self.num(node, False) != 0
        return r.fill_null(False) if fill else r

    # ---- aggregates
    @staticmethod
    def _agg(e, how, dtype=None):
        if how == "count":
            return (_textnum(e) if _is_text(dtype) else e).count()
        if how in ("counta", "countblank"):
            full = e.is_not_null() & (e.cast(pl.String) != "") if dtype is None or _is_text(dtype) else e.is_not_null()
            return (full if how == "counta" else ~full).sum()
        if how == "product":
            return e.cast(pl.Float64).product()
        r = getattr(e, how)()
        if dtype is None or _is_temp(dtype):
            return r
        # no numbers at all: AVERAGE is #DIV/0!, MIN and MAX are 0
        return r.fill_null(float("inf")) if how == "mean" else r.fill_null(0) if how in ("min", "max") else r

    def _window(self, node, how):
        """Ranges that move with the row in a filled formula: B2:B4 (rolling), B$2:B2 (running), B2:B$9 (what is left)."""
        if not self._moves(node) or node[0] != "range" or not node[4]:
            return None
        r1, r2, a1, a2 = node[3] or 1, node[4], node[5] or not node[3], node[6]
        col = self.resolve(node)
        self.deps.add(col)
        t = self.schema.get(col)
        if _is_temp(t) and how not in ("count", "counta", "countblank"):
            return None
        self.needs_order = self.has_agg = True
        e = pl.col(col)
        num = _textnum(e) if _is_text(t) else e.cast(pl.Float64, strict=False)
        if how in ("counta", "countblank"):
            num = pl.when(e.is_not_null() & (e.cast(pl.String) != "")).then(pl.lit(1.0))
        n = pl.len().cast(pl.Int64)

        def mean(tot, cnt):
            return pl.when(cnt == 0).then(pl.lit(float("inf"))).otherwise(tot / cnt)
        if not a1 and not a2:
            lo, hi = sorted((r1 - 1 - self.anchor_row, r2 - 1 - self.anchor_row))
            w = hi - lo + 1
            idx = pl.int_range(pl.len(), dtype=pl.Int64)
            size = (idx + hi - pl.max_horizontal(idx + lo, pl.lit(0, dtype=pl.Int64)) + 1).clip(0)      # (from row 1 on)
            if w <= 64:
                # each row looks at rows i+lo .. i+hi; rows past the end of the sheet count as empty (Excel)
                parts = [num.shift(-k) for k in range(lo, hi + 1)]
                cnt = pl.sum_horizontal([p_.is_not_null().cast(pl.Int64) for p_ in parts])
                tot = pl.sum_horizontal(parts)
                fns = {"sum": lambda: tot, "count": lambda: cnt, "counta": lambda: cnt, "countblank": lambda: size - cnt,
                       "mean": lambda: mean(tot, cnt),
                       "min": lambda: pl.min_horizontal(parts).fill_null(0),
                       "max": lambda: pl.max_horizontal(parts).fill_null(0),
                       "median": lambda: pl.concat_list(parts).list.drop_nulls().list.median(),
                       "std": lambda: pl.concat_list(parts).list.drop_nulls().list.std(),
                       "var": lambda: pl.concat_list(parts).list.drop_nulls().list.var(),
                       "product": lambda: reduce(lambda x, y: x * y, [p_.fill_null(1.0) for p_ in parts])}
                return fns[how]() if how in fns else None
            # the rolling functions look back: rows are added below so that the last ones see what is left of their range
            pad = num.extend_constant(None, hi) if hi > 0 else num
            cnt = pad.is_not_null().cast(pl.Int64).rolling_sum(w, min_samples=1)
            roll = {"sum": lambda: pad.fill_null(0.0).rolling_sum(w, min_samples=1), "count": lambda: cnt, "counta": lambda: cnt,
                    "countblank": lambda: cnt, "mean": lambda: pad.rolling_mean(w, min_samples=1),
                    "min": lambda: pad.rolling_min(w, min_samples=1).fill_null(0),
                    "max": lambda: pad.rolling_max(w, min_samples=1).fill_null(0),
                    "median": lambda: pad.rolling_median(w, min_samples=1),
                    "std": lambda: pad.rolling_std(w, min_samples=1), "var": lambda: pad.rolling_var(w, min_samples=1)}
            if how not in roll:
                return None
            res = roll[how]().slice(hi, pl.len()) if hi > 0 else roll[how]().shift(-hi)
            if how == "mean":
                res = res.fill_null(float("inf"))
            return size - res if how == "countblank" else res
        # one end stays: running totals from the top (B$2:B2) or from the bottom (B2:B$9)
        down = bool(a1)
        fixed, off = (r1 - 1, r2 - 1 - self.anchor_row) if down else (r2 - 1, r1 - 1 - self.anchor_row)
        idx = pl.int_range(pl.len(), dtype=pl.Int64)
        masked = pl.when(idx >= fixed if down else idx <= fixed).then(num)
        up = {"reverse": not down}
        cnt = masked.is_not_null().cast(pl.Int64).cum_sum(**up)
        fill = "forward" if down else "backward"
        fns = {"sum": lambda: masked.fill_null(0).cum_sum(**up), "count": lambda: cnt, "counta": lambda: cnt,
               "countblank": lambda: cnt,
               "mean": lambda: mean(masked.fill_null(0).cum_sum(**up), cnt),
               "min": lambda: masked.cum_min(**up).fill_null(strategy=fill).fill_null(0),
               "max": lambda: masked.cum_max(**up).fill_null(strategy=fill).fill_null(0),
               "product": lambda: masked.fill_null(1.0).cum_prod(**up)}
        if how not in fns:
            return None
        res = fns[how]()
        end = idx + off                                 # the row where the moving end is now
        at = end.clip(0, n - 1) if off else end
        if off:
            res = res.gather(at)
        if how == "countblank":
            res = (end - fixed if down else fixed - end.clip(0)) + 1 - res
        return pl.when(at >= fixed if down else at <= fixed).then(res)

    @staticmethod
    def _split_block(args):
        """B2:D2 -> the cells B2, C2, D2 (a row, summed across like Excel); B2:D9 -> B2:B9, C2:C9, D2:D9."""
        out = []
        for a in args:
            if a[0] == "sheet" and a[2][0] == "range" and a[2][1] != a[2][2]:
                out.extend(("sheet", a[1], x) for x in Compiler._split_block([a[2]]))
            elif a[0] == "range" and (a[1] != a[2] or a[3] and a[3] == a[4] and bool(a[5]) == bool(a[6])):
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
        if not args:
            raise FormulaError(f"{name}() needs at least one argument")
        if len(args) == 1:
            win = self._window(args[0], how)
            if win is not None:
                return win
        elif self.anchor_row is not None and self.row is None and all(x[0] == "range" for x in args) and \
                how in ("sum", "count", "counta", "countblank", "min", "max", "mean"):
            # a moving block such as B$2:D2 (running total over several columns)
            if how == "mean":
                sums = [self._window(x, "sum") for x in args]
                cnts = [self._window(x, "count") for x in args]
                if all(w is not None for w in sums + cnts):
                    n = pl.sum_horizontal(cnts)
                    return pl.when(n == 0).then(pl.lit(float("inf"))).otherwise(pl.sum_horizontal(sums) / n)
            else:
                wins = [self._window(x, how) for x in args]
                if all(w is not None for w in wins):
                    return {"min": pl.min_horizontal, "max": pl.max_horizontal}.get(how, pl.sum_horizontal)(wins)
        if any(a[0] in ("range", "sheet") for a in args) or (len(args) == 1 and args[0][0] != "cell"):
            self.has_agg = True
            return self._agg_combined(how, name, args)
        return self._agg_rows(how, args)

    def _agg_combined(self, how, name, args):
        cells = [a for a in args if a[0] == "cell" or a[0] == "sheet" and a[2][0] == "cell"]    # SUM(A1, B1:B9): A1 is one value
        if cells and how not in ("sum", "count", "counta", "countblank", "min", "max", "mean", "product"):
            cells = []
            if self.row is None and any(self._row_dep(a) for a in args):
                self.moving = self.needs_order = True
        was, self.arr = self.arr, self.arr and not cells
        try:
            return self._agg_parts(how, name, args, cells)
        finally:
            self.arr = was

    def _agg_parts(self, how, name, args, cells):
        numeric = how in ("sum", "mean", "min", "max", "product", "median", "std", "var")

        def value(a, h):
            e = self.num(a, False, dates=h in ("min", "max", "mean", "median")) if numeric else self.c(a)
            t = self.ty(a)
            if any(a is x for x in cells):                       # the cell itself, not its column
                if h == "sum":
                    return e.fill_null(0)
                if h == "product":
                    return e.fill_null(1)
                if h in ("min", "max"):
                    return e
                if h == "count":
                    return (_textnum(e) if _is_text(t) else e).is_not_null().cast(pl.Int64)
                full = e.is_not_null() & (e.cast(pl.String) != "")
                return (full if h == "counta" else ~full).cast(pl.Int64)
            if len(args) > 1 and h in ("min", "max"):
                return self._scalar(getattr(e, h)())
            rows = self._rows(a[2] if a[0] == "sheet" else a) if h == "countblank" else None
            if rows and rows[1] is not None:                     # (the cells below the last row are empty too)
                return pl.lit(rows[1], dtype=pl.Int64) - self._scalar(self._agg(e, "counta", t)).cast(pl.Int64)
            return self._scalar(self._sum_of(a, e) if h == "sum" else self._agg(e, h, t))
        if len(args) == 1:
            return value(args[0], how)
        if how in ("median", "std", "var"):
            s = pl.concat([self._num_series(a) for a in args])
            return self._const_expr({"median": s.median, "std": s.std, "var": s.var}[how]())
        if how == "mean":
            s = reduce(lambda x, y: x + y, [value(a, "sum") for a in args])
            n = reduce(lambda x, y: x + y, [value(a, "count") for a in args])
            return pl.when(n == 0).then(pl.lit(float("inf"))).otherwise(s / n)
        parts = [value(a, how) for a in args]
        if how in ("min", "max"):
            r = (pl.min_horizontal if how == "min" else pl.max_horizontal)(parts)
            return r if any(_is_temp(self.ty(a)) for a in args) else r.fill_null(0)
        return reduce((lambda x, y: x * y) if how == "product" else (lambda x, y: x + y), parts)

    def _agg_rows(self, how, args):
        dates = how in ("min", "max", "mean", "median")
        raw = how in ("count", "counta", "countblank")
        es = [self.c(a) if raw else self.num(a, False, dates=dates) for a in args]
        if how == "sum":
            if all(self._is_int(a) for a in args) and sum(self._bound(a) for a in args) >= _MAX_INT:
                es = [e.cast(pl.Float64) for e in es]
            return pl.sum_horizontal(es)
        if how == "mean":       # AVERAGE of only empty cells is #DIV/0! in Excel
            return pl.when(pl.all_horizontal([e.is_null() for e in es])).then(pl.lit(float("inf"))) \
                .otherwise(pl.mean_horizontal(es))
        if how in ("min", "max"):        # MIN/MAX of only empty cells is 0 in Excel
            r = (pl.min_horizontal if how == "min" else pl.max_horizontal)(es)
            return r if any(_is_temp(self.ty(a)) for a in args) else r.fill_null(0)
        if how == "product":
            return reduce(lambda x, y: x * y, [e.cast(pl.Float64).fill_null(1.0) for e in es])
        if how == "count":
            return pl.sum_horizontal([(_textnum(e) if _is_text(self.ty(a)) else e).is_not_null().cast(pl.Int64)
                                      for a, e in zip(args, es)])
        if how == "counta":
            return pl.sum_horizontal([(e.is_not_null() & (e.cast(pl.String) != "")).cast(pl.Int64) for e in es])
        if how == "countblank":
            return pl.sum_horizontal([(e.is_null() | (e.cast(pl.String) == "")).cast(pl.Int64) for e in es])
        lst = pl.concat_list([e.cast(pl.Float64) for e in es]).list.drop_nulls()
        return {"median": lst.list.median(), "std": lst.list.std(), "var": lst.list.var()}[how]

    def f_SUMPRODUCT(self, args):
        self.has_agg = True
        if not args:
            raise FormulaError("SUMPRODUCT() needs arguments")
        cols = [self._col_nodes(a) if a[0] in ("range", "sheet") else [a] for a in args]
        if len({len(c) for c in cols}) > 1:
            raise FormulaError("SUMPRODUCT(): the ranges must have the same number of columns")
        total = []
        for row in zip(*cols):
            big = self._height()
            for a in row:
                big *= self._bound(a) if self._is_int(a) else 1
            es = [self.num(a) if big < _MAX_INT else self.num(a).cast(pl.Float64) for a in row]
            total.append(self._scalar(reduce(lambda x, y: x * y, es).sum()))
        return reduce(lambda x, y: x + y, total)

    # ---- conditional aggregates
    def _crit(self, rng, crit, t=None):
        """The cells that meet a criterion, by Excel's rules: 5  "5"  ">10"  "<>x"  "ab*"  ">="&date  "" (empty).
        crit: a part of the formula that is the same for all rows, or (as text) one from _loop_ifs."""
        v = crit[1] if crit[0] in ("str", "num", "bool", "val") else self._const(crit)
        op = "="
        if isinstance(v, decimal.Decimal):
            v = int(v) if v == int(v) else float(v)
        elif isinstance(v, _dt.timedelta):
            v = v / _dt.timedelta(days=1)
        if v is None:                                       # an empty criterion cell
            return rng.is_null() & rng.is_not_null()
        if isinstance(v, str):
            m = re.match(r"^(<=|>=|<>|<|>|=)?(.*)$", v, re.S)
            op, val = m.group(1) or "=", m.group(2)
            v = val
            if val == "":
                blank = rng.is_null() | (rng.cast(pl.String) == "")
                return blank if op == "=" else ~blank if op == "<>" else rng.is_null() & rng.is_not_null()
            if t == pl.Boolean and val.strip().lower() in ("true", "false"):
                v = val.strip().lower() == "true"
            elif _is_temp(t) and _parse_when(val) is not None:
                v = _parse_when(val)
            elif _maybe_float(val) is not None:
                whole = re.fullmatch(r"\s*[-+]?\d{1,18}\s*", val)
                v = int(val) if whole else _maybe_float(val)
                if _is_text(t) and op in ("=", "<>") and len(val.strip()) > 15:    # codes with more digits than a number has
                    v = val

        def cmp(x, y):
            return {"=": x == y, "<>": x.ne_missing(y), "<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]
        if isinstance(v, bool):
            if t == pl.Boolean:
                return cmp(rng, pl.lit(v))
            v = "true" if v else "false"
        if isinstance(v, (_dt.date, _dt.time)):
            clock = isinstance(v, _dt.time)
            if _is_temp(t) and clock == (t == pl.Time) and t != pl.Duration:
                if clock:
                    return cmp(rng, pl.lit(v))
                v = v if isinstance(v, _dt.datetime) else _dt.datetime(v.year, v.month, v.day)
                return cmp(rng.cast(pl.Datetime("us")), pl.lit(v, dtype=pl.Datetime("us")))
            if t is not None and t.is_numeric() and not clock:
                v = pl.select(_serial(pl.lit(v), pl.Datetime if isinstance(v, _dt.datetime) else pl.Date)).item()
            else:
                v = str(v)
        if isinstance(v, (int, float)):
            if t is not None and t.is_integer() and isinstance(v, int):
                return cmp(rng, self._const_expr(v))
            if _is_temp(t):
                return cmp(_serial(rng, t).cast(pl.Float64), pl.lit(float(v)))
            x = _textnum(rng) if t is None or _is_text(t) else rng.cast(pl.Float64, strict=False)
            return cmp(x, pl.lit(float(v)))
        s = _shown_text(rng, t).str.to_lowercase()
        if op in ("=", "<>"):
            if any(ch in v for ch in "*?"):
                hit = s.str.contains(_wild_rx(v)) & (s != "")
            else:
                hit = s == v.replace("~~", "~").lower()
            return hit if op == "=" else ~hit.fill_null(False)
        s = pl.when(s != "").then(s)
        return cmp(s, pl.lit(v.lower()))

    def _split_crit(self, crit):
        """A criterion built on every row -> (operator, the value next to it): ">="&A2 -> (">=", A2); A2 -> ("=", A2).
        (None, crit) when it is built in another way ("*"&A2&"*")."""
        parts, todo = [], [crit]
        while todo:
            n = todo.pop(0)
            if n[0] == "bin" and n[1] == "&":
                todo[:0] = [n[2], n[3]]
            else:
                parts.append(n)
        if len(parts) == 1:
            return "=", crit
        if len(parts) == 2 and parts[0][0] == "str" and parts[0][1] in ("<", ">", "<=", ">=", "="):
            return parts[0][1], parts[1]
        return None, crit

    def _run(self, src, fn):
        """fn(lazy table) worked out on this sheet, a large file or another sheet; only the result is kept in memory."""
        if isinstance(src, _LazySheet):
            return src._collect(src._doc, fn(src._lf))
        if isinstance(src, (pl.DataFrame, pl.LazyFrame)):
            return fn(src.lazy()).collect()
        return src.run(fn)

    def _ifs(self, how, pairs, target=None, fname="COUNTIF"):
        """COUNTIF(S), SUMIF(S), AVERAGEIF(S), MAXIFS and MINIFS: pairs = [(range, criterion)], target = what is added.
        Criteria may change with the row (A2, ">="&B2) and the ranges may grow with it (A$1:A1)."""
        self.has_agg = True
        pairs = [(r, self._fixed(k)) for r, k in pairs]
        if target is not None and target[0] == "range" and pairs[0][0][0] == "range" and target[1:] != pairs[0][0][1:]:
            r = pairs[0][0]                                 # SUMIF(A2:A9, …, C2): the size of the first range counts
            if r[3] and r[4] and target[3] and (target[4] or target[3]) - target[3] != r[4] - r[3] and fname in ("SUMIF", "AVERAGEIF"):
                target = target[:4] + (target[3] + r[4] - r[3],) + tuple(target[5:6]) + (target[5],)
        nodes = [r for r, _ in pairs] + ([target] if target is not None else [])
        moving = any(self._moves(n) for n in nodes)
        if not moving and not any(self._row_dep(k) for _, k in pairs):       # the same result on every row
            cond = pl.all_horizontal([self._crit(self.c(r), k, self.ty(r)).fill_null(False) for r, k in pairs])
            if how == "count":
                return self._scalar(cond.sum())
            t = self.ty(target)
            v = self.num(target, False, dates=how != "sum").filter(cond)
            r = self._sum_of(target, v) if how == "sum" else getattr(v, how)()
            if not _is_temp(t):
                r = r.fill_null(float("inf") if how == "mean" else 0)
            return self._scalar(r)
        if self.frame is None:
            raise FormulaError(f"{fname}() with a criterion from each row is not available here")
        for n in nodes:
            if not (self.colish(n) or n[0] == "sheet" and n[2][0] != "cell"):
                raise FormulaError(f"{fname}() needs ranges such as A:A or [Column]")
        sheets = {n[1].lower() for n in nodes if n[0] == "sheet"}
        if sheets and (len(sheets) > 1 or any(n[0] != "sheet" for n in nodes)):
            raise FormulaError(f"{fname}(): all the ranges must be on the same sheet")
        src, comp = self._other_sheet(nodes[0]) if sheets else (self.frame, self)
        self.needs_order = self.needs_order or moving

        def col(n):
            """(expression, type) of a range in the table it belongs to; ranges that move are cut to size later on."""
            inner = n[2] if n[0] == "sheet" else n
            name = comp.resolve(inner)
            e = pl.col(name)
            rows = self._rows(inner) if not moving else None
            return (e.slice(*rows) if rows else e), comp.schema.get(name)
        if not sheets:
            self.deps.update(self.resolve(n) for n in nodes)
        for _, k in pairs:
            self.c(k)
        keys, asked, conds, limits = [], [], [], []
        for rng, crit in pairs:
            e, t = col(rng)
            if not self._row_dep(crit):
                conds.append(self._crit(e, crit, t).fill_null(False))
                continue
            op, x = self._split_crit(crit)
            tx = self.ty(x)
            if op is None or self._has_range(x) and self._rows_in(x) or op == "=" and x is crit and self._rules_in(x, tx):
                if moving:
                    self.moving = True
                    return pl.lit(None, dtype=pl.Float64)
                return self._loop_ifs(how, pairs, target, fname, src, col)
            if op == "=":
                keys.append(_lookup_key(e, t))
                asked.append(_lookup_key(self.c(x), tx))
            else:
                ints = t is not None and t.is_integer() and self._is_int(x)
                y = _serial(e, t) if _is_temp(t) else _textnum(e) if _is_text(t) else e
                # (an empty criterion cell finds nothing; a date is compared with dates, a number with numbers)
                limits.append((repr(rng), y.cast(pl.Int64 if ints else pl.Float64, strict=False), op,
                               self.num(x, False).cast(pl.Int64 if ints else pl.Float64, strict=False)))
        if moving:
            ends = {tuple((n[2] if n[0] == "sheet" else n)[3:7]) for n in nodes}
            if len(ends) > 1:                               # ranges that do not move together
                self.moving = True
                return pl.lit(None, dtype=pl.Float64)
            r1, r2, a1, a2 = ends.pop()
            here, idx = pl.col(self.rid).cast(pl.Int64), pl.int_range(pl.len(), dtype=pl.Int64)
            if r1 and a1:
                conds.append(idx >= r1 - 1)
            elif r1:
                limits.append(("row", idx, ">=", here + (r1 - 1 - self.anchor_row)))
            if r2 and a2:
                conds.append(idx <= r2 - 1)
            elif r2:
                limits.append(("row", idx, "<=", here + (r2 - 1 - self.anchor_row)))
        up = [x for x in limits if x[2] in ("<", "<=")]
        down = [x for x in limits if x[2] in (">", ">=")]
        if len({x[0] for x in limits}) > 1 or len(up) > 1 or len(down) > 1 or (len(limits) == 2 and how in ("min", "max")):
            if moving:
                self.moving = True
                return pl.lit(None, dtype=pl.Float64)
            return self._loop_ifs(how, pairs, target, fname, src, col)
        tt = None
        sel = [(pl.concat_str(keys, separator="\x1f") if keys else pl.lit("-")).alias("k")]
        if target is not None:
            e, tt = col(target)
            dated = _is_temp(tt) and how != "sum"
            sel.append((e if dated else _serial(e, tt) if _is_temp(tt) else _textnum(e) if _is_text(tt) else
                        e.cast(pl.Float64, strict=False)).alias("v"))
        else:
            dated = False
            sel.append(pl.lit(1.0).alias("v"))
        if conds:
            sel.append(pl.all_horizontal(conds).alias("c"))
        if limits:
            sel.append(limits[0][1].alias("y"))
        by = ["k", "y"] if limits else ["k"]
        aggs = {"count": [pl.len().cast(pl.Float64).alias("n")], "sum": [pl.col("v").sum().alias("s"), pl.len().cast(pl.Int64).alias("n")],
                "mean": [pl.col("v").sum().alias("s"), pl.col("v").count().cast(pl.Int64).alias("n")] if limits and not dated
                else [pl.col("v").mean().alias("s")],
                "max": [pl.col("v").max().alias("s")], "min": [pl.col("v").min().alias("s")]}[how]

        def table(lf):
            lf = lf.select(sel)
            lf = lf.filter(pl.col("c")) if conds else lf
            lf = lf.filter(pl.col("k").is_not_null() & (pl.col("k") != ""))
            lf = lf.filter(pl.col("v").is_not_null()) if how in ("min", "max") else lf
            return (lf.filter(pl.col("y").is_not_null()) if limits else lf).group_by(by).agg(aggs)
        try:
            tbl = self._run(src, table)
        except pl.exceptions.ShapeError:
            raise FormulaError(f"{fname}(): the ranges must have the same number of rows") from None
        none = None if dated else {"count": 0.0, "sum": 0.0, "mean": float("inf"), "max": 0.0, "min": 0.0}[how]
        key = pl.concat_str(asked, separator="\x1f") if asked else pl.lit("-")
        if limits:
            if how == "mean" and dated:
                self.moving = True
                return pl.lit(None, dtype=pl.Float64)
            return self._limits_ifs(how, tbl, key, up, down, none)
        out = "n" if how == "count" else "s"
        vals = tbl[out] if dated else tbl[out].cast(pl.Float64)
        res = key.replace_strict(tbl["k"], vals, default=none, return_dtype=vals.dtype)
        if not dated:
            res = res.fill_null(none)
        return res.cast(pl.Int64) if how == "count" else res

    def _rows_in(self, node):
        """True when a part reads only some rows (A2:A9): it has another length than the sheet."""
        if isinstance(node, tuple) and node and node[0] == "range":
            return bool(node[3] or node[4])
        return any(self._rows_in(x) for x in node if isinstance(x, (list, tuple)))

    def _rules_in(self, node, t):
        """True when the criterion cells hold rules such as >100 or <>x instead of plain values."""
        if not _is_text(t) or node[0] not in ("cell", "bracket", "name", "range"):
            return False
        try:
            return bool(self._fsel(self.c(node).cast(pl.String).str.contains(r"^\s*(<>|<=|>=|<|>|=).").any().alias("r")).item())
        except Exception:  # noqa: BLE001
            return False

    def _limits_ifs(self, how, tbl, key, up, down, none):
        """Criteria such as "<="&A2, or ranges that grow (A$1:A1): running totals per key, then one search per row."""
        tbl = tbl.sort("k", "y")
        part = [c for c in ("n", "s") if c in tbl.columns]

        def totals(reverse):
            run = {"min": "cum_min", "max": "cum_max"}.get(how, "cum_sum")
            return tbl.with_columns([getattr(pl.col(c), run)(reverse=reverse).over("k") for c in part])

        def find(limit, op):
            """The total of everything op limit."""
            low = op in ("<", "<=")
            q = asked.select("i", "k", pl.col(limit).alias("y")).drop_nulls().sort("y")
            return q.join_asof(totals(not low).sort("y"), on="y", by="k", strategy="backward" if low else "forward",
                               allow_exact_matches=op in ("<=", ">="), check_sortedness=False).select("i", *part)
        ask = [pl.col(self.rid).alias("r"), key.alias("k")] + [x[3].alias(c) for c, xs in (("u", up), ("d", down)) for x in xs]
        asked = self._fsel(*ask).with_row_index("i")
        out = asked.select("i", "r")
        if up and down:                                 # between two limits: all up to the upper one minus those below
            a = find("u", up[0][2])
            b = find("d", "<" if down[0][2] == ">=" else "<=")
            got = out.join(a, on="i", how="left").join(b, on="i", how="left", suffix="_b").sort("i")
            got = got.join(asked.select("i", "u", "d"), on="i", how="left").sort("i")
            some = pl.col("n").fill_null(0) - pl.col("n_b").fill_null(0)
            ok = (pl.col("u") >= pl.col("d")) & (some > 0)
            cols = [pl.when(ok).then(some).otherwise(0).alias("n")]
            if "s" in part:
                cols.append(pl.when(ok).then((pl.col("s").fill_null(0) - pl.col("s_b").fill_null(0)).round(9)).otherwise(0).alias("s"))
            got = got.select("i", "r", *cols)
        else:
            got = out.join(find("u", up[0][2]) if up else find("d", down[0][2]), on="i", how="left").sort("i")
        if how == "count":
            val = pl.col("n").fill_null(0).cast(pl.Int64)
        elif how == "mean":
            val = pl.when(pl.col("n").fill_null(0) == 0).then(pl.lit(float("inf"))).otherwise(pl.col("s") / pl.col("n"))
        else:
            val = pl.col("s") if none is None else pl.col("s").fill_null(none)
        got = got.select("r", val.alias("v"))
        return self._by_row(got["r"], got["v"])

    def _loop_ifs(self, how, pairs, target, fname, src, col):
        """Criteria built in any other way ("*"&A2&"*"): looked at once for every DIFFERENT criterion."""
        fixed = [not self._row_dep(k) for _, k in pairs]
        cols = [col(r) for r, _ in pairs]
        sel = [e.alias(f"c{i}") for i, (e, _) in enumerate(cols)]
        if target is not None:
            e, tt = col(target)
            sel.append((e if _is_temp(tt) and how != "sum" else _serial(e, tt) if _is_temp(tt) else
                        _textnum(e) if _is_text(tt) else e.cast(pl.Float64, strict=False)).alias("v"))
        data = self._run(src, lambda lf: lf.select(sel))
        dated = target is not None and _is_temp(data.schema["v"])
        for i, (_, k) in enumerate(pairs):
            if fixed[i]:
                data = data.filter(self._crit(pl.col(f"c{i}"), k, cols[i][1]).fill_null(False))
        live = [i for i in range(len(pairs)) if not fixed[i]]
        asked = [_shown_text(self.c(pairs[i][1]), self.ty(pairs[i][1])).fill_null("\x00").alias(f"c{i}") for i in live]
        uniq = self._fsel(*asked).unique(maintain_order=True)
        if uniq.height * max(data.height, 1) > 1_000_000_000:
            raise FormulaError(f"{fname}(): too many different criteria for this size; use a plain column as criterion")
        none = None if dated else {"count": 0.0, "sum": 0.0, "mean": float("inf"), "max": 0.0, "min": 0.0}[how]
        out = []
        for vals in uniq.iter_rows():
            if "\x00" in vals:
                out.append(none)
                continue
            cond = pl.all_horizontal([self._crit(pl.col(f"c{i}"), ("str", v), cols[i][1]).fill_null(False)
                                      for i, v in zip(live, vals)])
            r = data.select(cond.sum().cast(pl.Float64) if how == "count" else getattr(pl.col("v").filter(cond), how)()).item()
            out.append(none if r is None else r)
        keys = uniq.select(pl.concat_str(uniq.columns, separator="\x1f")).to_series()
        vals = pl.Series(out, dtype=data.schema["v"] if dated else pl.Float64)
        res = pl.concat_str(asked, separator="\x1f").replace_strict(keys, vals, default=none, return_dtype=vals.dtype)
        return res.cast(pl.Int64) if how == "count" else res

    def f_COUNTIF(self, args):
        self._n(args, 2, 2, "COUNTIF")
        return self._ifs("count", [(args[0], args[1])])

    def f_SUMIF(self, args):
        self._n(args, 2, 3, "SUMIF")
        return self._ifs("sum", [(args[0], args[1])], self._sum_range(args), "SUMIF")

    def f_AVERAGEIF(self, args):
        self._n(args, 2, 3, "AVERAGEIF")
        return self._ifs("mean", [(args[0], args[1])], self._sum_range(args), "AVERAGEIF")

    def _sum_range(self, args):
        t = args[2] if len(args) == 3 and args[2][0] != "missing" else args[0]
        r = args[0]
        if t[0] == "cell" and r[0] == "range" and r[3] and r[4]:          # SUMIF(A2:A9, "x", C2)
            t = ("range", t[1], t[1], t[2], t[2] + r[4] - r[3], t[4], t[4])
        return t

    def _pairs(self, args, fname):
        if len(args) % 2 or not args:
            raise FormulaError(f"{fname}() needs range/criteria pairs")
        return [(args[i], args[i + 1]) for i in range(0, len(args), 2)]

    def f_COUNTIFS(self, args): return self._ifs("count", self._pairs(args, "COUNTIFS"), None, "COUNTIFS")

    def f_SUMIFS(self, args): return self._ifs("sum", self._pairs(args[1:], "SUMIFS"), args[0], "SUMIFS")

    def f_AVERAGEIFS(self, args): return self._ifs("mean", self._pairs(args[1:], "AVERAGEIFS"), args[0], "AVERAGEIFS")

    def f_MAXIFS(self, args): return self._ifs("max", self._pairs(args[1:], "MAXIFS"), args[0], "MAXIFS")

    def f_MINIFS(self, args): return self._ifs("min", self._pairs(args[1:], "MINIFS"), args[0], "MINIFS")

    # ---- logic
    def f_IF(self, args):
        self._n(args, 2, 3, "IF")
        yes, no = self._join_types([args[1], args[2] if len(args) == 3 else ("missing",)])
        return pl.when(self._cond(args[0])).then(yes).otherwise(no)

    def f_IFS(self, args):
        if len(args) < 2 or len(args) % 2:
            raise FormulaError("IFS() needs condition/value pairs")
        vals = self._join_types(args[1::2])
        chain = pl.when(self._cond(args[0])).then(vals[0])
        for cond, v in zip(args[2::2], vals[1:]):
            chain = chain.when(self._cond(cond)).then(v)
        return chain.otherwise(None)

    def f_AND(self, args):
        if len(args) == 1 and self.colish(args[0]):
            self.has_agg = True
            return self._scalar(self._cond(args[0], False).all())
        return pl.all_horizontal([self._cond(a) for a in args])

    def f_OR(self, args):
        if len(args) == 1 and self.colish(args[0]):
            self.has_agg = True
            return self._scalar(self._cond(args[0], False).any())
        return pl.any_horizontal([self._cond(a) for a in args])

    def f_NOT(self, args):
        self._n(args, 1, 1, "NOT")
        return ~self._cond(args[0])

    def f_XOR(self, args):
        return reduce(lambda x, y: x ^ y, [self._cond(a) for a in args])

    def f_IFERROR(self, args):
        self._n(args, 2, 2, "IFERROR")
        v, other = self._join_types(args)
        bad = self.c(args[0]).cast(pl.Float64, strict=False).is_infinite().fill_null(False) \
            if self.ty(args[0]) is None or self.ty(args[0]).is_float() or _is_text(self.ty(args[0])) else pl.lit(False)
        return pl.coalesce([pl.when(bad).then(None).otherwise(v), other])

    def f_IFNA(self, args):
        """Only for a value that was not found: a #DIV/0! stays visible."""
        self._n(args, 2, 2, "IFNA")
        return pl.coalesce(self._join_types(args))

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
                return self._fsel(arr.head(1).alias("\x00t")).schema["\x00t"] == pl.String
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
        cond = self._cond(a[1]) if a[1][0] != "func" or _ALIASES.get(a[1][1], a[1][1]) not in SPILL_FUNCS else \
            self._array(a[1]).fill_null(False)
        out = self._array(a[0]).filter(cond)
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
        """TEXTBEFORE(text, delimiter, [instance], [ignore case], [match end], [if not found]): the text before the
        delimiter (empty when not found); instance -1 is the last one."""
        return self._text_side(a, "TEXTBEFORE", True)

    def f_TEXTAFTER(self, a):
        """TEXTAFTER(text, delimiter, [instance], [ignore case], [match end], [if not found]): the text after the
        delimiter (empty when not found); instance -1 is the last one."""
        return self._text_side(a, "TEXTAFTER", False)

    def _text_side(self, a, fname, before):
        self._n(a, 2, 6, fname)

        def opt(i, default):
            return int(self._lit(a[i], fname)) if len(a) > i and a[i][0] != "missing" else default
        d, k = self._lit(a[1], fname, str), opt(2, 1)
        if not d or not k:
            raise FormulaError(f"{fname}() needs a delimiter, and an instance other than 0")
        text = self._s(a[0])
        look, d = (text.str.to_lowercase(), d.lower()) if opt(3, 0) else (text, d)
        parts = look.str.split(d)
        n = parts.list.len().cast(pl.Int64) - 1                         # how often it is there
        at = pl.lit(k, dtype=pl.Int64) if k > 0 else n + k + 1          # which one counts, from the left
        pos = parts.list.eval(pl.element().str.len_chars().cast(pl.Int64)).list.head(at.clip(0)).list.sum() + (at - 1) * len(d)
        out = text.str.slice(0, pos.clip(0)) if before else text.str.slice(pos.clip(0) + len(d))
        e = pl.when(at.is_between(1, n)).then(out)
        if opt(4, 0):                                                   # the end of the text counts as a delimiter
            e = e.when(at == n + 1).then(text if before else pl.lit(""))
        return e.otherwise(self._s(a[5]) if len(a) > 5 else pl.lit(None, dtype=pl.String))

    def f_SWITCH(self, a):
        """SWITCH(value, match1, result1, [match2, result2, …], [default])."""
        if len(a) < 3:
            raise FormulaError("SWITCH() needs a value and at least one match/result pair")
        pairs, default = a[1:], ("missing",)
        if len(pairs) % 2:
            pairs, default = pairs[:-1], pairs[-1]
        vals = self._join_types(pairs[1::2] + [default])
        e = None
        for m, r in zip(pairs[0::2], vals):
            hit = self._compare("=", a[0], m).fill_null(False)
            e = pl.when(hit).then(r) if e is None else e.when(hit).then(r)
        return e.otherwise(vals[-1])

    def f_CHOOSE(self, a):
        """CHOOSE(index, value1, value2, …): value number index."""
        if len(a) < 2:
            raise FormulaError("CHOOSE() needs an index and at least one value")
        idx = self.num(a[0]).cast(pl.Float64).floor()
        e = None
        for i, r in enumerate(self._join_types(a[1:]), 1):
            e = pl.when(idx == i).then(r) if e is None else e.when(idx == i).then(r)
        return e.otherwise(None)

    def f_RANK(self, a, mean=False):
        """RANK(value, column, [order]): 1 = the largest (order 0) or the smallest (order 1)."""
        self._n(a, 2, 3, "RANK")
        asc = bool(self._lit(a[2], "RANK")) if len(a) > 2 else False
        self.has_agg = True
        if a[0] == a[1] and a[1][0] in ("bracket", "name"):        # every value in its own column
            r = self.num(a[1], False).rank("average" if mean else "min", descending=not asc)
            return r if mean else r.cast(pl.Int64)
        ser = self._num_series(a[1]).sort()
        v = self.num(a[0], False).cast(pl.Float64)
        lo = pl.lit(ser).search_sorted(v, side="left").cast(pl.Int64)
        hi = pl.lit(ser).search_sorted(v, side="right").cast(pl.Int64)
        r = lo + 1 if asc else ser.len() - hi + 1
        if mean:
            r = r + (hi - lo - 1) / 2
        return pl.when(v.is_not_null() & (hi > lo)).then(r)           # a value that is not in the list has no rank

    def f_RANK_AVG(self, a): return self.f_RANK(a, True)

    def _series_of(self, node, fname):
        """The values of a column (this sheet or another one) as a plain Series, for INDEX / MATCH."""
        if node[0] == "sheet":
            if node[2][0] == "cell":
                return pl.select(self.c(node)).to_series()
            frame, other = self._other_sheet(node)
            ser = frame.get_column(other.resolve(node[2]))
            rows = self._rows(node[2])
            return ser.slice(*rows) if rows else ser
        if node[0] == "func" and _ALIASES.get(node[1], node[1]) in SPILL_FUNCS:
            return self._fsel(self._array(node).alias("\x00v")).get_column("\x00v") if self.frame is not None and self.deps else \
                pl.select(self._array(node)).to_series()
        if self.colish(node):
            col = self.resolve(node)
            if self.frame is None:
                raise FormulaError(f"{fname}() is not available here")
            self.deps.add(col)
            key, objs = self._frame_index_key(self.frame, "col", col)
            import lookupindex
            ser = lookupindex.cached(key, objs, lambda: self._fsel(pl.col(col)).get_column(col))
            rows = self._rows(node)
            return ser.slice(*rows) if rows else ser
        if node[0] in ("bin", "func", "neg") and self._has_range(node):       # MATCH(1, (A1:A9=D1)*(B1:B9="x"), 0)
            was, self.arr = self.arr, True
            try:
                e = self.c(node).alias("\x00v")
            finally:
                self.arr = was
            self.has_agg = True
            return (self._fsel(e) if self.frame is not None and self.deps else pl.select(e)).to_series()
        raise FormulaError(f"{fname}() needs a column like [Name] or A:A")

    def _num_series(self, node):
        """The numbers of a range (or of a calculated list), without the empty cells."""
        was, self.arr = self.arr, True
        try:
            e = self.num(node, False).cast(pl.Float64, strict=False)
        finally:
            self.arr = was
        s = pl.select(e.alias("\x00v")).to_series() if self.frame is None or not self.deps else \
            self._fsel(e.alias("\x00v")).get_column("\x00v")
        self.has_agg = True
        return s.drop_nulls().fill_nan(None).drop_nulls()

    def _listed(self, node, dates=False):
        """The numbers of a range or of a calculated list such as IF(A1:A9=D1, B1:B9)."""
        was, self.arr = self.arr, self.arr or self._has_range(node)
        try:
            return self.num(node, False, dates=dates)
        finally:
            self.arr = was

    def _at(self, ser, pos, node):
        """The values of ser at 1-based positions; node is what was looked for (one value, or another one on every row)."""
        self.has_agg = True
        if not ser.len():
            return pl.lit(None, dtype=ser.dtype)
        ok = pos.is_not_null() & (pos >= 1) & (pos <= ser.len())
        res = pl.when(ok).then(pl.lit(ser).gather(pl.when(ok).then(pos - 1).otherwise(0)))
        return res if self._row_dep(node) else res.first()

    def _found_or(self, found, hit, dtype, default):
        """hit where something was found, else the default of XLOOKUP."""
        if default is None:
            return pl.when(found).then(hit)
        other, t = self.c(default), self.ty(default)
        if default == ("str", "") and not _is_text(dtype):
            other = pl.lit(None)
        elif _is_text(t) != _is_text(dtype) and t is not None and t != pl.Null:
            hit, other = _shown_text(hit, dtype), _shown_text(other, t)
        return pl.when(found).then(hit).otherwise(other)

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
        return self._fsel(e.alias("\x00v")).get_column("\x00v")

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
            df = df.with_columns(key.alias("\x00k")).sort("\x00k", descending=desc, nulls_last=True,
                                                       maintain_order=True).drop("\x00k")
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
        if self._row_dep(a[1]):                      # LARGE(A:A, ROW()): a list from large to small
            ser = self._num_series(a[0]).sort(descending=desc)
            return self._at(ser, self.num(a[1]).cast(pl.Float64).ceil().cast(pl.Int64), a[1])
        k = math.ceil(self._lit(a[1], fname))
        if k < 1:
            raise FormulaError(f"{fname}(): k must be 1 or more")
        self.has_agg = True
        return self._scalar(self._listed(a[0], dates=True).drop_nulls().sort(descending=desc).slice(k - 1, 1).first())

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
        return self._scalar(self._listed(a[0]).quantile(q, "linear"))

    def f_QUARTILE(self, a):
        self._n(a, 2, 2, "QUARTILE")
        q = int(self._lit(a[1], "QUARTILE"))
        if not 0 <= q <= 4:
            raise FormulaError("QUARTILE(): quart must be 0 to 4")
        self.has_agg = True
        return self._scalar(self._listed(a[0]).quantile(q / 4, "linear"))

    def _exc(self, a, fname, q):
        """PERCENTILE.EXC / QUARTILE.EXC: between the k-th values, k = q*(n+1)."""
        s = self._num_series(a[0]).sort()
        p = q * (s.len() + 1) - 1
        if p < 0 or p > s.len() - 1:
            return pl.lit(None, dtype=pl.Float64)                     # #NUM! in Excel
        i = int(p)
        return pl.lit(s[i] + (p - i) * (s[min(i + 1, s.len() - 1)] - s[i]))

    def f_PERCENTILE_EXC(self, a):
        self._n(a, 2, 2, "PERCENTILE.EXC")
        return self._exc(a, "PERCENTILE.EXC", float(self._lit(a[1], "PERCENTILE.EXC")))

    def f_QUARTILE_EXC(self, a):
        self._n(a, 2, 2, "QUARTILE.EXC")
        return self._exc(a, "QUARTILE.EXC", int(self._lit(a[1], "QUARTILE.EXC")) / 4)

    def f_SUBTOTAL(self, a):
        """SUBTOTAL(9, range): 1 AVERAGE, 2 COUNT, 3 COUNTA, 4 MAX, 5 MIN, 6 PRODUCT, 7/8 STDEV, 9 SUM, 10/11 VAR (+100 = same)."""
        if len(a) < 2:
            raise FormulaError("SUBTOTAL(function_num, range)")
        n = int(self._lit(a[0], "SUBTOTAL")) % 100
        names = {1: "AVERAGE", 2: "COUNT", 3: "COUNTA", 4: "MAX", 5: "MIN", 6: "PRODUCT", 7: "STDEV", 9: "SUM", 10: "VAR"}
        if n in (8, 11):
            return self.f_STDEV_P(a[1:]) if n == 8 else self.f_VAR_P(a[1:])
        if n not in names:
            raise FormulaError("SUBTOTAL: function number must be 1-11 or 101-111")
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
        self._n(args, 1, 1, "ISNUMBER")
        e, t = self.c(args[0]), self.ty(args[0])
        if t == pl.Boolean:
            return e.is_null() & e.is_not_null()
        if t is not None and t.is_float():
            return e.is_finite().fill_null(False)                       # (#DIV/0! is no number)
        return (_textnum(e) if t is None or _is_text(t) else e).is_not_null()

    def f_ISTEXT(self, args):
        self._n(args, 1, 1, "ISTEXT")
        e, t = self.c(args[0]), self.ty(args[0])
        if t is not None and not _is_text(t):
            return e.is_null() & e.is_not_null()
        return e.is_not_null() & (e.cast(pl.String) != "") & _textnum(e).is_null()

    def f_NA(self, args):
        return pl.lit(None)

    # ---- math
    def _one(self, args, fname):
        self._n(args, 1, 1, fname)
        return self.num(args[0])

    @staticmethod
    def _digits(e, d, how):
        """Rounds the decimal number you see: 1.005 is stored as 1.00499999999999989, but Excel makes it 1.01."""
        f = 10.0 ** abs(d)
        size = e.abs()
        x = (size * f if d >= 0 else size / f).round_sig_figs(15)
        x = {"near": lambda: x.round(0, mode="half_away_from_zero"), "up": x.ceil, "down": x.floor}[how]()
        out = e.sign() * (Compiler._div(x, pl.lit(f)) if d >= 0 else x * f) + 0.0
        return pl.when(size * f < 1e15).then(out).otherwise(e) if d >= 0 else out

    def _rounded(self, args, fname, how):
        self._n(args, 1, 2, fname)
        d = int(self._lit(args[1], fname)) if len(args) == 2 and args[1][0] != "missing" else 0
        e = self.num(args[0])
        ints = self._is_int(args[0])
        if ints and d >= 0:
            return e
        r = self._digits(e.cast(pl.Float64, strict=False), d, how)
        return r.cast(pl.Int64, strict=False) if ints and self._bound(args[0]) < 2 ** 53 else r

    def f_ABS(self, a): return self._one(a, "ABS").abs()
    def f_SQRT(self, a): return self._one(a, "SQRT").sqrt()
    def f_EXP(self, a): return self._one(a, "EXP").exp()
    def f_LN(self, a): return self._one(a, "LN").log()
    def f_LOG10(self, a): return self._one(a, "LOG10").log10()
    def f_SIGN(self, a): return self._one(a, "SIGN").sign()
    def f_INT(self, a):
        if a and _is_temp(self.ty(a[0])) and not _is_clock(self.ty(a[0])):
            return self.c(a[0]).cast(pl.Date)                    # the day of a date with a time
        return self._one(a, "INT").floor()
    def f_PI(self, a): return pl.lit(math.pi)

    def f_TRUNC(self, a): return self._rounded(a, "TRUNC", "down")

    def f_LOG(self, args):
        self._n(args, 1, 2, "LOG")
        base = float(self._lit(args[1], "LOG")) if len(args) == 2 else 10.0
        return self.num(args[0]).log(base)

    def f_POWER(self, args):
        self._n(args, 2, 2, "POWER")
        return self._bin("^", args[0], args[1])

    def f_MOD(self, args):
        self._n(args, 2, 2, "MOD")
        n, d = self.num(args[0]), self.num(args[1])
        if args[1][0] == "num" and args[1][1]:
            return n % d
        return pl.when(d == 0).then(pl.lit(float("inf"))).otherwise(n % pl.when(d != 0).then(d))

    def _multiple(self, args, fname, how):
        """CEILING, FLOOR and MROUND: whole multiples of a number."""
        self._n(args, 1, 2, fname)
        e, step = self.num(args[0]), self.num(args[1]) if len(args) == 2 else self._const_expr(1)
        q = (e / step).round_sig_figs(15)
        q = {"up": q.ceil, "down": q.floor, "near": lambda: q.round(0, mode="half_away_from_zero")}[how]()
        r = (q * step).round_sig_figs(15) + 0.0
        if self._is_int(args[0]) and (len(args) == 1 or self._is_int(args[1])):
            r = r.cast(pl.Int64, strict=False)
        return pl.when(step == 0).then(pl.lit(float("inf") if how == "down" else 0)).otherwise(r)

    def f_ROUND(self, args): return self._rounded(args, "ROUND", "near")

    def f_ROUNDUP(self, a): return self._rounded(a, "ROUNDUP", "up")
    def f_ROUNDDOWN(self, a): return self._rounded(a, "ROUNDDOWN", "down")

    def f_CEILING(self, args): return self._multiple(args, "CEILING", "up")

    def f_FLOOR(self, args): return self._multiple(args, "FLOOR", "down")

    # ---- text
    def _s(self, node):
        return _shown_text(self.c(node), self.ty(node))

    def _whole_num(self, node):
        """A number of characters or a position (2.9 is 2)."""
        return self.num(node).cast(pl.Float64).floor().cast(pl.Int64, strict=False)

    def f_LEN(self, a): self._n(a, 1, 1, "LEN"); return self._s(a[0]).fill_null("").str.len_chars()
    def f_UPPER(self, a): self._n(a, 1, 1, "UPPER"); return self._s(a[0]).str.to_uppercase()
    def f_LOWER(self, a): self._n(a, 1, 1, "LOWER"); return self._s(a[0]).str.to_lowercase()
    def f_PROPER(self, a): self._n(a, 1, 1, "PROPER"); return self._s(a[0]).str.to_titlecase()

    def f_TRIM(self, a):
        self._n(a, 1, 1, "TRIM")
        return self._s(a[0]).str.strip_chars(" ").str.replace_all(" {2,}", " ")       # (line breaks and tabs stay)

    def f_LEFT(self, a):
        self._n(a, 1, 2, "LEFT")
        n = self._whole_num(a[1]) if len(a) == 2 else self._const_expr(1)
        return pl.when(n >= 0).then(self._s(a[0]).str.head(n))

    def f_RIGHT(self, a):
        self._n(a, 1, 2, "RIGHT")
        n = self._whole_num(a[1]) if len(a) == 2 else self._const_expr(1)
        return pl.when(n >= 0).then(self._s(a[0]).str.tail(n))

    def f_MID(self, a):
        self._n(a, 3, 3, "MID")
        st, n = self._whole_num(a[1]), self._whole_num(a[2])
        return pl.when((st >= 1) & (n >= 0)).then(self._s(a[0]).str.slice(st - 1, n.clip(0)))

    def f_CONCATENATE(self, a):
        if self._joins_column("CONCAT", a):
            return self._join_column(a, "", True)
        return pl.concat_str([self.shown(x, self.c(x)) for x in self._split_block(a)])

    f_CONCAT = f_CONCATENATE

    def _joins_column(self, name, args):
        """TEXTJOIN(", ", TRUE, A:A): the texts of a whole range in one cell (not those of the row)."""
        items = self._split_block(args[2:] if name == "TEXTJOIN" else args)
        return any(x[0] == "range" or x[0] == "sheet" and x[2][0] != "cell" for x in items) or \
            name == "TEXTJOIN" and len(items) == 1 and self.colish(items[0])

    def _join_column(self, args, sep, skip):
        texts = []
        was, self.arr = self.arr, True
        try:
            for a in args:
                cols = [self._series_of(x, "TEXTJOIN") if self.colish(x) or x[0] == "sheet" else
                        pl.select(self.c(x)).to_series() for x in self._split_block([a])]
                cols = [pl.select(_shown_text(pl.lit(s), s.dtype)).to_series().fill_null("") for s in cols]
                if len(cols) > 1 and len({s.len() for s in cols}) == 1:          # a block is read row by row
                    texts += [v for row in zip(*[s.to_list() for s in cols]) for v in row]
                else:
                    texts += [v for s in cols for v in s.to_list()]
        finally:
            self.arr = was
        self.has_agg = True
        if skip:
            texts = [t for t in texts if t != ""]
        if sum(map(len, texts)) + len(sep) * len(texts) > 5_000_000:
            raise FormulaError("The joined text would be longer than 5,000,000 characters")
        return pl.lit(sep.join(texts), dtype=pl.String)

    def f_TEXTJOIN(self, a):
        if len(a) < 3:
            raise FormulaError("TEXTJOIN(delimiter, ignore_empty, text1, ...)")
        sep = self._lit(a[0], "TEXTJOIN", str)
        skip = not (a[1][0] in ("bool", "num") and not a[1][1])
        if self._joins_column("TEXTJOIN", a):
            return self._join_column(a[2:], sep, skip)
        parts = [self.shown(x, self.c(x)) for x in self._split_block(a[2:])]
        if not skip:
            return pl.concat_str(parts, separator=sep)
        return pl.concat_str([pl.when(p_ == "").then(None).otherwise(p_) for p_ in parts], separator=sep,
                             ignore_nulls=True)

    def f_SUBSTITUTE(self, a):
        """SUBSTITUTE(text, old, new, [instance]): all of them, or only the 1st, 2nd …"""
        self._n(a, 3, 4, "SUBSTITUTE")
        text, old, new = self._s(a[0]), self._s(a[1]).fill_null(""), self._s(a[2]).fill_null("")
        if len(a) == 4 and a[3][0] != "missing":
            k = int(self._lit(a[3], "SUBSTITUTE"))
            if k < 1:
                raise FormulaError("SUBSTITUTE(): the instance must be 1 or more")
            parts = text.str.split(old)
            res = pl.when(parts.list.len() > k).then(pl.concat_str([
                parts.list.slice(0, k).list.join(old), new, parts.list.slice(k).list.join(old)])).otherwise(text)
        else:
            res = text.str.replace_all(old, new, literal=True)
        return res if a[1][0] == "str" and a[1][1] else pl.when(old == "").then(text).otherwise(res)

    def _find(self, a, fname, fold):
        self._n(a, 2, 3, fname)
        what, text = self._s(a[0]).fill_null(""), self._s(a[1]).fill_null("")
        start = self._whole_num(a[2]) if len(a) == 3 and a[2][0] != "missing" else None
        t = text if start is None else \
            pl.when((start >= 1) & (start <= text.str.len_chars().cast(pl.Int64) + 1)).then(text.str.slice(start.clip(1) - 1))
        if fold and a[0][0] == "str" and any(ch in a[0][1] for ch in "*?~"):
            pos = t.str.extract("(?is)^(.*?)" + _wild_rx(a[0][1], False), 1).str.len_chars()
        elif fold:
            pos = t.str.to_lowercase().str.find(what.str.to_lowercase(), literal=True)
        else:
            pos = t.str.find(what, literal=True)
        pos = pos.cast(pl.Int64) + 1
        return pos if start is None else pos + start - 1

    def f_FIND(self, a): return self._find(a, "FIND", False)

    def f_SEARCH(self, a): return self._find(a, "SEARCH", True)

    def f_CONTAINS(self, a):
        self._n(a, 2, 2, "CONTAINS")
        return self._s(a[0]).str.to_lowercase().str.contains(self._s(a[1]).str.to_lowercase(), literal=True)

    def f_STARTSWITH(self, a):
        self._n(a, 2, 2, "STARTSWITH")
        return self._s(a[0]).str.starts_with(self._s(a[1]))

    def f_ENDSWITH(self, a):
        self._n(a, 2, 2, "ENDSWITH")
        return self._s(a[0]).str.ends_with(self._s(a[1]))

    def f_EXACT(self, a):
        self._n(a, 2, 2, "EXACT")
        return self._s(a[0]).fill_null("") == self._s(a[1]).fill_null("")

    def f_VALUE(self, a):
        """VALUE(text): 1234.5  1,234.5  12%  $5 (and a date as its number of days)."""
        self._n(a, 1, 1, "VALUE")
        if not _is_text(self.ty(a[0])):
            return self.num(a[0])
        e = self.c(a[0])
        v = _textnum(e)
        clock = e.cast(pl.String).str.strip_chars().str.extract_groups(r"^(\d{1,4}):(\d{2})(?::(\d{2}))?$")
        h, m, s = (clock.struct.field(k).cast(pl.Float64) for k in "123")
        return pl.coalesce([v, (h * 3600 + m * 60 + s.fill_null(0.0)) / pl.lit(86400.0),
                            _serial(self._as_date(a[0]), pl.Datetime)])

    def f_TEXT(self, a):
        """TEXT(value, format): Excel number and date formats ("0.00", "#,##0", "0%", "dd/mm/yyyy", "hh:mm AM/PM")."""
        self._n(a, 2, 2, "TEXT")
        import numfmt
        fmt = self._lit(a[1], "TEXT", str)
        t = self.ty(a[0])
        e = self.c(a[0])
        if _is_text(t) and numfmt._is_date_fmt(numfmt._split_sections(fmt)[0]):
            e = self._as_date(a[0])
        elif _is_clock(t):
            e = _serial(e, t)

        def batch(ser):
            u = ser.unique()
            out = pl.Series([numfmt.format_value(v, fmt) for v in u.to_list()], dtype=pl.String)
            return ser.replace_strict(u, out, default=None, return_dtype=pl.String)
        return e.map_batches(batch, return_dtype=pl.String, is_elementwise=True)

    # ---- dates
    def _as_date(self, node):
        """A date from a date column, a text (2024-01-31, 31/01/2024 …) or one of Excel's day numbers."""
        e, t = self.c(node), self.ty(node)
        if _is_text(t):
            if not self._row_dep(node):
                return text_to_datetime(e)
            self.has_agg = True                         # the whole column tells whether the month comes first
            return text_to_datetime(e, self._scalar(month_first(e)))
        if t is not None and t.is_numeric():
            if self._is_int(node):
                return (self.num(node, False) - 25569).cast(pl.Int32, strict=False).cast(pl.Date)
            ms = (self.num(node, False) * 86_400_000).round(0).cast(pl.Int64, strict=False)
            return pl.lit(_EPOCH, dtype=pl.Datetime("ms")) + ms.cast(pl.Duration("ms"))
        if t == pl.Time:
            return pl.lit(_EPOCH, dtype=pl.Datetime("us")) + e.cast(pl.Duration("ns")).cast(pl.Duration("us"))
        if t == pl.Boolean:
            return (e.cast(pl.Int32) - 25569).cast(pl.Date)
        return e.cast(pl.Date) if t == pl.Null else e

    def _seconds(self, node):
        """The time of day in seconds (of a date with a time, a time, a text such as 08:30 or a day number)."""
        e, t = self.c(node), self.ty(node)
        if t == pl.Time:
            return e.cast(pl.Int64) // 1_000_000_000
        if t == pl.Duration:
            return e.dt.total_seconds() % 86400
        if t is not None and t.is_numeric():
            x = self.num(node).cast(pl.Float64)
            return ((x - x.floor()) * 86400).round(0).cast(pl.Int64) % 86400
        d = self._as_date(node).cast(pl.Datetime("us"))
        r = d.dt.hour().cast(pl.Int64) * 3600 + d.dt.minute().cast(pl.Int64) * 60 + d.dt.second().cast(pl.Int64)
        if _is_text(t):
            s = e.cast(pl.String).str.strip_chars()
            r = pl.coalesce([r] + [s.str.to_time(f, strict=False).cast(pl.Int64) // 1_000_000_000 for f in ("%H:%M:%S", "%H:%M")])
        return r

    def f_TODAY(self, a): return pl.lit(_dt.date.today())
    def f_NOW(self, a): return pl.lit(_dt.datetime.now())
    def f_YEAR(self, a): return self._as_date(a[0]).dt.year()
    def f_MONTH(self, a): return self._as_date(a[0]).dt.month()
    def f_DAY(self, a): return self._as_date(a[0]).dt.day()
    def f_HOUR(self, a): return self._seconds(a[0]) // 3600
    def f_MINUTE(self, a): return self._seconds(a[0]) // 60 % 60
    def f_SECOND(self, a): return self._seconds(a[0]) % 60
    def f_QUARTER(self, a): return self._as_date(a[0]).dt.quarter()
    def f_WEEKNUM(self, a):
        """WEEKNUM(date, [type]): 1 = weeks start on Sunday (Excel's default), 2 = on Monday, 21 = ISO week."""
        self._n(a, 1, 2, "WEEKNUM")
        k = int(self._lit(a[1], "WEEKNUM")) if len(a) == 2 else 1
        d = self._as_date(a[0])
        if k == 21:
            return d.dt.week()
        first = {1: 7, 2: 1, 11: 1, 12: 2, 13: 3, 14: 4, 15: 5, 16: 6, 17: 7}.get(k)
        if first is None:
            raise FormulaError("WEEKNUM(): the type must be 1, 2, 11 to 17 or 21")
        before = (d.dt.truncate("1y").dt.weekday().cast(pl.Int64) - first) % 7     # days of week 1 in the old year
        return (d.dt.ordinal_day().cast(pl.Int64) - 1 + before) // 7 + 1

    def f_WEEKDAY(self, a):
        """WEEKDAY(date, [type]): 1 = Sunday is 1 (Excel's default), 2 = Monday is 1, 3 = Monday is 0, 11 to 17."""
        self._n(a, 1, 2, "WEEKDAY")
        k = int(self._lit(a[1], "WEEKDAY")) if len(a) == 2 else 1
        wd = self._as_date(a[0]).dt.weekday().cast(pl.Int64)
        if k == 3:
            return wd - 1
        first = {1: 7, 2: 1, 11: 1, 12: 2, 13: 3, 14: 4, 15: 5, 16: 6, 17: 7}.get(k)
        if first is None:
            raise FormulaError("WEEKDAY(): the type must be 1, 2, 3 or 11 to 17")
        return (wd - first) % 7 + 1

    def f_DATE(self, a):
        """DATE(year, month, day): month 13 is January of the next year, day 0 the last day of the month before."""
        self._n(a, 3, 3, "DATE")
        y, m, d = (self.num(x).cast(pl.Float64).floor().cast(pl.Int64, strict=False) for x in a)
        y = pl.when(y.is_between(0, 1899)).then(y + 1900).otherwise(y) + (m - 1) // 12
        y = pl.when(y.is_between(1, 9999)).then(y).cast(pl.Int32)
        return pl.date(y, (m - 1) % 12 + 1, 1) + pl.duration(days=d - 1)

    def f_DATEVALUE(self, a):
        return self._as_date(a[0]).cast(pl.Date)

    def f_DAYS(self, a):
        self._n(a, 2, 2, "DAYS")
        return (self._as_date(a[0]).cast(pl.Date) - self._as_date(a[1]).cast(pl.Date)).dt.total_days()

    def f_DATEDIF(self, a):
        """DATEDIF(start, end, unit): whole days "D", months "M", years "Y"; "YM" months without the years, "MD" days
        without the months, "YD" days without the years."""
        self._n(a, 3, 3, "DATEDIF")
        s, e = self._as_date(a[0]).cast(pl.Date), self._as_date(a[1]).cast(pl.Date)
        unit = self._lit(a[2], "DATEDIF", str).upper()

        def part(x, what):
            return getattr(x.dt, what)().cast(pl.Int64)
        months = (part(e, "year") - part(s, "year")) * 12 + part(e, "month") - part(s, "month") \
            - (part(e, "day") < part(s, "day")).cast(pl.Int64)

        def md():                                       # like Excel: the rest of the month before the end date + its day
            d = part(e, "day") - part(s, "day")
            last = (e.dt.month_start() - pl.duration(days=1)).dt.day().cast(pl.Int64)
            return pl.when(d < 0).then(pl.max_horizontal(d + last, pl.lit(0))).otherwise(d)

        def yd():                                       # like Excel: both dates in the year of the start
            late = (part(e, "month") * 100 + part(e, "day")) < (part(s, "month") * 100 + part(s, "day"))
            y = part(s, "year") + late.cast(pl.Int64)
            days = (pl.date(y, part(e, "month"), 1) + pl.duration(days=part(e, "day") - 1) - s).dt.total_days()

            def feb(v):
                return ((v % 4 == 0) & ((v % 100 != 0) | (v % 400 == 0))).cast(pl.Int64)
            # … but the days before a day in March are counted in the year of the end
            return days + pl.when((part(e, "month") == 3) & (part(e, "day") < part(s, "day"))) \
                .then(feb(part(e, "year")) - feb(y)).otherwise(0)
        units = {"D": lambda: (e - s).dt.total_days(), "M": lambda: months, "Y": lambda: months // 12,
                 "YM": lambda: months % 12, "MD": md, "YD": yd}
        if unit not in units:
            raise FormulaError('DATEDIF unit must be "D", "M", "Y", "YM", "MD" or "YD"')
        return units[unit]()

    def _months_on(self, a, fname):
        self._n(a, 2, 2, fname)
        d = self._as_date(a[0]).cast(pl.Date)
        if not self._row_dep(a[1]):
            return d.dt.offset_by(f"{int(self._lit(a[1], fname))}mo")
        n = self.num(a[1]).cast(pl.Float64)
        n = (n.sign() * n.abs().floor()).cast(pl.Int64, strict=False)
        return d.dt.offset_by(pl.concat_str([n.cast(pl.String), pl.lit("mo")]))

    def f_EDATE(self, a): return self._months_on(a, "EDATE")

    def f_EOMONTH(self, a): return self._months_on(a, "EOMONTH").dt.month_end()

    # ---- misc / lookup
    def f_ROW(self, a):
        """ROW() of the formula's cell, ROW(A5) of a cell."""
        self._n(a, 0, 1, "ROW")
        here = pl.col(self.rid).cast(pl.Int64) + 1
        if not a:
            return here
        n = a[0]
        r, fixed = (n[2], n[4]) if n[0] == "cell" else (n[3] or 1, n[5] or not n[3]) if n[0] == "range" else (None, None)
        if r is None:
            raise FormulaError("ROW(reference)")
        return pl.lit(r, dtype=pl.Int64) if fixed or self.anchor_row is None else here + (r - 1 - self.anchor_row)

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

    def _lookup(self, value_node, key_col, ret_col, default_node=None, frame=None, schema=None):
        frame, schema = (frame, schema) if frame is not None else (self.frame, self.schema)
        if frame is None:
            raise FormulaError("Lookup not available here")
        if frame is self.frame:
            self.deps.update({key_col, ret_col})
        import lookupindex

        def build():
            return frame.select(_lookup_key(pl.col(key_col), schema.get(key_col)).alias("k"), pl.col(ret_col).alias("v")) \
                .drop_nulls("k").unique(subset="k", keep="first", maintain_order=True)
        key, objs = self._frame_index_key(frame, "map", key_col, ret_col)
        table = lookupindex.cached(key, objs, build)
        val = _lookup_key(self.c(value_node), self.ty(value_node))
        if self.few_rows and table.height > 1000:
            # a few cells: binary search in the sorted index (no hash table of the whole column per evaluation)
            srt = lookupindex.cached(None if key is None else key + ("sorted",), objs, lambda: table.sort("k"))
            n = srt.height
            ks, vs = pl.lit(srt["k"]), pl.lit(srt["v"])
            pos = ks.search_sorted(val).cast(pl.Int64).clip(0, n - 1)
            found = val.is_not_null() & (ks.gather(pos) == val)
            return self._found_or(found, vs.gather(pos), srt["v"].dtype, default_node)
        res = val.replace_strict(table["k"], table["v"], default=None, return_dtype=table["v"].dtype)
        if default_node is None:
            return res
        # (only for keys that are really missing, not for empty results)
        return self._found_or(val.is_in(table["k"].implode()).fill_null(False), res, table["v"].dtype, default_node)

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
            e = pl.lit(ser)
            return pl.select((_serial(e, ser.dtype) if ser.dtype.is_temporal() else e).cast(pl.Float64)).to_series(), True
        return ser.cast(pl.String).str.strip_chars().str.to_lowercase(), False

    def _key_expr(self, node, numeric):
        if numeric:
            return self.num(node, node[0] != "cell").cast(pl.Float64, strict=False)
        return _shown_text(self.c(node), self.ty(node)).str.strip_chars().str.to_lowercase()

    def _exact_pos(self, vnode, ser, last=False, wild=True):
        text = vnode[0] == "str" or vnode[0] == "bin" and vnode[1] == "&" or vnode[0] == "cell" and _is_text(self.ty(vnode))
        if wild and text and (vnode[0] == "cell" or _has_wild(vnode)):       # MATCH and VLOOKUP know * and ?
            v = self._one_text(vnode)
            if v is None and self._row_dep(vnode) and self.row is None and _has_wild(vnode):
                self.moving = self.needs_order = True
            if v is not None and any(ch in v for ch in "*?~"):
                return self._wild_pos(vnode, ser)
        tbl = self._series_index(ser, ("exact", last), lambda: pl.DataFrame({"k": ser}).select(
            _lookup_key(pl.col("k"), ser.dtype).alias("k")).with_row_index("p").drop_nulls("k")
            .unique(subset="k", keep="last" if last else "first"))
        self.has_agg = True
        return _lookup_key(self.c(vnode), self.ty(vnode)).replace_strict(tbl["k"], (tbl["p"] + 1).cast(pl.Int64), default=None,
                                                                         return_dtype=pl.Int64)

    def _approx_pos(self, vnode, ser, larger=False):
        """Position of the largest value <= v (or the smallest >= v when larger), like Excel's approximate match."""
        keys, numeric = self._key_series(ser)
        # (of equal values Excel's approximate match finds the last one, "or the next larger" the first one)
        df = self._series_index(ser, ("approx", larger), lambda: pl.DataFrame({"k": keys}).with_row_index("p")
                                .drop_nulls("k").unique(subset="k", keep="first" if larger else "last", maintain_order=True)
                                .sort("k", maintain_order=True))
        n = df.height
        self.has_agg = True
        if n == 0:
            return pl.lit(None, dtype=pl.Int64)
        v = self._key_expr(vnode, numeric)
        ks, ps = pl.lit(df["k"]), pl.lit(df["p"].cast(pl.Int64))
        if larger:
            i = ks.search_sorted(v, side="left").cast(pl.Int64)
            return pl.when(v.is_not_null() & (i < n)).then(ps.gather(i.clip(0, n - 1)) + 1).otherwise(None)
        i = ks.search_sorted(v, side="right").cast(pl.Int64) - 1
        return pl.when(v.is_not_null() & (i >= 0)).then(ps.gather(i.clip(0, n - 1)) + 1).otherwise(None)

    def _xmatch_pos(self, vnode, ser, match_mode=0, search_mode=1):
        if match_mode == 0:
            return self._exact_pos(vnode, ser, last=search_mode == -1, wild=False)
        if match_mode in (-1, 1):
            exact = self._exact_pos(vnode, ser, last=search_mode == -1, wild=False)
            near = self._approx_pos(vnode, ser, larger=match_mode == 1)
            return pl.coalesce([exact, near])
        if match_mode == 2:                       # wildcards * ? ~
            return self._wild_pos(vnode, ser)
        raise FormulaError("match_mode must be 0, 1, -1 or 2")

    def _wild_pos(self, vnode, ser):
        self.has_agg = True
        val = self._one_text(vnode)
        if val is None:
            if self._row_dep(vnode) and self.row is None:
                self.moving = self.needs_order = True       # another pattern on every row: cell by cell
            return pl.lit(None, dtype=pl.Int64)
        hit = pl.select(_shown_text(pl.lit(ser), ser.dtype).str.contains(_wild_rx(val))).to_series().arg_true()
        return pl.lit(int(hit[0]) + 1 if hit.len() else None, dtype=pl.Int64)

    def _one_text(self, node):
        """The value looked for as text when it is known now (the same on every row, or the one row being calculated)."""
        if self._row_dep(node):
            if self.row is None or not self._only_cells(node):
                return None
            was, self.arr = self.arr, True
            try:
                v = pl.select(_shown_text(self.c(node), self.ty(node))).item()
            finally:
                self.arr = was
            return v
        if node[0] == "str":
            return node[1]
        s = pl.Series([self._const(node)], strict=False)
        return pl.select(_shown_text(pl.lit(s), s.dtype)).item()

    def _only_cells(self, node):
        if isinstance(node, tuple) and node and node[0] in ("bracket", "name", "range", "sheet"):
            return False
        return all(self._only_cells(x) for x in node if isinstance(x, (list, tuple)))

    def _fixed(self, node):
        """A criterion made of cells, for a formula in ONE cell: simply its value now (it may hold a rule such as >5)."""
        if self.row is None or not self._row_dep(node) or not self._only_cells(node):
            return node
        was, self.arr = self.arr, True
        try:
            return ("val", pl.select(self.c(node)).item())
        finally:
            self.arr = was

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
        return self._at(res, self._approx_pos(a[0], ser), a[0])

    @staticmethod
    def _whole(node):
        """A whole column: [Name], A:A, Sales![Price] (not A2:A9 or one cell)."""
        n = node[2] if node[0] == "sheet" else node
        return n[0] in ("bracket", "name") or n[0] == "range" and not (n[3] or n[4])

    def f_XLOOKUP(self, a):
        """XLOOKUP(value, lookup, return, [if_not_found], [match_mode], [search_mode])."""
        self._n(a, 3, 6, "XLOOKUP")
        mm = self._num_arg(a[4] if len(a) > 4 else None, 0)
        sm = self._num_arg(a[5] if len(a) > 5 else None, 1)
        nf = a[3] if len(a) > 3 and a[3][0] != "missing" else None
        if mm == 0 and sm == 1 and self._whole(a[1]) and self._whole(a[2]):
            if a[1][0] == "sheet" and a[2][0] == "sheet" and a[1][1].lower() == a[2][1].lower():
                frame, other = self._other_sheet(a[1])
                return self._lookup(a[0], other.resolve(a[1][2]), other.resolve(a[2][2]), nf, frame=frame, schema=other.schema)
            if a[1][0] != "sheet" and a[2][0] != "sheet" and self.frame is not None:
                return self._lookup(a[0], self.resolve(a[1]), self.resolve(a[2]), nf)
        ser = self._series_of(a[1], "XLOOKUP")
        ret = self._series_of(a[2], "XLOOKUP")
        pos = self._xmatch_pos(a[0], ser, mm, sm)
        if not self._row_dep(a[0]):
            pos = pos.first()
        if ret.len() == 0:
            return pl.lit(None)
        return self._found_or(pos.is_not_null(), self._at(ret, pos, a[0]), ret.dtype, nf)

    def f_VLOOKUP(self, a):
        """VLOOKUP(value, table, col_index, [range_lookup]): exact with FALSE; approximate on sorted numbers otherwise."""
        self._n(a, 3, 4, "VLOOKUP")
        cols = self._col_nodes(a[1])
        idx = int(self._lit(a[2], "VLOOKUP"))
        if not 1 <= idx <= len(cols):
            raise FormulaError("VLOOKUP column index is outside the range")
        exact = len(a) > 3 and (a[3][0] == "missing" or a[3][0] in ("bool", "num") and not a[3][1])
        wild = _has_wild(a[0]) if a[0][0] in ("str", "bin") else a[0][0] == "cell" and "*" in str(self._one_text(a[0]) or "")
        if self._whole(cols[0]) and not wild:
            sheet = cols[0][0] == "sheet"
            frame, comp = self._other_sheet(cols[0]) if sheet else (self.frame, self)
            name = [comp.resolve(c[2] if sheet else c) for c in (cols[0], cols[idx - 1])]
            t = comp.schema.get(name[0])
            if exact or t is None or not (t.is_numeric() or t.is_temporal()):
                return self._lookup(a[0], *name, frame=frame if sheet else None, schema=comp.schema if sheet else None)
        if not self.colish(cols[0]) and cols[0][0] != "sheet":
            raise FormulaError("VLOOKUP needs a range like A:D as 2nd argument")
        keys = self._series_of(cols[0], "VLOOKUP")
        exact = exact or not (keys.dtype.is_numeric() or keys.dtype.is_temporal())
        pos = self._exact_pos(a[0], keys) if exact else self._approx_pos(a[0], keys)
        return self._at(self._series_of(cols[idx - 1], "VLOOKUP"), pos, a[0])

    def f_HLOOKUP(self, a):
        """HLOOKUP(value, table, row_index, [range_lookup]): the table is read across (first row = keys)."""
        self._n(a, 3, 4, "HLOOKUP")
        grid = self._grid_of(a[1], "HLOOKUP")
        r = int(self._lit(a[2], "HLOOKUP"))
        if not grid or not 1 <= r <= len(grid[0]):
            raise FormulaError("HLOOKUP row index is outside the range")
        keys = pl.Series([col[0] for col in grid], strict=False)
        res = pl.Series([col[r - 1] for col in grid], strict=False)
        exact = len(a) > 3 and (a[3][0] == "missing" or a[3][0] in ("bool", "num") and not a[3][1])
        return self._at(res, self._exact_pos(a[0], keys) if exact else self._approx_pos(a[0], keys), a[0])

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
        return self._at(self._series_of(node, "INDEX"), self.num(a[1]).cast(pl.Int64, strict=False), a[1])

    def f_ROWS(self, a):
        self._n(a, 1, 1, "ROWS")
        n = a[0][2] if a[0][0] == "sheet" else a[0]
        if n[0] == "range" and n[3] and n[4]:
            size = pl.lit(n[4] - n[3], dtype=pl.Int64)
            if self._moves(a[0]) and bool(n[5]) != bool(n[6]):               # ROWS(A$1:A1): 1, 2, 3 … filled down
                move = pl.col(self.rid).cast(pl.Int64) - self.anchor_row
                size = size + move if n[5] else size - move
            return size.abs() + 1
        if n[0] == "cell":
            return pl.lit(1, dtype=pl.Int64)
        return pl.lit(self._series_of(self._col_nodes(a[0])[0], "ROWS").len(), dtype=pl.Int64)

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
        return e.is_null() | self.f_ISERR(a)

    def f_ISERR(self, a):
        self._n(a, 1, 1, "ISERR")
        t = self.ty(a[0])
        if t is not None and not t.is_float() and not _is_text(t):
            return self.c(a[0]).is_null() & self.c(a[0]).is_not_null()
        return self.c(a[0]).cast(pl.Float64, strict=False).is_infinite().fill_null(False)

    def f_ISEVEN(self, a): return self._one(a, "ISEVEN").cast(pl.Float64).abs().floor() % 2 == 0
    def f_ISODD(self, a): return self._one(a, "ISODD").cast(pl.Float64).abs().floor() % 2 == 1

    def f_ISLOGICAL(self, a):
        self._n(a, 1, 1, "ISLOGICAL")
        e, t = self.c(a[0]), self.ty(a[0])
        if _is_text(t):
            return e.cast(pl.String).str.to_lowercase().is_in(["true", "false"]).fill_null(False)
        return e.is_not_null() if t == pl.Boolean else e.is_null() & e.is_not_null()

    def f_ISNONTEXT(self, a): return ~self.f_ISTEXT(a)
    def f_N(self, a): return self.num(a[0]).fill_null(0)
    def f_T(self, a):
        self._n(a, 1, 1, "T")
        return self.c(a[0]).cast(pl.String).fill_null("") if _is_text(self.ty(a[0])) else pl.lit("")
    def f_TRUE(self, a): return pl.lit(True)
    def f_FALSE(self, a): return pl.lit(False)

    # ===================================================================== math
    def f_SUMSQ(self, a):
        self.has_agg = True
        parts = [self._scalar(self.num(x, False).cast(pl.Float64).pow(2).sum()) for x in self._split_block(a)]
        return reduce(lambda x, y: x + y, parts)

    def f_MROUND(self, a): return self._multiple(a, "MROUND", "near")

    def f_EVEN(self, a):
        e = self._one(a, "EVEN")
        return e.sign() * (e.abs() / 2).ceil() * 2

    def f_ODD(self, a):
        e = self._one(a, "ODD")
        return pl.when(e < 0).then(-(((e.abs() - 1) / 2).ceil() * 2 + 1)).otherwise(((e - 1) / 2).ceil().clip(lower_bound=0) * 2 + 1)

    def f_FACT(self, a):
        return self._one(a, "FACT").cast(pl.Float64).map_elements(
            lambda v: float(math.factorial(int(v))) if v is not None and 0 <= v < 171 else None, return_dtype=pl.Float64)

    def f_QUOTIENT(self, a):
        self._n(a, 2, 2, "QUOTIENT")
        d = self.num(a[1])
        q = (self.num(a[0]) / d).round_sig_figs(15)
        return pl.when(d == 0).then(pl.lit(float("inf"))).otherwise(q.sign() * q.abs().floor() + 0.0)

    def f_GCD(self, a):
        return self._fold2([self.num(x).cast(pl.Float64) for x in a], lambda p, q: math.gcd(int(p), int(q)))

    def f_LCM(self, a):
        return self._fold2([self.num(x).cast(pl.Float64) for x in a],
                           lambda p, q: abs(int(p) * int(q)) // math.gcd(int(p), int(q)) if p and q else 0)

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
        x, y = (self.num(v).cast(pl.Float64) for v in a)
        return pl.when((x == 0) & (y == 0)).then(pl.lit(float("inf"))).otherwise(pl.arctan2(y, x))

    def f_RAND(self, a):
        return pl.int_range(pl.len()).map_batches(lambda s: pl.Series([_random.random() for _ in range(s.len())],
                                                                      dtype=pl.Float64), return_dtype=pl.Float64)

    def f_RANDBETWEEN(self, a):
        self._n(a, 2, 2, "RANDBETWEEN")
        lo, hi = math.ceil(self._lit(a[0], "RANDBETWEEN")), math.floor(self._lit(a[1], "RANDBETWEEN"))
        if lo > hi:
            raise FormulaError("RANDBETWEEN(): the first number must not be larger than the second")
        return pl.int_range(pl.len()).map_batches(lambda s: pl.Series([_random.randint(lo, hi) for _ in range(s.len())],
                                                                      dtype=pl.Int64), return_dtype=pl.Int64)

    def _multiple_math(self, a, fname, how, other):
        """CEILING.MATH and FLOOR.MATH(number, [multiple], [mode]): the sign of the multiple does not matter; with a mode
        negative numbers go the other way."""
        self._n(a, 1, 3, fname)
        two = [a[0], ("func", "ABS", [a[1]])] if len(a) > 1 and a[1][0] != "missing" else [a[0]]
        r = self._multiple(two, fname, how)
        if len(a) < 3 or a[2][0] == "missing":
            return r
        return pl.when((self.num(a[0]) < 0) & (self.num(a[2]) != 0)).then(self._multiple(two, fname, other)).otherwise(r)

    def f_CEILING_MATH(self, a): return self._multiple_math(a, "CEILING.MATH", "up", "down")
    def f_FLOOR_MATH(self, a): return self._multiple_math(a, "FLOOR.MATH", "down", "up")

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
    def f_MODE(self, a):
        """MODE(numbers): the most frequent number (the first one of several); nothing when all are different."""
        if not a:
            raise FormulaError("MODE() needs at least one argument")
        s = pl.concat([self._num_series(x) for x in self._split_block(a)])
        top = s.to_frame("v").group_by("v", maintain_order=True).agg(pl.len().alias("n")) \
            .sort("n", descending=True, maintain_order=True).head(1)
        return pl.lit(top["v"][0] if top.height and top["n"][0] > 1 else None, dtype=pl.Float64)
    f_MODE_SNGL = f_MODE
    def f_PERCENTILE_INC(self, a): return self.f_PERCENTILE(a)
    def f_QUARTILE_INC(self, a): return self.f_QUARTILE(a)
    def f_PERCENTRANK(self, a): return self._percentrank(a)

    def _stat(self, a, fname, fn):
        if not a:
            raise FormulaError(f"{fname}() needs at least one argument")
        self.has_agg = True
        a = self._split_block(a)
        if len(a) == 1 and a[0][0] != "cell":
            return self._scalar(fn(self.num(a[0], False).cast(pl.Float64).drop_nulls()))
        if any(x[0] in ("range", "sheet") for x in a):
            return pl.lit(pl.select(fn(pl.lit(pl.concat([self._num_series(x) for x in a])))).item(), dtype=pl.Float64)
        # values of the row: STDEV.P(A1:C1), GEOMEAN([Q1],[Q2],[Q3])
        return pl.concat_list([self.num(x, False).cast(pl.Float64) for x in a]).list.drop_nulls() \
            .list.eval(fn(pl.element())).list.first()

    def _percentrank(self, a):
        self._n(a, 2, 3, "PERCENTRANK")
        ser = self._num_series(a[0]).sort()
        n = ser.len()
        v = self.num(a[1]).cast(pl.Float64)
        if n < 2:
            return pl.when(v.is_null()).then(0.0)
        s = pl.lit(ser)
        lo, hi = (s.search_sorted(v, side=x).cast(pl.Int64) for x in ("left", "right"))
        below, above = s.gather((lo - 1).clip(0, n - 1)), s.gather(lo.clip(0, n - 1))
        pos = pl.when(hi > lo).then(lo.cast(pl.Float64)).otherwise(lo - 1 + (v - below) / (above - below)) / (n - 1)
        res = pl.when(v.is_between(ser[0], ser[-1])).then((pos * 1000 + 1e-9).floor() / 1000)
        return res if self._row_dep(a[1]) else res.first()

    def _pair(self, a, fname):
        self._n(a, 2, 2, fname)
        was, self.arr = self.arr, True
        try:
            e = [self.num(x, False).cast(pl.Float64).alias(n) for x, n in zip(a, "yx")]
        finally:
            self.arr = was
        try:
            df = self._fsel(*e) if self.frame is not None and self.deps else pl.select(e)
        except pl.exceptions.ShapeError:
            raise FormulaError(f"{fname}(): the ranges must have the same number of rows") from None
        df = df.drop_nulls()
        self.has_agg = True
        return df["y"], df["x"]

    def _line(self, a, fname):
        """(slope, intercept) of the regression line, None when there is none."""
        y, x = self._pair(a, fname)
        if x.len() < 2 or not x.var():
            return None, None
        b = pl.DataFrame({"y": y, "x": x}).select(pl.cov("y", "x")).item() / x.var()
        return b, y.mean() - b * x.mean()

    def f_CORREL(self, a):
        y, x = self._pair(a, "CORREL")
        return pl.lit(pl.DataFrame({"y": y, "x": x}).select(pl.corr("y", "x").fill_nan(None)).item(), dtype=pl.Float64)

    def f_SLOPE(self, a): return pl.lit(self._line(a, "SLOPE")[0], dtype=pl.Float64)

    def f_INTERCEPT(self, a): return pl.lit(self._line(a, "INTERCEPT")[1], dtype=pl.Float64)

    def f_FORECAST(self, a):
        self._n(a, 3, 3, "FORECAST")
        b, c = self._line(a[1:], "FORECAST")
        return pl.lit(None, dtype=pl.Float64) if b is None else c + b * self.num(a[0])

    f_FORECAST_LINEAR = f_FORECAST

    # ===================================================================== text
    def f_CHAR(self, a):
        """CHAR(1 to 255): the character in Windows' own table, like Excel (128 is €)."""
        return self._one(a, "CHAR").cast(pl.Float64).map_elements(
            lambda v: (chr(int(v)) if int(v) in (129, 141, 143, 144, 157) else bytes([int(v)]).decode("cp1252"))
            if v is not None and 1 <= v < 256 else None,
            return_dtype=pl.String)

    def f_UNICHAR(self, a):
        return self._one(a, "UNICHAR").cast(pl.Float64).map_elements(
            lambda v: chr(int(v)) if v is not None and 1 <= v < 1114112 and not 0xD800 <= v < 0xE000 else None,
            return_dtype=pl.String)

    def f_CODE(self, a):
        self._n(a, 1, 1, "CODE")

        def code(s):
            b = s[0].encode("cp1252", "ignore") if s else b""
            return b[0] if b else (63 if s else None)                    # 63 = ?, for a character outside the table
        return self._s(a[0]).map_elements(code, return_dtype=pl.Int64)

    def f_UNICODE(self, a):
        self._n(a, 1, 1, "UNICODE")
        return self._s(a[0]).map_elements(lambda s: ord(s[0]) if s else None, return_dtype=pl.Int64)

    def f_REPT(self, a):
        self._n(a, 2, 2, "REPT")
        t = self._s(a[0]).fill_null("")
        return pl.struct([t.alias("t"), self._whole_num(a[1]).alias("n")]).map_elements(      # (at most 32,767 characters)
            lambda s: s["t"] * s["n"] if s["n"] is not None and s["n"] >= 0 and len(s["t"]) * s["n"] <= 32767 else None,
            return_dtype=pl.String)

    def f_REPLACE(self, a):
        """REPLACE(text, start, count, new_text)."""
        self._n(a, 4, 4, "REPLACE")
        st, n, t = self._whole_num(a[1]), self._whole_num(a[2]), self._s(a[0]).fill_null("")
        return pl.when((st >= 1) & (n >= 0)).then(
            pl.concat_str([t.str.head(st.clip(1) - 1), self._s(a[3]).fill_null(""), t.str.slice(st.clip(1) - 1 + n.clip(0))]))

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
        d = int(self._lit(a[1], "FIXED")) if len(a) > 1 and a[1][0] != "missing" else 2
        plain = len(a) > 2 and a[2][0] in ("bool", "num") and a[2][1]
        fmt = "{:" + ("" if plain else ",") + f".{max(d, 0)}f" + "}"
        return self._digits(self.num(a[0]).cast(pl.Float64), d, "near").map_elements(
            lambda v: fmt.format(v) if v is not None else None, return_dtype=pl.String)

    def f_DOLLAR(self, a):
        self._n(a, 1, 2, "DOLLAR")
        d = int(self._lit(a[1], "DOLLAR")) if len(a) > 1 and a[1][0] != "missing" else 2
        return self._digits(self.num(a[0]).cast(pl.Float64), d, "near").map_elements(
            lambda v: ("(${})" if v < 0 else "${}").format(f"{abs(v):,.{max(d, 0)}f}") if v is not None else None,
            return_dtype=pl.String)

    # ===================================================================== dates
    def f_TIME(self, a):
        self._n(a, 3, 3, "TIME")
        s = self.num(a[0]).cast(pl.Float64).floor() * 3600 + self.num(a[1]).cast(pl.Float64).floor() * 60 + \
            self.num(a[2]).cast(pl.Float64).floor()
        return self._div(pl.when(s >= 0).then(s % 86400), pl.lit(86400.0))              # 25 h is 1 h, like Excel

    def f_ISOWEEKNUM(self, a):
        self._n(a, 1, 1, "ISOWEEKNUM")
        return self._as_date(a[0]).dt.week()

    def f_YEARFRAC(self, a):
        """YEARFRAC(start, end, [basis]): 0 = 30/360 (US), 1 = actual days, 2 = days/360, 3 = days/365, 4 = 30/360 (Europe)."""
        self._n(a, 2, 3, "YEARFRAC")
        basis = int(self._lit(a[2], "YEARFRAC")) if len(a) > 2 else 0
        if basis not in (0, 1, 2, 3, 4):
            raise FormulaError("YEARFRAC(): the basis must be 0 to 4")
        x, y = self._as_date(a[0]).cast(pl.Date), self._as_date(a[1]).cast(pl.Date)
        s, e = pl.min_horizontal(x, y), pl.max_horizontal(x, y)
        ok = x.is_not_null() & y.is_not_null()
        days = (e - s).dt.total_days().cast(pl.Float64)

        def part(d, what):
            return getattr(d.dt, what)().cast(pl.Int64)
        y1, y2 = part(s, "year"), part(e, "year")
        if basis in (2, 3):
            r = self._div(days, pl.lit(360.0 if basis == 2 else 365.0))
        elif basis == 1:
            def leap(v):
                return (v % 4 == 0) & ((v % 100 != 0) | (v % 400 == 0))
            short = (y1 == y2) | ((y2 == y1 + 1) & ((part(s, "month") > part(e, "month")) |
                                                    ((part(s, "month") == part(e, "month")) & (part(s, "day") >= part(e, "day")))))
            feb = (leap(y1) & (s <= pl.date(y1.cast(pl.Int32), 2, 28))) | (leap(y2) & (e > pl.date(y2.cast(pl.Int32), 2, 28)))
            year = pl.when(y1 == y2).then(pl.when(leap(y1)).then(366.0).otherwise(365.0)) \
                .otherwise(pl.when(feb).then(366.0).otherwise(365.0))
            mean = (pl.date((y2 + 1).cast(pl.Int32), 1, 1) - pl.date(y1.cast(pl.Int32), 1, 1)).dt.total_days() / (y2 - y1 + 1)
            r = days / pl.when(short).then(year).otherwise(mean)
        else:
            d1, d2 = part(s, "day"), part(e, "day")
            if basis == 4:
                d1, d2 = d1.clip(upper_bound=30), d2.clip(upper_bound=30)
            else:
                end1 = (part(s, "month") == 2) & (s == s.dt.month_end())            # the last day of February counts as 30
                end2 = (part(e, "month") == 2) & (e == e.dt.month_end())
                d2 = pl.when(end1 & end2).then(30).otherwise(d2)
                d1 = pl.when(end1).then(30).otherwise(d1)
                d2 = pl.when((d2 == 31) & (d1 >= 30)).then(30).otherwise(d2)
                d1 = d1.clip(upper_bound=30)
            r = self._div(((y2 - y1) * 360 + (part(e, "month") - part(s, "month")) * 30 + d2 - d1).cast(pl.Float64), pl.lit(360.0))
        return pl.when(ok).then(r)

    def _free_days(self, a, k, fname):
        """The list of holidays in argument k (a range, or one date)."""
        if len(a) <= k or a[k][0] == "missing":
            return []
        was, self.arr = self.arr, True
        try:
            e = self._as_date(a[k]).cast(pl.Date).alias("\x00v")
        finally:
            self.arr = was
        self.has_agg = True
        s = (self._fsel(e) if self.frame is not None and self.deps else pl.select(e)).to_series()
        return s.drop_nulls().unique().to_list()

    def _work_week(self, a, k, fname):
        """The working days of the week, Monday first, from Excel's weekend number (1, 7, 11 …) or text ("0000011")."""
        code = 1 if len(a) <= k or a[k][0] == "missing" else self._lit(a[k], fname, (int, float, str))
        if isinstance(code, str):
            if not re.fullmatch(r"[01]{7}", code) or code == "1111111":
                raise FormulaError(f'{fname}(): the weekend is a text such as "0000011" (Saturday and Sunday)')
            return tuple(ch == "0" for ch in code)
        code = int(code)
        if 1 <= code <= 7:                                   # 1 = Saturday and Sunday, 2 = Sunday and Monday …
            off = {(code + 4) % 7, (code + 5) % 7}
        elif 11 <= code <= 17:                               # 11 = only Sunday, 12 = only Monday …
            off = {(code - 12) % 7}
        else:
            raise FormulaError(f"{fname}(): the weekend number must be 1 to 7 or 11 to 17")
        return tuple(i not in off for i in range(7))

    def _workday(self, a, fname, week, free):
        d = self._as_date(a[0]).cast(pl.Date)
        n = self.num(a[1]).cast(pl.Float64)
        n = (n.sign() * n.abs().floor()).cast(pl.Int32, strict=False)
        opt = {"week_mask": week, "holidays": free}
        return pl.when(n > 0).then(d.dt.add_business_days(n.clip(0), roll="backward", **opt)) \
            .when(n < 0).then(d.dt.add_business_days(n.clip(None, 0), roll="forward", **opt)).otherwise(d)

    def _networkdays(self, a, fname, week, free):
        s, e = self._as_date(a[0]).cast(pl.Date), self._as_date(a[1]).cast(pl.Date)
        day = pl.duration(days=1)
        opt = {"week_mask": week, "holidays": free}
        return pl.when(s <= e).then(pl.business_day_count(s, e + day, **opt).cast(pl.Int64)) \
            .otherwise(-pl.business_day_count(e, s + day, **opt).cast(pl.Int64))

    def f_WORKDAY(self, a):
        """WORKDAY(start, days, [holidays]): the date `days` working days (Mon-Fri) from start."""
        self._n(a, 2, 3, "WORKDAY")
        return self._workday(a, "WORKDAY", self._work_week(a, 9, ""), self._free_days(a, 2, "WORKDAY"))

    def f_NETWORKDAYS(self, a):
        """NETWORKDAYS(start, end, [holidays]): working days (Mon-Fri) between two dates, both included."""
        self._n(a, 2, 3, "NETWORKDAYS")
        return self._networkdays(a, "NETWORKDAYS", self._work_week(a, 9, ""), self._free_days(a, 2, "NETWORKDAYS"))

    def f_WORKDAY_INTL(self, a):
        """WORKDAY.INTL(start, days, [weekend], [holidays])."""
        self._n(a, 2, 4, "WORKDAY.INTL")
        return self._workday(a, "WORKDAY.INTL", self._work_week(a, 2, "WORKDAY.INTL"), self._free_days(a, 3, "WORKDAY.INTL"))

    def f_NETWORKDAYS_INTL(self, a):
        """NETWORKDAYS.INTL(start, end, [weekend], [holidays])."""
        self._n(a, 2, 4, "NETWORKDAYS.INTL")
        return self._networkdays(a, "NETWORKDAYS.INTL", self._work_week(a, 2, "NETWORKDAYS.INTL"),
                                 self._free_days(a, 3, "NETWORKDAYS.INTL"))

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
        rate = self._const(a[0]) or 0
        vals = [v for x in self._split_block(a[1:]) for v in self._num_series(x).to_list()]
        self.has_agg = True
        if rate == -1:
            return pl.lit(float("inf"))
        return pl.lit(float(sum(v / (1 + rate) ** (i + 1) for i, v in enumerate(vals))))

    def f_IRR(self, a):
        """IRR(values, [guess])."""
        self._n(a, 1, 2, "IRR")
        vals = self._num_series(a[0]).to_list()
        r = float(self._lit(a[1], "IRR")) if len(a) > 1 else 0.1
        none = pl.lit(None, dtype=pl.Float64)
        if not vals or min(vals) >= 0 or max(vals) <= 0:                    # without both signs there is no result
            return none
        try:
            for _ in range(200):
                f = sum(v / (1 + r) ** i for i, v in enumerate(vals))
                d = sum(-i * v / (1 + r) ** (i + 1) for i, v in enumerate(vals))
                if d == 0:
                    return none
                nr = r - f / d
                if abs(nr - r) < 1e-12:
                    return pl.lit(float(nr)) if isinstance(nr, float) and nr > -1 else none
                r = nr
        except (OverflowError, ZeroDivisionError, TypeError):
            pass
        return none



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
                       anchor_row=None, few_rows=False, rids=None, info_only=False):
    """Return (polars expression, compiler) - compiler.deps / compiler.has_agg describe the formula.
    rids: the rows the result is for (None = every row); info_only: only the description is wanted."""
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
    if rids is not None and len(rids) == 1:
        comp.row = int(rids[0])
    if comp.array_out:                       # a list belongs to the cell it was typed in
        comp.row = anchor_row if anchor_row is not None else 0
        comp.arr = True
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
    elif comp.moving and not info_only:
        expr = comp.row_by_row(tree, rids)
    elif not comp._row_dep(tree):                         # one value for every row
        expr = expr.first()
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
  + - * / ^ %   &(join text)   = <> < > <= >=   (text is compared without regard to case)

Aggregates  (one column → a single value repeated on every row)
  SUM AVERAGE MIN MAX COUNT COUNTA COUNTBLANK MEDIAN STDEV VAR PRODUCT SUMPRODUCT
  With several arguments they work across the row:  SUM([Q1],[Q2],[Q3])
Conditional
  COUNTIF(range, ">10")  SUMIF(range, "Madrid", sum_range)  AVERAGEIF
  COUNTIFS SUMIFS AVERAGEIFS MAXIFS MINIFS   (criteria like ">=5", "<>x", "ab*", ">="&[Date])
  Filled down, A$1:A1 grows with every row:  =COUNTIF(A$1:A1, A1) numbers the repeats, =SUM(B$1:B1) is a running total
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
  DATEVALUE DAYS DATEDIF(start,end,"D"|"M"|"Y"|"YM"|"MD") EDATE EOMONTH WORKDAY NETWORKDAYS(start,end,holidays)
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
