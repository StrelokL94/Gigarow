import polars as pl

import analysis as A
from engine import Document


def test_profile_numeric_and_text():
    d = Document(pl.DataFrame({"x": [1.0, 2.0, 2.0, None, 10.0], "s": ["a", "bb", "", None, "a"]}))
    p = A.profile(d, "x")
    assert p["rows"] == 5 and p["blanks"] == 1 and p["stats"]["max"] == 10.0 and sum(p["hist"]["counts"]) == 4
    assert p["top"][0] == ("2", 2)
    q = A.profile(d, "s")
    assert q["blanks"] == 2 and q["stats"]["longest"] == 2


def test_similar_groups():
    d = Document(pl.DataFrame({"c": ["Madrid"] * 5 + ["madrid "] * 2 + ["MADRID", "Madird", "Paris", "Barcelona"]}))
    g = A.similar_groups(d, "c")
    assert len(g) == 1 and g[0]["canonical"] == "Madrid"
    assert {v for v, _ in g[0]["members"]} == {"Madrid", "madrid ", "MADRID", "Madird"}


def test_compare():
    a = Document(pl.DataFrame({"id": [1, 2, 3], "v": ["x", "y", "z"]}))
    b = Document(pl.DataFrame({"id": [2, 3, 4], "v": ["y", "Z", "w"]}))
    r = A.compare(a, b, ["id"])
    assert r["Status"].to_list() == ["Changed", "Added", "Removed"]
    assert r["Changed columns"][0] == "v" and r["v (B)"][0] == "Z"
    assert A.compare_summary(A.compare(a, b, ["id"], show_same=True)) == {"Changed": 1, "Added": 1, "Removed": 1, "Same": 1}


def test_sql():
    d = Document(pl.DataFrame({"city": ["M", "P", "M"], "n": [1, 2, 3]}))
    used = set()
    name = A.table_name("Sales 2024.csv", used)
    assert name == "sales_2024"
    r = A.run_sql(f"SELECT city, SUM(n) AS total FROM {name} GROUP BY city ORDER BY city", {name: d})
    assert r.rows() == [("M", 4), ("P", 2)]


def test_pivot():
    d = Document(pl.DataFrame({"city": ["M", "P", "M", "P"], "year": [2023, 2023, 2024, 2024], "n": [1, 2, 3, 4]}))
    r = A.pivot(d, ["city"], ["year"], [("n", "Sum")])
    assert r.columns == ["city", "2023", "2024"]
    assert r.rows()[-1] == ("Grand total", 3, 7)
    r2 = A.pivot(d, ["city"], [], [("n", "Sum"), ("n", "Count")])
    assert r2.columns == ["city", "Sum of n", "Count of n"]
