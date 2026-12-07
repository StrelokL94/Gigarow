import polars as pl
import pytest

from engine import Document


def _d():
    return Document(pl.DataFrame({"name": ["  Ann  smith ", "BOB\tjones", None, ""], "city": ["Madrid", None, None, "Paris"],
                                  "code": ["a-b-c", "d-e", "f", None], "n": [1, None, 3, None]}))


@pytest.fixture(params=["memory", "large"])
def doc(request, tmp_path, monkeypatch):
    d = _d()
    if request.param == "memory":
        yield d
        return
    monkeypatch.setenv("GR_CACHE_DIR", str(tmp_path / "c"))
    from largefile import DiskDocument
    p = tmp_path / "x.parquet"
    d.base.drop("__rid__").write_parquet(p)
    dd = DiskDocument.open(str(p))
    yield dd
    dd.close()


def col(d, c):
    rows = d.get_block(0, d.n_rows)[0]
    return [r[d.columns.index(c)] for r in rows]


def test_clean_ops(doc):
    doc.clean_text(["name"], "clean")
    assert col(doc, "name")[:2] == ["Ann smith", "BOB jones"]
    doc.clean_text(["name"], "proper")
    assert col(doc, "name")[:2] == ["Ann Smith", "Bob Jones"]
    doc.fill_down(["city"])
    assert col(doc, "city") == ["Madrid", "Madrid", "Madrid", "Paris"]
    doc.fill_blanks(["n"], "0")
    assert col(doc, "n") == ["1", "0", "3", "0"]
    new = doc.split_column("code", "-")
    assert new == ["code.1", "code.2", "code.3"] and doc.columns.index("code.1") == doc.columns.index("code") + 1
    assert col(doc, "code.2") == ["b", "e", "", ""]
    nm = doc.merge_columns(["city", "code.1"], "/", "both")
    assert col(doc, nm)[:2] == ["Madrid/a", "Madrid/d"]
    doc.map_values("city", {"Madrid": "MAD"})
    assert col(doc, "city")[0] == "MAD"
    doc.undo()
    assert col(doc, "city")[0] == "Madrid"


def test_remove_empty_rows(doc):
    doc.set_cells([(2, "code", ""), (2, "n", "")])
    doc.commit()
    doc.clean_text(["name"], "trim")
    removed = doc.remove_empty_rows()
    assert removed == 1 and doc.n_rows == 3
