"""Formulas filled down with ranges that move, criteria from each row, number types: Excel's results in both modes."""
import datetime as dt
import math
import operator
import random

import polars as pl
import pytest

from engine import Document
from formula import FormulaError
from largefile import DiskDocument
from numfmt import format_value

D = dt.date
DF = pl.DataFrame({
    "A": ["x", "y", "x", "x", "y"], "B": [5, 1, 4, 2, 3], "C": [1.5, None, 2.5, 4.0, 1.0],
    "D": [D(2024, 1, 5), D(2024, 1, 1), D(2024, 1, 9), D(2024, 1, 5), D(2024, 1, 2)],
    "R": pl.Series([None] * 5, dtype=pl.String)})


@pytest.fixture(params=["memory", "disk"])
def make(request, tmp_path):
    docs = []

    def new(df):
        if request.param == "memory":
            d = Document(df.clone())
        else:
            p = str(tmp_path / f"d{len(docs)}.parquet")
            df.write_parquet(p)
            d = DiskDocument.open(p)
        docs.append(d)
        return d
    yield new
    for d in docs:
        d.close()


def _rows(n):
    return pl.Series(range(n), dtype=pl.UInt32)


def _value(doc, f, anchor=None):
    e, _ = doc._compile_info(f, anchor)
    return (doc._plan().with_columns(e.alias("r")).collect() if doc.large else doc.base.with_columns(e.alias("r")))["r"].to_list()


def _same(got, want):
    if want is None or got is None:
        return want is None and got in (None, "")
    if isinstance(want, bool):
        return str(got).upper() == str(want).upper()
    if isinstance(want, (int, float)):
        return not isinstance(got, bool) and abs(float(got) - want) < 1e-5
    return str(got)[:len(str(want))] == str(want)


FILLED = {
    "=COUNTIF(A$1:A1,A1)": [1, 1, 2, 3, 2], "=SUMIF(A$1:A1,A1,B$1:B1)": [5, 1, 9, 11, 4],
    "=AVERAGEIF(A$1:A1,A1,B$1:B1)": [5, 1, 4.5, 11 / 3, 2], "=COUNTIF(A$1:A1,A1)>1": [False, False, True, True, True],
    "=COUNTIF(A$1:A$3,A1)": [2, 1, 2, 2, 1], '=COUNTIF(B1:B2,">2")': [1, 1, 1, 1, 1],
    '=COUNTIF(B:B,">"&B1)': [0, 4, 1, 3, 2], '=COUNTIFS(A:A,A1,B:B,">"&B1)': [0, 1, 1, 2, 0],
    '=SUMIFS(B:B,D:D,"<="&D1)': [11, 1, 15, 11, 4], '=COUNTIFS(D:D,">="&D1,D:D,"<="&D1+4)': [3, 4, 1, 3, 3],
    "=MAXIFS(D:D,A:A,A1)": [D(2024, 1, 9), D(2024, 1, 2), D(2024, 1, 9), D(2024, 1, 9), D(2024, 1, 2)],
    "=MEDIAN(B1:B2)": [3, 2.5, 3, 2.5, 3], "=COUNTA(A1:A2)": [2, 2, 2, 2, 1], "=COUNTBLANK(C1:C2)": [1, 1, 0, 0, 1],
    "=LARGE(B1:B3,1)": [5, 4, 4, 3, 3], "=MATCH(4,B1:B5,0)": [3, 2, 1, None, None], "=INDEX(B1:B5,1)": [5, 1, 4, 2, 3],
    "=MAX(B1:B$5)": [5, 4, 4, 3, 3], "=AVERAGE(C1:C2)": [1.5, 2.5, 3.25, 2.5, 1], "=RANK(B1,B$1:B$5)": [1, 5, 2, 4, 3],
    "=VLOOKUP(A1,A$1:B$5,2,FALSE)": [5, 1, 5, 5, 1], "=SUMPRODUCT((A$1:A$5=A1)*(B$1:B$5>B1))": [0, 1, 1, 2, 0],
    "=SUBTOTAL(9,B$1:B1)": [5, 6, 10, 12, 15], '=TEXTJOIN(",",TRUE,A$1:A1)': ["x", "x,y", "x,y,x", "x,y,x,x", "x,y,x,x,y"],
    "=ROWS(A$1:A1)": [1, 2, 3, 4, 5], "=SMALL(B$1:B$5,ROW(A1))": [1, 2, 3, 4, 5],
}
ONE_CELL = {
    "=MEDIAN(B1:B3)": 4, "=STDEV(B1:B3)": 2.081666, "=PRODUCT(B1:B3)": 20, '=SUMIF(B1:B3,">1")': 9, "=COUNTA(A2:A9)": 4,
    "=COUNTBLANK(C1:C9)": 5, '=VLOOKUP("y",A1:B5,2,FALSE)': 1, "=LARGE(B1:B3,2)": 4, '=TEXTJOIN("-",TRUE,A1:A3)': "x-y-x",
    "=CONCAT(A1:A3)": "xyx", "=SUMPRODUCT(B1:B3,C1:C3)": 17.5, "=AVERAGE(B1:C3)": 14 / 5, "=MAX(B1:C3)": 5,
    '=SUM(IF(A1:A5="x",B1:B5,0))': 11, '=MATCH("y*",A1:A5,0)': 2,
}


