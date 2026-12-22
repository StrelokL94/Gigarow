"""The functions give the same answers as Excel, in memory and in large-file mode."""
import datetime as dt
import math

import polars as pl
import pytest

from engine import Document
from largefile import DiskDocument

D = dt.date
DF = pl.DataFrame({
    "n": [1, 2, 3, 4, 5], "x": [1.5, 2.0, -3.25, None, 5.0],
    "t": ["Madrid", "ñandú b", "O'neil the 2nd", None, "madrid"], "u": ["madrid", "x", "10", "", "12%"],
    "d": [D(2024, 1, 31), D(2024, 2, 29), D(2023, 12, 31), D(2024, 3, 2), None],
    "dt": [dt.datetime(2024, 1, 31, 13, 45, 30), dt.datetime(2024, 2, 29), dt.datetime(2023, 12, 31, 23, 59, 59), None,
           dt.datetime(2024, 3, 3, 6)],
    "b": [True, False, True, None, False], "g": ["a", None, "b", "a", ""],
    "e": [D(2024, 7, 15), D(2024, 3, 1), D(2024, 1, 1), D(2025, 3, 2), D(2024, 1, 1)],
})
# formula -> what Excel shows: one value (the same on every row) or a list with one for each row
TABLE = {
    "rounding": [
        ("=ROUND(2.5,0)", 3), ("=ROUND(3.5,0)", 4), ("=ROUND(-2.5,0)", -3), ("=ROUND(1.005,2)", 1.01),
        ("=ROUND(2.675,2)", 2.68), ("=ROUND(1234.5,-2)", 1200), ("=ROUND(1250,-2)", 1300), ("=ROUND(0.285,2)", 0.29),
        ("=ROUND([n]/2,0)", [1, 1, 2, 2, 3]), ("=ROUNDUP(1.1,1)", 1.1), ("=ROUNDUP(2.3,2)", 2.3),
        ("=ROUNDUP(1.121,2)", 1.13), ("=ROUNDDOWN(1.15,2)", 1.15), ("=ROUNDDOWN(4.35,2)", 4.35),
        ("=ROUNDDOWN(-1.19,1)", -1.1), ("=ROUNDDOWN(8.2,1)", 8.2), ("=ROUNDUP(-1.11,1)", -1.2), ("=TRUNC(8.987,2)", 8.98),
        ("=TRUNC(-8.9)", -8), ("=INT(-8.9)", -9), ("=INT(8.9)", 8), ("=CEILING(1.1,0.1)", 1.1), ("=CEILING(2.5,1)", 3),
        ("=CEILING(-2.5,-2)", -4), ("=CEILING(-2.5,2)", -2), ("=FLOOR(0.3,0.1)", 0.3), ("=FLOOR(3.7,2)", 2),
        ("=CEILING(0,5)", 0), ("=CEILING(7,0)", 0), ("=MROUND(10,3)", 9), ("=MROUND(1.3,0.2)", 1.4), ("=MROUND(2.5,1)", 3),
        ("=MROUND(-10,-3)", -9), ("=EVEN(1.5)", 2), ("=EVEN(-1)", -2), ("=ODD(1.5)", 3), ("=ODD(0)", 1), ("=ODD(-2)", -3),
    ],
    "arithmetic": [
        ("=-2^2", 4), ("=2^3^2", 64), ("=2^-1", 0.5), ("=10^20", 1e20), ("=5000000000*5000000000", 2.5e19),
        ("=MOD(-3,2)", 1), ("=MOD(3,-2)", -1), ("=MOD(5.5,2)", 1.5), ("=MOD(5,0)", "#DIV/0!"), ("=10%*200", 20),
        ("=(5+5)%", 0.1), ("=[n]%", [0.01, 0.02, 0.03, 0.04, 0.05]), ("=POWER(2,-2)", 0.25),
        ("=POWER([n],2)", [1, 4, 9, 16, 25]), ("=[n]^-1", [1, 0.5, 1/3, 0.25, 0.2]), ("=QUOTIENT(-7,2)", -3),
        ("=1/0", "#DIV/0!"), ("=-[b]", [-1, 0, -1, 0, 0]), ("=[b]+1", [2, 1, 2, 1, 1]), ("=[b]*[n]", [1, 0, 3, 0, 0]),
        ("=TRUE+TRUE", 2), ("=GCD(24,36)", 12), ("=LCM(4,6)", 12), ("=FACT(5)", 120), ("=SIGN(-3)", -1),
        ("=ABS([x])", [1.5, 2, 3.25, 0, 5]), ("=ATAN2(1,0)", 0), ("=ATAN2(1,1)", math.pi / 4), ("=ATAN2(-1,0)", math.pi),
        ("=LOG(8,2)", 3), ("=LOG(100)", 2), ("=EXP(0)", 1), ("=SQRT(16)", 4),
    ],
    "aggregates": [
        ("=SUM([n])", 15), ("=SUM([n],[x])", [2.5, 4, -0.25, 4, 10]), ("=AVERAGE([x])", 1.3125), ("=SUM(A1:A3)", 6),
        ("=COUNT([x])", 4), ("=COUNTA([t])", 4), ("=COUNTBLANK([g])", 2), ("=MEDIAN([x])", 1.75), ("=PRODUCT([n])", 120),
        ("=SUMPRODUCT([n],[x])", 20.75), ('=SUMPRODUCT(([g]="a")*[n])', 5), ('=SUMPRODUCT(([g]="a")*([n]>1)*[n])', 4),
        ('=SUMPRODUCT(--([n]>2))', 3), ('=SUMPRODUCT(([n]>2)*1)', 3), ("=SUBTOTAL(9,[n])", 15), ("=SUBTOTAL(1,[n])", 3),
        ("=SUBTOTAL(10,[n])", 2.5), ("=SUBTOTAL(11,[n])", 2), ("=SUBTOTAL(8,[n])", math.sqrt(2)),
        ("=SUBTOTAL(107,[n])", math.sqrt(2.5)), ("=STDEV([n])", math.sqrt(2.5)), ("=STDEV.P([n])", math.sqrt(2)),
        ("=VAR.P([n])", 2), ("=LARGE([n],2)", 4), ("=SMALL([x],1)", -3.25), ("=LARGE([n],1+1)", 4),
        ("=PERCENTILE([n],0.9)", 4.6), ("=PERCENTILE.INC([n],0.9)", 4.6), ("=PERCENTILE.EXC([n],0.5)", 3),
        ("=QUARTILE([n],1)", 2), ("=QUARTILE.EXC([n],1)", 1.5), ("=RANK(2,[n])", 4), ("=RANK([n],[n])", [5, 4, 3, 2, 1]),
        ("=RANK([n],[n],1)", [1, 2, 3, 4, 5]), ("=RANK.AVG([n],[n])", [5, 4, 3, 2, 1]),
        ("=RANK([x],[x])", [3, 2, 4, None, 1]), ("=PERCENTRANK([n],3)", 0.5), ("=PERCENTRANK([n],2.5)", 0.375),
        ("=PERCENTRANK([n],2)", 0.25), ("=CORREL([n],[n])", 1), ("=INTERCEPT([n],[n])", 0), ("=FORECAST(6,[n],[n])", 6),
        ("=NPV(0.1,[n])", 10.652591), ("=GEOMEAN([n])", 2.605171), ("=HARMEAN([n])", 2.189781), ("=AVEDEV([n])", 1.2),
        ("=DEVSQ([n])", 10), ("=SUMSQ([n])", 55), ("=MAX([d])", D(2024, 3, 2)), ("=MIN([d])", D(2023, 12, 31)),
    ],
    "criteria": [
        ('=COUNTIF([n],">2")', 3), ('=COUNTIF([n],">"&2)', 3), ('=COUNTIF([n],">"&$A$2)', 3), ('=COUNTIF([n],"<>2")', 4),
        ('=COUNTIF([g],"<>a")', 3), ('=SUMIF([g],"<>a",[n])', 10), ('=COUNTIF([x],"<>2")', 4),
        ('=COUNTIFS([g],"<>a",[n],">2")', 2), ('=COUNTIF([g],"")', 2), ('=COUNTIF([g],"<>")', 3),
        ('=COUNTIF([t],"MADRID")', 2), ('=COUNTIF([t],"m*")', 2), ('=COUNTIF([t],"?adrid")', 2),
        ('=COUNTIF([d],">2024-01-31")', 2), ('=COUNTIF([d],">31/01/2024")', 2), ('=COUNTIF([d],">="&DATE(2024,2,29))', 2),
        ('=COUNTIF([d],$E$1)', 1), ('=COUNTIF([d],"2024-01-31")', 1), ('=SUMIF([n],">3")', 9),
        ('=AVERAGEIF([n],">3",[x])', 5), ('=MAXIFS([n],[g],"a")', 4), ('=MINIFS([n],[g],"zz")', 0),
        ('=SUMIFS([n],[g],"a",[x],">0")', 1), ('=COUNTIF([g],[g])', [2, 0, 1, 2, 0]), ('=SUMIF([g],"a",[n])', 5),
        ('=COUNTIF([dt],[d])', [0, 1, 0, 0, 0]), ('=COUNTIF([b],TRUE)', 2), ('=COUNTIF([u],"nan")', 0),
        ('=SUMIF([u],10,[n])', 3), ('=SUMIF([g],"b",[u])', 10), ('=AVERAGEIFS([n],[g],"a")', 2.5),
    ],
    "logic": [
        ('=IF([x],"y","n")', ["y", "y", "y", "n", "y"]), ('=IF([n]-1,"y","n")', ["n", "y", "y", "y", "y"]),
        ("=NOT([n]-1)", [True, False, False, False, False]), ("=AND([n],1)", True),
        ("=OR([n]>4,[x]>4)", [False, False, False, False, True]), ("=XOR(TRUE,TRUE)", False),
        ("=XOR([n]>1,[n]>2)", [False, True, False, False, False]), ('=IF([n]>2,"big")', [None, None, "big", "big", "big"]),
        ('=IFS([n]>3,"a",[n]>1,"b",TRUE,"c")', ["c", "b", "b", "a", "a"]), ('=SWITCH([t],"madrid",1,0)', [1, 0, 0, 0, 1]),
        ('=[t]="MADRID"', [True, False, False, False, True]), ('=[t]=[u]', [True, False, False, True, False]),
        ('="a"="A"', True), ('="a"<"B"', True), ('=IFERROR(1/0,"e")', "e"),
        ('=IFERROR([n]/([n]-1),0)', [0, 2, 1.5, 4/3, 1.25]), ("=ISBLANK([x])", [False, False, False, True, False]),
        ("=ISNUMBER([x])", [True, True, True, False, True]), ("=ISTEXT([t])", [True, True, True, False, True]),
        ("=ISNUMBER(\"nan\")", False), ("=CHOOSE(2,\"a\",\"b\")", "b"),
    ],
    "text": [
        ("=LEN([x])", [3, 1, 5, 0, 1]), ("=LEFT([x],3)", ["1.5", "2", "-3.", "", "5"]), ("=LEN([t])", [6, 7, 14, 0, 6]),
        ('=FIND("b",[t])', [None, 7, None, None, None]), ('=FIND("d",[t])', [3, 4, 14, None, 3]),
        ('=SEARCH("D",[t])', [3, 4, 14, None, 3]), ('=FIND("d",[t],4)', [6, 4, 14, None, 6]),
        ('=SEARCH("m*d",[t])', [1, None, None, None, 1]),
        ("=PROPER([t])", ["Madrid", "Ñandú B", "O'Neil The 2Nd", "", "Madrid"]),
        ("=UPPER([t])", ["MADRID", "ÑANDÚ B", "O'NEIL THE 2ND", "", "MADRID"]), ('=SUBSTITUTE("a-b-c","-","+")', "a+b+c"),
        ('=SUBSTITUTE("a-b-c","-","+",2)', "a-b+c"), ('=MID("abcdef",2,3)', "bcd"), ('=MID("abc",5,2)', ""),
        ('=LEFT("abc",10)', "abc"), ('=RIGHT("abc",0)', ""), ('=LEFT("abc",0)', ""),
        ('=REPLACE("abcdef",3,2,"XY")', "abXYef"), ('=REPT("ab",3)', "ababab"), ('=TRIM("  a   b ")', "a b"),
        ('=VALUE("12%")', 0.12), ('=VALUE("1,234.5")', 1234.5), ('=VALUE("$1,000")', 1000),
        ('=[u]*1', [None, None, 10, 0, 0.12]), ('=TEXTJOIN("-",TRUE,"a","","b")', "a-b"),
        ('=TEXTJOIN("-",FALSE,"a","","b")', "a--b"), ('=1&"x"', "1x"), ('=[x]&""', ["1.5", "2", "-3.25", "", "5"]),
        ('=[b]&""', ["TRUE", "FALSE", "TRUE", "", "FALSE"]), ('=EXACT("a","A")', False), ("=CHAR(65)", "A"),
        ("=CHAR(128)", "€"), ('=CODE("A")', 65), ('=FIXED(2.5,0)', "3"), ("=FIXED(1234.567,1)", "1,234.6"),
        ("=FIXED(1.005,2)", "1.01"), ("=DOLLAR(-1234.565,2)", "($1,234.57)"), ('=TEXTBEFORE("a@b@c","@")', "a"),
        ('=TEXTAFTER("a@b@c","@")', "b@c"), ('=TEXTAFTER("a@b@c","@",-1)', "c"), ('=NUMBERVALUE("1.234,5",",",".")', 1234.5),
    ],
    "TEXT": [
        ('=TEXT(1234.5,"#,##0.00")', "1,234.50"), ('=TEXT(0.256,"0%")', "26%"), ('=TEXT(0.5,"0.0%")', "50.0%"),
        ('=TEXT(5,"000")', "005"), ('=TEXT(1.5,"[h]:mm")', "36:00"), ('=TEXT(1.25,"[mm]")', "1800"),
        ('=TEXT(0.75,"h:mm AM/PM")', "6:00 PM"),
        ('=TEXT([d],"dd/mm/yyyy")', ["31/01/2024", "29/02/2024", "31/12/2023", "02/03/2024", None]),
        ('=TEXT([d],"mmm-yy")', ["Jan-24", "Feb-24", "Dec-23", "Mar-24", None]),
        ('=TEXT([dt],"hh:mm:ss")', ["13:45:30", "00:00:00", "23:59:59", None, "06:00:00"]),
        ('=TEXT(-5,"0.00;(0.00)")', "(5.00)"), ('=TEXT(1234567,"0.0,,")', "1.2"),
        ('=TEXT(1E+20,"0")', "100000000000000000000"), ('=TEXT(1.5,"# ?/?")', "1 1/2"),
        ('=TEXT(12345.678,"0.00E+00")', "1.23E+04"), ('=TEXT(5,"General")', "5"), ('=TEXT(0,"#,##0;-#,##0;\"\"-\"\"")', "-"),
        ('=TEXT(2.5,"0")', "3"), ('=TEXT(5551234567,"(000) 000-0000")', "(555) 123-4567"),
    ],
    "dates": [
        ("=WEEKDAY([d])", [4, 5, 1, 7, None]), ("=WEEKDAY([d],2)", [3, 4, 7, 6, None]),
        ("=WEEKDAY([d],3)", [2, 3, 6, 5, None]), ("=WEEKNUM(DATE(2024,1,7))", 2), ("=WEEKNUM(DATE(2021,1,1))", 1),
        ("=WEEKNUM(DATE(2024,1,7),2)", 1), ("=WEEKNUM(DATE(2021,1,1),21)", 53), ("=ISOWEEKNUM(DATE(2021,1,1))", 53),
        ("=DATE(2024,13,1)", D(2025, 1, 1)), ("=DATE(2024,3,0)", D(2024, 2, 29)), ("=DATE(2024,1,-1)", D(2023, 12, 30)),
        ("=DATE(YEAR([d]),MONTH([d])+1,1)", [D(2024, 2, 1), D(2024, 3, 1), D(2024, 1, 1), D(2024, 4, 1), None]),
        ("=EDATE([d],1)", [D(2024, 2, 29), D(2024, 3, 29), D(2024, 1, 31), D(2024, 4, 2), None]),
        ("=EDATE([d],[n])", [D(2024, 2, 29), D(2024, 4, 29), D(2024, 3, 31), D(2024, 7, 2), None]),
        ("=EOMONTH([d],0)", [D(2024, 1, 31), D(2024, 2, 29), D(2023, 12, 31), D(2024, 3, 31), None]),
        ("=EOMONTH([d],-1)", [D(2023, 12, 31), D(2024, 1, 31), D(2023, 11, 30), D(2024, 2, 29), None]),
        ("=[d]+1", [D(2024, 2, 1), D(2024, 3, 1), D(2024, 1, 1), D(2024, 3, 3), None]), ("=[e]-[d]", [166, 1, 1, 365, None]),
        ('=DATEDIF([d],[e],"D")', [166, 1, 1, 365, None]), ('=DATEDIF([d],[e],"M")', [5, 0, 0, 12, None]),
        ('=DATEDIF(DATE(2020,2,29),DATE(2024,2,28),"Y")', 3), ('=DATEDIF(DATE(2024,1,15),DATE(2024,3,20),"MD")', 5),
        ('=DATEDIF(DATE(2023,1,15),DATE(2024,3,20),"YM")', 2), ('=DATEDIF(DATE(2023,1,15),DATE(2024,3,20),"YD")', 64),
        ("=DAYS([e],[d])", [166, 1, 1, 365, None]), ("=HOUR([d])", [0, 0, 0, 0, None]),
        ("=HOUR([dt])", [13, 0, 23, None, 6]), ("=MINUTE([dt])", [45, 0, 59, None, 0]), ("=YEAR(\"2024-05-06\")", 2024),
        ("=NETWORKDAYS(DATE(2024,1,1),DATE(2024,1,31))", 23), ("=NETWORKDAYS(DATE(2024,1,1),DATE(2024,1,31),$I$3:$I$3)", 22),
        ("=NETWORKDAYS(DATE(2024,1,31),DATE(2024,1,1))", -23), ("=WORKDAY(DATE(2024,1,5),1)", D(2024, 1, 8)),
        ("=WORKDAY(DATE(2024,1,6),1)", D(2024, 1, 8)), ("=WORKDAY(DATE(2024,1,6),-1)", D(2024, 1, 5)),
        ("=WORKDAY(DATE(2023,12,29),1,$I$3:$I$3)", D(2024, 1, 2)), ("=YEARFRAC(DATE(2024,1,1),DATE(2024,7,1))", 0.5),
        ("=YEARFRAC(DATE(2024,1,1),DATE(2024,12,31),1)", 365 / 366), ("=YEARFRAC(DATE(2023,1,1),DATE(2024,1,1),1)", 1),
        ("=YEARFRAC(DATE(2024,1,15),DATE(2024,3,31))", 76 / 360), ("=YEARFRAC(DATE(2024,1,15),DATE(2024,3,31),4)", 75 / 360),
        ("=TIME(12,0,0)", 0.5), ('=DATEVALUE("31/01/2024")', D(2024, 1, 31)),
        ("=[d]>DATE(2024,2,1)", [False, True, False, True, None]),
        ("=[d]=DATE(2024,2,29)", [False, True, False, False, None]),
    ],
    "lookups": [
        ("=MATCH(3,[n],0)", 3), ("=MATCH(3.5,[n])", 3), ("=INDEX([t],1)", "Madrid"), ("=INDEX([n],COUNT([n]))", 5),
        ('=XLOOKUP("a",[g],[n])', 1), ('=XLOOKUP("a",[g],[n],"",0,-1)', 4), ("=VLOOKUP(3,A:C,3,FALSE)", "O'neil the 2nd"),
        ("=XLOOKUP([d],[dt],[n])", [None, 2, None, None, None]), ("=LOOKUP(3.7,[n],[t])", "O'neil the 2nd"),
        ('=XLOOKUP("m*",[t],[n],"-",2)', 1), ("=ROWS(A1:A3)", 3), ("=COLUMNS(A:C)", 3), ("=ROW()", [1, 2, 3, 4, 5]),
        ("=COLUMN(C1)", 3), ("=PMT(0.05/12,60,-10000)", 188.712336), ("=FV(0.05,10,-100)", 1257.789254),
        ("=PV(0.05,10,-100)", 772.173493), ("=NPER(0.01,-100,1000)", 10.588645),
    ],
}


