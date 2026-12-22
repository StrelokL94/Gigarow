"""Program identity. Change the name, URLs and version here only."""
APP_NAME = "Gigarow"
APP_ID = "Gigarow"            # folder name for settings/logs; keep stable after release
VERSION = "1.7.0"
PUBLISHER = "Gigarow contributors"
WEBSITE = "https://github.com/StrelokL94/Gigarow"          # set to the GitHub page of the project
# JSON like {"version": "1.0.1", "url": "https://…/releases", "notes": "..."}; "" disables the check
UPDATE_URL = ""


def settings():
    """The settings of the program. GR_SETTINGS_FILE keeps them in a file of its own instead (the tests use that: on
    Windows the normal place is the registry)."""
    import os
    from PySide6.QtCore import QSettings
    own = os.environ.get("GR_SETTINGS_FILE")
    return QSettings(own, QSettings.IniFormat) if own else QSettings(APP_ID, APP_ID)


def major(v: str = VERSION) -> int:
    return int(v.split(".")[0])


def newer(a: str, b: str) -> bool:
    """True if version a is newer than b."""
    def parts(v):
        return tuple(int(x) for x in v.split(".")[:3] if x.isdigit())
    return parts(a) > parts(b)