def test_ranges_move_when_a_formula_is_filled_down(make):
    wrong = []
    for f, want in FILLED.items():
        d = make(DF)
        d.put_formula("R", f, 0, _rows(5))
        d.commit()
        got = d.values_at("R", _rows(5)).to_list()
        if d.formula_errors or not all(_same(a, b) for a, b in zip(got, want)):
            wrong.append((f, got, want, d.formula_errors))
    assert not wrong


def test_ranges_in_one_cell(make):
    wrong = []
    for f, want in ONE_CELL.items():
        d = make(DF)
        d.set_cells([(0, "R", f)])
        d.commit()
        got = d.values_at("R", _rows(1)).to_list()[0]
        if not _same(got, want):
            wrong.append((f, got, want))
    assert not wrong


def test_a_moving_range_over_too_many_rows_says_what_to_do(make):
    d = make(pl.DataFrame({"a": range(5000)}))
    with pytest.raises(FormulaError, match=r"\$A\$1:\$A\$9"):
        d.put_formula("a", "=MODE(A1:A9)", 0, _rows(5000))
        if d.formula_errors:
            raise FormulaError(next(iter(d.formula_errors.values())))


_OPS = {"=": operator.eq, "<": operator.lt, ">": operator.gt, "<=": operator.le, ">=": operator.ge}


@pytest.mark.parametrize("seed", range(4))
def test_criteria_from_each_row_against_a_plain_calculation(make, seed):
    rnd, n = random.Random(seed), 40
    data = {"n": [rnd.choice([1, 2, 3, 5, 8, None]) for _ in range(n)], "t": [rnd.choice(["a", "b", "A", "ab", None]) for _ in range(n)],
            "x": [rnd.choice([0.5, 1.25, -3.0, 7.0, 1e3, None]) for _ in range(n)],
            "d": [D(2024, 1, 1) + dt.timedelta(rnd.randrange(30)) if rnd.random() > .1 else None for _ in range(n)]}
    doc, letter = make(pl.DataFrame(data)), dict(zip(data, "ABCD"))
    names = {"count": "COUNTIFS", "sum": "SUMIFS", "mean": "AVERAGEIFS", "max": "MAXIFS", "min": "MINIFS"}

    def total(how, v):
        if how == "count":
            return len(v)
        v = [x for x in v if x is not None]
        return sum(v) if how == "sum" else (sum(v) / len(v) if v else math.inf) if how == "mean" else \
            {"max": max, "min": min}[how](v) if v else 0

    def meets(v, op, c):
        if v is None or c is None:
            return False
        return _OPS[op](v.lower(), c.lower()) if isinstance(v, str) else _OPS[op](v, c)
    for _ in range(25):
        how, target, kind = rnd.choice(list(names)), rnd.choice("nx"), rnd.choice(["all", "down", "up", "rolling"])
        crit = [(c, "=" if c == "t" else rnd.choice(list(_OPS)), rnd.choice([None, None, rnd.randrange(n)]))
                for c in rnd.choices(list(data), k=rnd.choice([1, 2, 2, 3]))]
        size = {"all": lambda c: f"{c}:{c}", "down": lambda c: f"{c}$1:{c}1", "up": lambda c: f"{c}1:{c}${n}",
                "rolling": lambda c: f"{c}1:{c}5"}[kind]
        seen = {"all": lambda i: range(n), "down": lambda i: range(i + 1), "up": lambda i: range(i, n),
                "rolling": lambda i: range(i, min(n, i + 5))}[kind]
        args = ([size(letter[target])] if how != "count" else []) + [a for c, op, row in crit for a in (
            size(letter[c]), f'"{op}"&' + (f"{letter[c]}1" if row is None else f"${letter[c]}${row + 1}"))]
        f = f"={names[how]}({','.join(args)})"
        got = _value(doc, f, 0)
        for i in range(n):
            asked = [data[c][i if row is None else row] for c, _, row in crit]
            if None in asked:
                continue
            want = total(how, [data[target][j] for j in seen(i)
                               if all(meets(data[c][j], op, a) for (c, op, _), a in zip(crit, asked))])
            assert got[i] == pytest.approx(want), (f, i)


