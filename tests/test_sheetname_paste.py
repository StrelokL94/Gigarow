from cellrefs import shift_formula, shared_key


def test_sheet_names_are_not_shifted():
    f = "=XLOOKUP(A1,'2026-lei2-golden.csv'!B:B,'2026-lei2-golden.csv'!C:C)"
    assert shift_formula(f, rows=1) == f.replace("A1", "A2")
    assert shift_formula("=SUM(Data2!A1:A3)", rows=1) == "=SUM(Data2!A2:A4)"
    assert shift_formula("=Sheet1!B2+B2", rows=1, cols=1) == "=Sheet1!C3+C3"
    assert shift_formula("=XLOOKUP(A1,'it''s lei2'!B:B,'it''s lei2'!C:C)", rows=2).count("lei2") == 2


def test_shared_key_ignores_sheet_name():
    f = "=A1+'x lei2'!B1"
    assert "lei2" in shared_key(f, 0, 0)
