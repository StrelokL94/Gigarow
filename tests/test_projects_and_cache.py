"""Projects, the cache folder, rules for colours and the filter dialogs."""
import datetime as dt
import json
import os
import time
import zipfile

import polars as pl
import pytest

import autofilter
import condfmt
import largefile
import project
from engine import Document
from largefile import DiskDocument


@pytest.fixture
def cache(tmp_path, monkeypatch):
    d = tmp_path / "cache"
    d.mkdir()
    monkeypatch.setenv("GR_CACHE_DIR", str(d))
    return d


def large(tmp_path, name, df):
    p = str(tmp_path / f"{name}.parquet")
    df.write_parquet(p)
    d = DiskDocument.open(p)
    d.title = name
    return d


def shown(d):
    return [list(r) for r in d.get_block(0, 10)[0]]


# ------------------------------------------------------------------ projects
def test_two_projects_with_large_sheets_do_not_mix(tmp_path, cache):
    paths = []
    for k in (1, 2):
        d = large(tmp_path, f"s{k}", pl.DataFrame({"a": [k, k * 10]}))
        paths.append(str(tmp_path / f"p{k}.gigarow"))
        project.save(paths[-1], [(d, {})])
        d.close()
    one, two = (project.load(p)[0][0] for p in paths)
    assert shown(one) == [["1"], ["10"]] and shown(two) == [["2"], ["20"]]
    two.close()
    assert shown(one) == [["1"], ["10"]]                     # closing one leaves the data of the other


def test_a_project_file_cannot_write_outside_the_cache(tmp_path, cache):
    d = large(tmp_path, "s", pl.DataFrame({"a": [1]}))
    p = str(tmp_path / "p.gigarow")
    project.save(p, [(d, {})])
    outside = "/".join([".." for _ in range(2)] + ["evil.parquet"])
    with zipfile.ZipFile(p) as z:
        files = {n: z.read(n) for n in z.namelist()}
    m = json.loads(files.pop("manifest.json"))
    files[outside] = files.pop(m["sheets"][0]["data"])
    m["sheets"][0]["data"] = outside
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("manifest.json", json.dumps(m))
        for n, b in files.items():
            z.writestr(n, b)
    before = {str(x) for x in tmp_path.rglob("*")}
    try:
        project.load(p)
    except Exception:  # noqa: BLE001
        pass
    new = {str(x) for x in tmp_path.rglob("*")} - before
    assert all(x.startswith(str(cache)) and "evil" not in x for x in new)


@pytest.mark.parametrize("content", [b"", b"no zip", None])
def test_a_damaged_project_says_so(tmp_path, content):
    p = tmp_path / "p.gigarow"
    if content is None:
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("other.txt", "x")
    else:
        p.write_bytes(content)
    with pytest.raises(ValueError, match="project file"):
        project.load(str(p))


# ------------------------------------------------------------------ cache
def test_only_old_leftovers_are_removed(cache, monkeypatch):
    old = time.time() - 3 * 86400
    names = {"src-1.parquet": old, "src-1.parquet.json": old, "work-2.parquet": old, "src-3.parquet": time.time(),
             "my file.parquet": old}
    for n, t in names.items():
        (cache / n).write_bytes(b"x")
        os.utime(cache / n, (t, t))
    keep = cache / "recovery" / "autosave-1.gigarow"
    keep.parent.mkdir()
    keep.write_bytes(b"x")
    os.utime(keep, (old, old))
    monkeypatch.setattr(largefile, "other_instances", lambda: [4711])
    assert largefile.prune_cache() == 0 and len(list(cache.iterdir())) == 6         # another window may use them
    monkeypatch.setattr(largefile, "other_instances", lambda: [])
    largefile.prune_cache()
    assert {x.name for x in cache.iterdir()} == {"src-3.parquet", "my file.parquet", "recovery"} and keep.exists()


def test_files_in_use(tmp_path, cache):
    d = large(tmp_path, "s", pl.DataFrame({"a": [3, 1, 2]}))
    d.set_sort([("a", False)])
    use = [os.path.normcase(os.path.abspath(p)) for p in d.files_in_use()]
    data = [os.path.normcase(str(p)) for p in cache.iterdir() if p.suffix == ".parquet"]
    assert data and all(any(p.startswith(u) for u in use) for p in data)


# ------------------------------------------------------------------ colours
def hits(d, **rule):
    return d.base.select(condfmt.expr_for(d, rule).fill_null(False).alias("x"))["x"].to_list()


def test_rules_for_dates_numbers_and_texts():
    d = Document(pl.DataFrame({"d": [dt.date(2024, 1, 1), dt.date(2024, 6, 1), None], "n": [1.0, float("inf"), -3.0],
                               "t": ["apple", "Pear", ""]}))
    assert hits(d, type="gt", col="d", a="15/02/2024") == [False, True, False]
    assert hits(d, type="lt", col="d", a="2024-02-01") == [True, False, False]
    assert hits(d, type="gt", col="n", a="0") == [True, False, False]                       # #DIV/0! is no number
    assert hits(d, type="gt", col="t", a="banana") == [False, True, False]


def test_a_broken_rule_leaves_the_others_working(monkeypatch):
    d = Document(pl.DataFrame({"a": [1, 2, 2]}))
    real = condfmt.expr_for
    monkeypatch.setattr(condfmt, "expr_for", lambda doc, r: pl.col("gone") > 1 if r.get("broken") else real(doc, r))
    good = {"type": "dup", "col": "a"}
    want = condfmt.evaluate(d, [good])
    got = condfmt.evaluate(d, [good, {"type": "gt", "col": "a", "a": "1", "broken": True}])
    assert want and str(got[0]) == str(want[0])


# ------------------------------------------------------------------ filter dialogs
def test_conditions_typed_in_the_filter_dialog():
    d = Document(pl.DataFrame({"n [EUR]": [1500.0, 12.5, None], "t": ["Ann", "bob", None],
                               "d": [dt.datetime(2024, 3, 31, 15), dt.datetime(2024, 4, 1), None]}))

    def rows(col, kind, op, value):
        d.set_filter(autofilter.one_condition(col, kind, op, value))
        return d.n_rows
    assert rows("n [EUR]", "number", "equals", "1 500") == 1
    assert rows("n [EUR]", "number", "is greater than", "12.4") == 2
    assert rows("d", "date", "equals", "31/03/2024") == 1 and rows("d", "date", "is on or before", "2024-03-31") == 1
    assert rows("t", "text", "does not contain", "an") == 2 and rows("t", "text", "begins with", "B") == 1
    for kind, bad in (("number", "12x"), ("date", "some day")):
        with pytest.raises(ValueError):
            autofilter.one_condition("d", kind, "equals", bad)


def test_the_remembered_values_belong_to_one_sheet():
    seen = []
    for k in range(6):
        d = Document(pl.DataFrame({"a": [k]}))
        seen.append(autofilter.column_values(d, "a")["values"][0][0])
        del d                                                      # (Python may give the next one the same id)
    assert seen == [str(k) for k in range(6)]
