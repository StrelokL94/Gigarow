# PyInstaller spec – build with:  pyinstaller packaging/Gigarow.spec --noconfirm
# One-folder build on purpose: the Qt DLLs stay separate and replaceable (LGPL requirement).
import os
ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
from PyInstaller.utils.hooks import collect_all

datas = [(os.path.join(ROOT, f), ".") for f in ("THIRD_PARTY_NOTICES.txt", "LICENSE")]
datas += [(os.path.join(ROOT, "licenses"), "licenses"), (os.path.join(ROOT, "assets"), "assets")]
binaries, hidden = [], ["PySide6.QtCharts", "PySide6.QtSvg", "PySide6.QtPrintSupport", "xlsxwriter", "fastexcel", "pyodbc", "sqlite3"]
hidden += ["pg8000.dbapi", "pymysql.cursors", "pytds"]       # built-in database connectors (no drivers)
for pkg in ("polars", "fastexcel", "tzdata", "pg8000", "pymysql", "pytds", "scramp", "asn1crypto"):
    d, b, h = collect_all(pkg)
    datas += d; binaries += b; hidden += h

a = Analysis([os.path.join(ROOT, "Gigarow.py")], pathex=[ROOT], binaries=binaries, datas=datas,
             hiddenimports=hidden,
             excludes=["tkinter", "matplotlib", "pandas", "numpy", "pyarrow", "pydantic", "pydantic_core", "yaml", "IPython", "jinja2", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
                       "PySide6.Qt3DCore", "PySide6.QtQuick3D", "PySide6.QtMultimedia", "PySide6.QtPdf",
                       "PySide6.QtQuick", "PySide6.QtQml", "PySide6.QtNetwork"],
             noarchive=False)
# developer tools are not part of the program
a.datas = [d for d in a.datas if not d[0].startswith("tools")]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Gigarow", console=False,
          icon=os.path.join(ROOT, "assets", "icon.ico"), version=os.path.join(SPECPATH, "version_info.txt"),
          upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Gigarow", upx=False)
