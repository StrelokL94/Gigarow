"""Gigarow is English only. These helpers stay so the rest of the program can pass its text through tr()."""
from __future__ import annotations

LANG = "en"


def set_language(code: str = "en"):
    return None


def tr(text):
    return text


def untr(text):
    return text


def install(app):
    return None


def ct(combo):
    """currentText() of a combo box."""
    return combo.currentText()
