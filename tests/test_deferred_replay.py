"""Replaying steps on a large file in one pass (deferred writes) must give exactly the same sheet."""
import random

import polars as pl
import pytest

import recipes
from engine import LoadOptions

OPS = [
    lambda r: {"op": "delete_columns", "args": [[r.choice(["c", "d"])]]},
    lambda r: {"op": "rename_column", "args": ["a", "A2"]},
    lambda r: {"op": "clean_text", "args": [["t"], r.choice(["trim", "upper", "lower"])]},
    lambda r: {"op": "add_formula_column", "args": [f"f{r.randint(0, 3)}", r.choice(["=[v]*2", "=SUM([v])",
                                                                                     "=LEN([t])", "=[v]+COUNT([v])"])]},
    lambda r: {"op": "remove_duplicates", "args": [r.choice([["k"], ["k", "t"], None])]},
    lambda r: {"op": "set_filter", "args": [r.choice(["=[v]>3", "=[k]<>\"k1\"", ""])]},
    lambda r: {"op": "set_sort", "args": [[[r.choice(["v", "k", "t"]), r.random() < 0.5]]]},
    lambda r: {"op": "cast_column", "args": ["n", r.choice(["Integer", "Text", "Decimal"])]},
    lambda r: {"op": "replace_all", "args": ["x", "Y"]},
    lambda r: {"op": "fill_down", "args": [["t"]]},
    lambda r: {"op": "remove_empty_rows", "args": []},
    lambda r: {"op": "join", "args": ["@OTHER", "k", "key", r.choice(["left", "inner", "anti"])]},
    lambda r: {"op": "merge_columns", "args": [["k", "t"], "-", "kt"]},
    lambda r: {"op": "move_column", "args": ["v", 0]},
]


def _files(tmp_path, n=4000, seed=0):
    r = random.Random(seed)
    df = pl.DataFrame({"k": [f"k{r.randint(0, 40)}" for _ in range(n)],
                       "t": [r.choice([" ax ", "b", None, "x y", "cc"]) for _ in range(n)],
                       "v": [r.randint(0, 9) for _ in range(n)], "n": [str(r.randint(0, 99)) for _ in range(n)],
                       "a": list(range(n)), "c": ["c"] * n, "d": [r.random() for _ in range(n)]})
    p = tmp_path / f"src{seed}.csv"
    df.write_csv(p)
    o = tmp_path / "other.csv"
    pl.DataFrame({"key": [f"k{i}" for i in range(0, 40, 3)], "extra": list(range(0, 40, 3))}).write_csv(o)
    return str(p), str(o)


def _result(doc):
    view = doc._export_lf(True).collect()
    full = doc._export_lf(False).collect()
    return view, full, dict(doc.formulas)


@pytest.mark.parametrize("seed", range(int(__import__("os").environ.get("GR_DEFER_SEEDS", "12"))))
def test_deferred_replay_matches(tmp_path, monkeypatch, seed):
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    src, other = _files(tmp_path, seed=seed)
    r = random.Random(seed)
    steps = []
    for _ in range(r.randint(3, 9)):
        st = r.choice(OPS)(r)
        st["args"] = [other if a == "@OTHER" else a for a in st["args"]]
        st.setdefault("kwargs", {})
        steps.append(st)
    a = DiskDocument.open(src, LoadOptions())
    skip_a = recipes.apply_tolerant(a, steps)
    b = DiskDocument.open(src, LoadOptions())
    with b.deferred():
        skip_b = recipes.apply_tolerant(b, steps)
    assert [s[:2] for s in skip_a] == [s[:2] for s in skip_b]
    va, fa, ga = _result(a)
    vb, fb, gb = _result(b)
    assert va.equals(vb), [recipes.describe(s) for s in steps]
    assert fa.equals(fb) and ga == gb
    assert a.n_rows == b.n_rows and a.columns == b.columns
    a.close()
    b.close()
