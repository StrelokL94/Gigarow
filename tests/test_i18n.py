"""Gigarow is English only: tr() leaves text unchanged."""
import i18n


def test_english_only():
    assert i18n.tr("Sort A → Z") == "Sort A → Z"
    assert i18n.untr("Open") == "Open"
    assert i18n.LANG == "en"
