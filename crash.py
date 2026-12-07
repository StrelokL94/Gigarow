"""Logging to a file and a friendly crash dialog instead of a silent exit."""
from __future__ import annotations

import logging
import os
import platform
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler

from version import APP_NAME, VERSION, WEBSITE

log = logging.getLogger(APP_NAME)


def log_dir():
    d = os.path.join(config_dir(), "logs")
    os.makedirs(d, exist_ok=True)
    return d


def setup_logging():
    h = RotatingFileHandler(os.path.join(log_dir(), "app.log"), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(h)
    root.setLevel(logging.INFO)
    log.info("start %s %s | %s | Python %s | %s CPUs", APP_NAME, VERSION, platform.platform(),
             platform.python_version(), os.cpu_count())


def system_report() -> str:
    try:
        import polars as pl
        pv = pl.__version__
    except Exception:  # noqa: BLE001
        pv = "?"
    try:
        import psutil
        ram = f"{psutil.virtual_memory().total / 1e9:.1f} GB"
    except Exception:  # noqa: BLE001
        ram = "?"
    return (f"{APP_NAME} {VERSION}\nOS: {platform.platform()}\nPython: {platform.python_version()}\n"
            f"Polars: {pv}\nCPUs: {os.cpu_count()}  RAM: {ram}")


def config_dir() -> str:
    """Folder for logs, recipes and recovery files (per user)."""
    import sys
    from version import APP_ID
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(base, APP_ID)
    os.makedirs(path, exist_ok=True)
    return path


def install_excepthook():
    def show(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log.error("Unhandled exception\n%s", text)
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox
            if QApplication.instance() is None:
                return
            box = QMessageBox()
            box.setIcon(QMessageBox.Critical)
            box.setWindowTitle(f"{APP_NAME} – unexpected error")
            box.setText("Something went wrong. Your data on disk is safe, but unsaved changes in the "
                        "affected sheet may be lost.\n\nPlease report it with the details on " + WEBSITE + "/issues")
            box.setDetailedText(system_report() + "\n\n" + text)
            copy = box.addButton("Copy details", QMessageBox.ActionRole)
            box.addButton(QMessageBox.Ok)
            box.exec()
            if box.clickedButton() is copy:
                QApplication.clipboard().setText(system_report() + "\n\n" + text)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = show
    threading.excepthook = lambda a: show(a.exc_type, a.exc_value, a.exc_traceback)
