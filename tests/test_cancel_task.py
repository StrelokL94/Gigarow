import time

from PySide6.QtWidgets import QProgressDialog

from test_gui import qapp, win  # noqa: F401


def test_cancelling_a_task_frees_the_window_and_drops_the_result(win, qapp):
    got = []
    win.run_task("slow", lambda: (time.sleep(0.8), "late")[1], got.append, cancellable=True)
    for _ in range(20):
        qapp.processEvents()
        time.sleep(0.02)
    dlg = win.findChildren(QProgressDialog)[-1]
    dlg.canceled.emit()
    assert not win._busy, "the window is usable again at once"
    for _ in range(80):
        qapp.processEvents()
        time.sleep(0.02)
    assert got == [], "the result of a cancelled task is not used"
    win.run_task("quick", lambda: 5, got.append)
    for _ in range(40):
        qapp.processEvents()
        time.sleep(0.02)
    assert got == [5]


def test_task_dialog_shows_how_much_has_been_written(win, qapp, tmp_path):
    f = tmp_path / "out.tmp-gigarow"

    def slow_write():
        with open(f, "wb") as fh:
            fh.write(b"x" * 5_000_000)
            fh.flush()
            time.sleep(1.5)
        return 1

    win.run_task("Saving…", slow_write, None, watch=[str(f)])
    seen = ""
    for _ in range(90):
        qapp.processEvents()
        time.sleep(0.02)
        dlgs = win.findChildren(QProgressDialog)
        if dlgs and "MB written" in dlgs[-1].labelText():
            seen = dlgs[-1].labelText()
            break
    assert "MB written" in seen, seen
    for _ in range(100):
        qapp.processEvents()
        time.sleep(0.03)