def test_results_do_not_overflow_or_change_their_type(make):
    big = 9_000_000_000_000_000_000
    d = make(pl.DataFrame({"d": [D(2024, 12, 31), D(2024, 2, 1)], "t": ["ab", "c"], "big": [big, big], "x": [1.0, 2.5],
                           "small": pl.Series([100, 50], dtype=pl.Int8), "n": [33, 21]}))
    assert _value(d, "=MONTH([d])*30") == [360, 60]
    assert _value(d, "=LEN([t])-5") == [-3, -4]
    assert _value(d, "=[small]*[small]") == [10000, 2500]
    assert _value(d, "=[big]*2") == [2.0 * big] * 2 and _value(d, "=SUM([big])") == [2.0 * big] * 2
    assert _value(d, "=1234567890123456789+0") == [1234567890123456789] * 2
    assert _value(d, '=IF([x]>2,"none",[x])') == ["1", "none"]                    # 1, not 1.0
    assert _value(d, '=0.1+0.2&""') == ["0.3"] * 2
    assert _value(d, "=0.1+0.2=0.3") == [True] * 2 and _value(d, "=0.1+0.2-0.3") == [0] * 2
    assert _value(d, "=[n]/10") == [3.3, 2.1] and _value(d, "=[n]%") == [0.33, 0.21]


def test_working_days(make):
    d = make(pl.DataFrame({"s": [D(2024, 3, 1), D(2024, 3, 2)], "e": [D(2024, 3, 31), D(2024, 3, 3)], "free": [D(2024, 3, 29), None],
                           "k": [1, -1]}))
    assert _value(d, "=NETWORKDAYS([s],[e])") == [21, 0]
    assert _value(d, "=NETWORKDAYS([s],[e],C$1:C$2)") == [20, 0]
    assert _value(d, "=WORKDAY([s],[k])") == [D(2024, 3, 4), D(2024, 3, 1)]
    assert _value(d, "=WORKDAY(DATE(2024,3,28),1,[free])") == [D(2024, 4, 1)] * 2
    assert _value(d, "=NETWORKDAYS.INTL([s],[e],7)") == [21, 1]                   # weekend: Friday and Saturday
    assert _value(d, '=WORKDAY.INTL([s],1,"0000001")') == [D(2024, 3, 2), D(2024, 3, 4)]


def test_statistics_with_column_names(make):
    d = make(pl.DataFrame({"y": [2.0, 4.0, 6.5, 8.0], "x": [1, 2, 3, 4], "f": [-100.0, 40.0, 50.0, 60.0]}))
    assert _value(d, "=SLOPE([y],[x])")[0] == pytest.approx(2.05) and _value(d, "=CORREL([y],[x])")[0] == pytest.approx(0.995862, abs=1e-6)
    assert _value(d, "=FORECAST([x]+4,[y],[x])") == pytest.approx([2.05 * v for v in (5, 6, 7, 8)])
    assert _value(d, "=IRR([f])")[0] == pytest.approx(0.2170, abs=1e-3)
    assert _value(d, "=IRR([y])") == [None] * 4                                   # no payment, no rate
    assert _value(d, "=RANK.AVG([x],[x])") == [4, 3, 2, 1] and _value(d, "=QUARTILE.EXC([x],1)")[0] == 1.25


@pytest.mark.parametrize("value, fmt, text", [
    (1.5, "[h]:mm", "36:00"), (1.25, "[mm]", "1800"), (0.75, "h:mm AM/PM", "6:00 PM"), (0.1, "hh:mm:ss", "02:24:00"),
    (dt.datetime(2024, 3, 5, 14, 7, 9), "dd/mm/yyyy hh:mm:ss", "05/03/2024 14:07:09"), (D(2024, 3, 5), "dddd d mmmm yy", "Tuesday 5 March 24"),
    (1.5, "# ?/?", "1 1/2"), (0.125, "# ?/8", " 1/8"), (5551234567, "(000) 000-0000", "(555) 123-4567"), (123456789, "000-00-0000", "123-45-6789"),
    (1500, '[>=1000]0.0,"K";0', "1.5K"), (15, '[>=1000]0.0,"K";0', "15"), (-1234.5, "#,##0.00;(#,##0.00)", "(1,234.50)"),
    (1e300, "0", "1" + "0" * 300), (1234567890123456789, "0", "1234567890123456789"), (267.49999999999994, "0", "268"),
    (12345.678, "0.00E+00", "1.23E+04"), (0.256, "0.0%", "25.6%"), (math.inf, "0", None)])
def test_number_formats(value, fmt, text):
    assert format_value(value, fmt) == text
