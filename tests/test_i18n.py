import collections

import pytest

import i18n


@pytest.fixture(autouse=True)
def spanish():
    i18n.set_language("es")
    yield
    i18n.set_language("en")


def test_exact_and_patterns():
    assert i18n.tr("Sort A → Z") == "Ordenar A → Z"
    assert i18n.tr("1,234 rows × 5 columns") == "1,234 filas × 5 columnas"
    assert i18n.tr("Delete 3 row(s)?") == "¿Eliminar 3 fila(s)?"
    assert i18n.tr("Something nobody translated") == "Something nobody translated"


def test_untr_roundtrip_and_unique():
    dup = [v for v, n in collections.Counter(i18n.ES.values()).items() if n > 1]
    assert dup == []
    for k in ("contains", "Sum", "Left – keep every row of this sheet", "Decimal (comma: 1.234,56)", "(number of rows)"):
        assert i18n.untr(i18n.tr(k)) == k


def test_spanish_never_retranslated():
    for v in list(i18n.ES.values())[:200]:
        assert i18n.tr(v) == v or v in i18n.ES


def test_english_mode_is_identity():
    i18n.set_language("en")
    assert i18n.tr("Sort A → Z") == "Sort A → Z" and i18n.untr("Suma") == "Suma"
