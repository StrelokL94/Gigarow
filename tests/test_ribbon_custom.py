import json
import ribbon_custom as RC
import pytest
from test_gui import win, qapp  # noqa


@pytest.fixture(autouse=True)
def _clean(win):
    yield
    win.settings.remove(RC.KEY)


def test_default_and_custom_layout(win, qapp):
    r = win.ribbon
    assert win._builtin_tabs == 6 and r.bar.count() == 6
    cfg = RC.default()
    cfg["qat"] = ["save", "find", "nonexistent", "flash_fill"]
    cfg["hidden"] = ["Help"]
    cfg["tabs"] = [{"title": "Mine", "groups": [{"title": "A", "items": ["fmt_bold", "fmt_italic", "bogus"]},
                                                {"title": "B", "items": ["find", "replace", "goto", "undo", "redo"]},
                                                {"title": "empty", "items": []}]}]
    RC.save(win.settings, cfg)
    RC.apply(win)
    assert r.bar.count() == 7 and r.bar.tabText(6) == "Mine"
    assert not r.bar.isTabVisible(5) and r.bar.isTabVisible(0)
    assert r._ql.count() == 3                      # the unknown command is skipped
    RC.apply(win)                                  # applying twice does not duplicate tabs
    assert r.bar.count() == 7
    # a damaged setting falls back to the default layout
    win.settings.setValue(RC.KEY, "{not json")
    assert RC.load(win.settings) == RC.default()
    win.settings.setValue(RC.KEY, json.dumps([1, 2]))
    assert RC.load(win.settings) == RC.default()
    RC.apply(win, RC.default())
    assert r.bar.count() == 6 and all(r.bar.isTabVisible(i) for i in range(6))
    win.settings.remove(RC.KEY)


def test_dialog_edit(win, qapp):
    win.settings.remove(RC.KEY)
    d = RC.CustomizeDialog(win)
    d.cfg["tabs"].append({"title": "T", "groups": [{"title": "G", "items": []}]})
    d._fill_tree()
    tab = d.tree.topLevelItem(1)
    d.tree.setCurrentItem(tab.child(0))
    for i in range(d.cmds.count()):
        if d.cmds.item(i).data(d.ROLE) == "find":
            d.cmds.item(i).setSelected(True)
    d.add()
    assert d.cfg["tabs"][0]["groups"][0]["items"] == ["find"]
    d.tree.setCurrentItem(d.tree.topLevelItem(1).child(0).child(0))
    d.remove()
    assert d.cfg["tabs"][0]["groups"][0]["items"] == []
    d.tree.setCurrentItem(d.tree.topLevelItem(0))
    d.cmds.item(0).setSelected(True)
    d.add()
    assert len(d.cfg["qat"]) == 5
    d.reset()
    assert d.cfg == RC.default()
