"""Gigarow launcher.  Usage:  python Gigarow.py [file.csv]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _early_settings():
    """Settings that must be applied before the program's modules are imported (threads, cache folder, decimal sign)."""
    try:
        from PySide6.QtCore import QLocale
        from version import settings
        st = settings()
        threads = int(st.value("threads", 0) or 0)
        cache = st.value("cache_dir", "") or ""
        os.environ.setdefault("GIGAROW_DECIMAL", st.value("decimal_sign", "") or QLocale.system().decimalPoint())
        short = QLocale.system().dateFormat(QLocale.ShortFormat)                # M/d/yyyy or dd/MM/yyyy
        os.environ.setdefault("GIGAROW_DATES", st.value("date_order", "") or
                              ("mdy" if -1 < short.find("M") < short.find("d") and not short.startswith("y") else "dmy"))
    except Exception:  # noqa: BLE001
        threads, cache = 0, ""
    # Default: every logical CPU core
    os.environ.setdefault("POLARS_MAX_THREADS", str(threads or os.cpu_count() or 4))
    if cache and os.path.isdir(cache):
        os.environ.setdefault("GR_CACHE_DIR", cache)


_early_settings()


def run():
    if "--run-recipe" in sys.argv:           # scheduled / scripted run, no window
        import batch
        sys.exit(batch.main(sys.argv[1:]))
    if "--selftest" in sys.argv:
        from app import main
        return main()
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qapp = QApplication(sys.argv)
    splash = None
    try:
        from splash import make_splash, message
        from version import APP_NAME, VERSION
        splash = make_splash(APP_NAME, VERSION, "Huge CSV files, Excel formulas, every CPU core.")
        splash.show()
        message(splash, "  Loading the calculation engine…")
        qapp.processEvents()
    except Exception:  # noqa: BLE001
        splash = None
    from app import main
    main(qapp, splash)


if __name__ == "__main__":
    run()