def _plain(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return "#DIV/0!" if v == math.inf else float(v)
    return v.date() if isinstance(v, dt.datetime) and v.time() == dt.time(0) else v


def _same(got, want):
    got, want = _plain(got), _plain(want)
    if got in (None, "") and want in (None, ""):
        return True
    if isinstance(got, str) and isinstance(want, bool):             # a column holds one type: TRUE next to text is text
        return got.upper() == str(want).upper()
    if isinstance(got, str) and isinstance(want, float):
        return got == f"{want:.15g}"
    if isinstance(got, float) and isinstance(want, float):
        return abs(got - want) <= 1e-6 * max(1, abs(want))
    return got == want and isinstance(got, bool) == isinstance(want, bool)


@pytest.fixture(params=["memory", "disk"])
def doc(request, tmp_path, monkeypatch):
    monkeypatch.setattr("formula.DECIMAL_COMMA", False)           # Excel's answers are from a computer where 1,000 is a thousand
    if request.param == "memory":
        d = Document(DF.clone())
    else:
        DF.write_parquet(str(tmp_path / "t.parquet"))
        d = DiskDocument.open(str(tmp_path / "t.parquet"))
    yield d
    d.close()


@pytest.mark.parametrize("group", list(TABLE))
def test_same_answers_as_excel(doc, group):
    wrong = []
    for f, want in TABLE[group]:
        expr, _ = doc.compile(f)
        res = doc._plan().select("n", expr.alias("r")).collect() if doc.large else doc.base.select("n", expr.alias("r"))
        got = res["r"].to_list()
        if not all(_same(a, b) for a, b in zip(got, want if isinstance(want, list) else [want] * 5)):
            wrong.append((f, got, want))
    assert not wrong
