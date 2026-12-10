import polars as pl
import pytest
import formula
from engine import Document


@pytest.fixture
def sheets():
    mov = Document(pl.DataFrame({
        "prod": ["a", "B", "a", "c", "b", None],
        "region": ["N", "N", "S", "N", "S", "N"],
        "amt": [10, 20, 30, 40, 50, 60],
        "qty": ["1,5", "2", "3", "4", "5", "6"]}), title="Moves")
    main = Document(pl.DataFrame({"prod": ["A", "b", "c", "z"], "region": ["N", "S", "N", "N"]}), title="Main")
    formula.SHEET_LOOKUP = lambda n: mov if n.lower() == "moves" else None
    formula.SHEET_NAMES = lambda: ["Main", "Moves"]
    yield main, mov
    formula.SHEET_LOOKUP = None
    formula.SHEET_NAMES = None


def col(main, f):
    main.add_formula_column("r", f)
    return main.base["r"].to_list()


def test_sumifs_other_sheet_per_row(sheets):
    main, _ = sheets
    assert col(main, "=SUMIFS(Moves![amt], Moves![prod], [prod])") == [40.0, 70.0, 40.0, 0.0]


def test_sumifs_two_criteria(sheets):
    main, _ = sheets
    assert col(main, "=SUMIFS(Moves!C:C, Moves!A:A, [prod], Moves!B:B, [region])") == [10.0, 50.0, 40.0, 0.0]


def test_sumifs_cell_refs_and_constant(sheets):
    main, _ = sheets
    assert col(main, "=SUMIFS(Moves!C:C, Moves!A:A, A2, Moves!B:B, \"N\")") == [20.0] * 4


def test_countifs_averageifs_sumif_other_sheet(sheets):
    main, _ = sheets
    assert col(main, "=COUNTIFS(Moves![prod], [prod])") == [2, 2, 1, 0]
    main.add_formula_column("m", "=AVERAGEIFS(Moves![amt], Moves![prod], [prod])")
    assert main.base["m"].to_list()[:3] == [20.0, 35.0, 40.0]
    main.add_formula_column("s", "=SUMIF(Moves![prod], [prod], Moves![amt])")
    assert main.base["s"].to_list() == [40.0, 70.0, 40.0, 0.0]
    main.add_formula_column("x", "=MAXIFS(Moves![amt], Moves![prod], [prod])")
    assert main.base["x"].to_list() == [30.0, 50.0, 40.0, 0.0]


def test_scalar_other_sheet(sheets):
    main, _ = sheets
    assert col(main, "=SUMIFS(Moves![amt], Moves![region], \"N\")") == [130.0] * 4
    main.add_formula_column("t", "=SUM(Moves![amt])")
    assert main.base["t"].to_list() == [210.0] * 4
    main.add_formula_column("c", "=COUNTIF(Moves![region], \"S\")")
    assert main.base["c"].to_list() == [2] * 4
    main.add_formula_column("m", "=MAX(Moves![amt])")
    assert main.base["m"].to_list() == [60.0] * 4


def test_mixed_sheets_error(sheets):
    main, _ = sheets
    with pytest.raises(formula.FormulaError):
        main.add_formula_column("r", "=SUMIFS([prod], Moves![prod], [prod])")


def test_dynamic_criteria_and_more_functions(sheets):
    main, _ = sheets
    main.add_formula_column("n", "=ROW()")
    assert col(main, "=SUMIFS(Moves![amt], Moves![prod], [prod], Moves![amt], \">=\"&[n]*20)") == [30.0, 50.0, 0.0, 0.0]
    main.add_formula_column("m", "=MATCH([prod], Moves![prod], 0)")
    assert main.base["m"].to_list() == [1, 2, 4, None]
    main.add_formula_column("i", "=INDEX(Moves![amt], MATCH([prod], Moves![prod], 0))")
    assert main.base["i"].to_list() == [10, 20, 40, None]
    main.add_formula_column("i2", "=INDEX(Moves![amt], 2)")
    assert main.base["i2"].to_list() == [20] * 4
    main.add_formula_column("l", "=LARGE(Moves![amt], 2)")
    assert main.base["l"].to_list() == [50.0] * 4 or main.base["l"].to_list() == [50] * 4
    main.add_formula_column("su", "=SUBTOTAL(9, Moves![amt])")
    assert main.base["su"].to_list() == [210] * 4
    main.add_formula_column("tj", "=TEXTJOIN(\"-\", TRUE, Moves![region])")
    assert main.base["tj"][0] == "N-N-S-N-S-N"
    main.add_formula_column("sx", "=SUM(Moves![amt], [n])")
    assert main.base["sx"][0] == 220


def test_text_numbers_in_other_sheet(sheets):
    main, _ = sheets
    assert col(main, "=SUM(Moves![qty])") == [21.5] * 4



