import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

os.environ.setdefault("GR_NO_RECOVERY", "1")

# Tests never read or change the real user settings (filters on/off, theme, recent files…)
import tempfile  # noqa: E402

from PySide6.QtCore import QSettings  # noqa: E402

_SETTINGS = tempfile.mkdtemp(prefix="gigarow-test-settings-")
os.environ["GR_SETTINGS_FILE"] = os.path.join(_SETTINGS, "settings.ini")      # (on Windows they are in the registry)
QSettings.setDefaultFormat(QSettings.IniFormat)
for _fmt in (QSettings.IniFormat, QSettings.NativeFormat):
    QSettings.setPath(_fmt, QSettings.UserScope, _SETTINGS)
    QSettings.setPath(_fmt, QSettings.SystemScope, _SETTINGS)
os.environ["XDG_CONFIG_HOME"] = _SETTINGS          # Linux: QSettings' native files live here
os.environ.setdefault("GR_CACHE_DIR", tempfile.mkdtemp(prefix="gigarow-test-cache-"))      # nor the real cache folder
