import polars as pl

import largefile


def test_find_next_and_wrap_around_across_chunk_borders(tmp_path):
    n = 130_000
    p = tmp_path / "f.csv"
    names = [f"row{i}" for i in range(n)]
    names[60_000] = "needle"
    names[120_500] = "needle"
    pl.DataFrame({"a": list(range(n)), "name": names}).write_csv(p)
    d = largefile.DiskDocument.open(str(p))
    assert d.find("needle") == (60_000, "name")
    assert d.find("needle", 60_000) == (120_500, "name")
    assert d.find("needle", 120_500) == (60_000, "name"), "wraps to the first one"
    assert d.find("row129999", 5) == (129_999, "name")
    assert d.find("nothing here") is None
    assert d.find("NEEDLE", case=True) is None


def test_same_sort_again_is_instant_and_gives_the_same_rows(tmp_path):
    import time
    p = tmp_path / "s.csv"
    pl.DataFrame({"a": [3, 1, 2] * 20000, "b": list(range(60000))}).write_csv(p)
    d = largefile.DiskDocument.open(str(p))
    d.set_sort([("a", False)])
    first = d.get_block(0, 5)
    d.set_sort([])
    t = time.time()
    d.set_sort([("a", False)])
    assert time.time() - t < 0.2
    assert d.get_block(0, 5) == first
    d.set_cell(0, "a", 99)                      # an edit: the old result must not be reused
    d.commit()
    d.set_sort([("a", True)])
    assert d.get_block(0, 1)[0][0][0] == "99"
