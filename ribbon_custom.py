"""Customize the ribbon: choose the Quick Access Toolbar buttons, hide tabs, and build your own tabs and groups
from any command. The layout is kept in the settings (key "ribbon_custom") as JSON:
  {"qat": [command ids], "hidden": [built-in tab names], "tabs": [{"title": ..., "groups": [{"title": ..., "items": [ids]}]}]}
"""
from __future__ import annotations

import copy
import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from i18n import tr

KEY = "ribbon_custom"
DEFAULT_QAT = ["save", "undo", "redo"]
MAX_TABS = 8


def default() -> dict:
    return {"qat": list(DEFAULT_QAT), "hidden": [], "tabs": []}


def load(settings) -> dict:
    try:
        cfg = json.loads(settings.value(KEY, "") or "")
        if not isinstance(cfg, dict):
            raise ValueError
    except (ValueError, TypeError):
        return default()
    d = default()
    if isinstance(cfg.get("qat"), list):
        d["qat"] = [str(k) for k in cfg["qat"]]
    if isinstance(cfg.get("hidden"), list):
        d["hidden"] = [str(k) for k in cfg["hidden"]]
    for t in (cfg["tabs"] if isinstance(cfg.get("tabs"), list) else [])[:MAX_TABS]:
        if isinstance(t, dict) and isinstance(t.get("groups"), list):
            d["tabs"].append({"title": str(t.get("title") or "My tab"),
                              "groups": [{"title": str(g.get("title") or ""), "items": [str(i) for i in g.get("items") or []]}
                                         for g in t["groups"] if isinstance(g, dict)]})
    return d


def save(settings, cfg: dict):
    settings.setValue(KEY, json.dumps(cfg))


def command_label(main, key: str) -> str:
    a = main.actions.get(key)
    return (a.text().replace("&&", "&").replace("&", "") if a else key).rstrip("…").rstrip(".")


def apply(main, cfg: dict | None = None):
    """Put the saved layout on the ribbon (can be called again after every change)."""
    cfg = cfg or load(main.settings)
    r = main.ribbon
    acts = main.actions
    r.set_quick_actions([acts[k] for k in cfg["qat"] if k in acts])
    r.remove_pages_from(main._builtin_tabs)
    for t in cfg["tabs"]:
        page = r.add_page(t["title"])
        for g in t["groups"]:
            items = [acts[k] for k in g["items"] if k in acts]
            if not items:
                continue
            grp = page.group(g["title"])
            if len(items) <= 3:
                for a in items:
                    grp.large(a)
            else:
                for a in items:
                    grp.small(a)
                grp.end_column()
    for i in range(main._builtin_tabs):
        r.set_tab_visible(i, main._builtin_names[i] not in cfg["hidden"])
    if not r.bar.isTabVisible(r.bar.currentIndex()):
        for j in range(r.bar.count()):
            if r.bar.isTabVisible(j):
                r.bar.setCurrentIndex(j)
                break


class CustomizeDialog(QDialog):
    ROLE = Qt.UserRole

    def __init__(self, main):
        super().__init__(main)
        self.main = main
        self.setWindowTitle(tr("Customize the ribbon"))
        self.resize(900, 560)
        self.cfg = copy.deepcopy(load(main.settings))
        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr("Pick commands on the left and add them to the Quick Access Toolbar or to your own tabs on the right.")))
        row = QHBoxLayout()
        v.addLayout(row, 1)
        # left: all commands
        left = QVBoxLayout()
        row.addLayout(left, 2)
        left.addWidget(QLabel(tr("Commands")))
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Find…"))
        self.search.textChanged.connect(self._fill_commands)
        left.addWidget(self.search)
        self.cmds = QListWidget()
        self.cmds.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.cmds.itemDoubleClicked.connect(lambda *_: self.add())
        left.addWidget(self.cmds, 1)
        # middle buttons
        mid = QVBoxLayout()
        row.addLayout(mid)
        mid.addStretch(1)
        for text, fn in (("Add →", self.add), ("← Remove", self.remove), ("▲ Up", lambda: self.move(-1)),
                         ("▼ Down", lambda: self.move(1))):
            b = QPushButton(tr(text))
            b.clicked.connect(fn)
            mid.addWidget(b)
        mid.addStretch(1)
        # right: tree
        right = QVBoxLayout()
        row.addLayout(right, 3)
        right.addWidget(QLabel(tr("Your ribbon")))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        right.addWidget(self.tree, 1)
        r2 = QHBoxLayout()
        right.addLayout(r2)
        for text, fn in (("New tab", self.new_tab), ("New group", self.new_group), ("Rename", self.rename),
                         ("Reset all", self.reset)):
            b = QPushButton(tr(text))
            b.clicked.connect(fn)
            r2.addWidget(b)
        # built-in tabs
        v.addWidget(QLabel(tr("Show these tabs:")))
        tabs = QHBoxLayout()
        v.addLayout(tabs)
        self.tab_boxes = []
        for name in main._builtin_names:
            cb = QCheckBox(tr(name))
            cb.setChecked(name not in self.cfg["hidden"])
            tabs.addWidget(cb)
            self.tab_boxes.append(cb)
        tabs.addStretch(1)
        bb = QHBoxLayout()
        bb.addStretch(1)
        ok, cancel = QPushButton(tr("OK")), QPushButton(tr("Cancel"))
        ok.setDefault(True)
        bb.addWidget(ok)
        bb.addWidget(cancel)
        v.addLayout(bb)
        ok.clicked.connect(self._ok)
        cancel.clicked.connect(self.reject)
        self._fill_commands()
        self._fill_tree()

    # ---- left list
    def _fill_commands(self):
        q = self.search.text().strip().lower()
        self.cmds.clear()
        items = sorted(((command_label(self.main, k), k) for k in self.main.actions), key=lambda x: x[0].lower())
        for label, k in items:
            if label and (not q or q in label.lower()):
                it = QListWidgetItem(label)
                ic = self.main.actions[k].icon()
                if not ic.isNull():
                    it.setIcon(ic)
                it.setData(self.ROLE, k)
                self.cmds.addItem(it)

    # ---- right tree
    def _fill_tree(self, select=()):
        """select: the place to be marked afterwards, as positions in the tree: (2, 0, 5)."""
        self.tree.clear()
        qat = QTreeWidgetItem([tr("Quick Access Toolbar")])
        qat.setData(0, self.ROLE, ("qat",))
        for k in self.cfg["qat"]:
            c = QTreeWidgetItem([command_label(self.main, k)])
            c.setData(0, self.ROLE, ("cmd", k))
            qat.addChild(c)
        self.tree.addTopLevelItem(qat)
        for ti, t in enumerate(self.cfg["tabs"]):
            tn = QTreeWidgetItem([t["title"]])
            tn.setData(0, self.ROLE, ("tab", ti))
            self.tree.addTopLevelItem(tn)
            for gi, g in enumerate(t["groups"]):
                gn = QTreeWidgetItem([g["title"] or tr("(group)")])
                gn.setData(0, self.ROLE, ("group", ti, gi))
                tn.addChild(gn)
                for k in g["items"]:
                    c = QTreeWidgetItem([command_label(self.main, k)])
                    c.setData(0, self.ROLE, ("cmd", k))
                    gn.addChild(c)
        self.tree.expandAll()
        it = self.tree.invisibleRootItem()
        for i in select:
            if not it.childCount():
                break
            it = it.child(max(0, min(i, it.childCount() - 1)))
        if select:
            self.tree.setCurrentItem(it)

    @staticmethod
    def _place(it):
        """Where an item is in the tree, for _fill_tree()."""
        out = []
        while it is not None:
            p = it.parent()
            out.insert(0, p.indexOfChild(it) if p else it.treeWidget().indexOfTopLevelItem(it))
            it = p
        return out

    def _cur(self):
        it = self.tree.currentItem()
        return (it, it.data(0, self.ROLE)) if it else (None, None)

    def _list_of(self, it, d):
        """(list, index) that holds a command item"""
        parent = it.parent()
        pd = parent.data(0, self.ROLE)
        lst = self.cfg["qat"] if pd[0] == "qat" else self.cfg["tabs"][pd[1]]["groups"][pd[2]]["items"]
        return lst, parent.indexOfChild(it)

    def add(self):
        keys = [i.data(self.ROLE) for i in self.cmds.selectedItems()]
        if not keys:
            return
        it, d = self._cur()
        if d is None:
            d = ("qat",)
        if d[0] == "cmd":
            it = it.parent()
            d = it.data(0, self.ROLE)
        if d[0] == "qat":
            for k in keys:
                if k not in self.cfg["qat"]:
                    self.cfg["qat"].append(k)
        elif d[0] == "group":
            self.cfg["tabs"][d[1]]["groups"][d[2]]["items"] += keys
        elif d[0] == "tab":
            t = self.cfg["tabs"][d[1]]
            if not t["groups"]:
                t["groups"].append({"title": tr("Group"), "items": []})
            t["groups"][-1]["items"] += keys
        self._fill_tree(self._place(it) if it else [0])     # the next command goes to the same place

    def remove(self):
        it, d = self._cur()
        if d is None or d[0] == "qat":
            return
        if d[0] == "cmd":
            lst, i = self._list_of(it, d)
            del lst[i]
        elif d[0] == "group":
            del self.cfg["tabs"][d[1]]["groups"][d[2]]
        elif d[0] == "tab":
            del self.cfg["tabs"][d[1]]
        self._fill_tree(self._place(it))

    def move(self, delta):
        it, d = self._cur()
        if d is None:
            return
        if d[0] == "cmd":
            lst, i = self._list_of(it, d)
        elif d[0] == "group":
            lst, i = self.cfg["tabs"][d[1]]["groups"], d[2]
        elif d[0] == "tab":
            lst, i = self.cfg["tabs"], d[1]
        else:
            return
        j = i + delta
        if 0 <= j < len(lst):
            lst[i], lst[j] = lst[j], lst[i]
            self._fill_tree([*self._place(it)[:-1], self._place(it)[-1] + delta])

    def new_tab(self):
        if len(self.cfg["tabs"]) >= MAX_TABS:
            return
        name, ok = QInputDialog.getText(self, tr("New tab"), tr("Tab name:"), text=tr("My tab"))
        if ok and name.strip():
            self.cfg["tabs"].append({"title": name.strip(), "groups": [{"title": tr("Group"), "items": []}]})
            self._fill_tree([len(self.cfg["tabs"]), 0])

    def new_group(self):
        it, d = self._cur()
        if d is not None and d[0] == "cmd":
            d = it.parent().data(0, self.ROLE)
        if d is None or d[0] == "qat":                # (no groups in the Quick Access Toolbar)
            return
        ti = d[1]
        name, ok = QInputDialog.getText(self, tr("New group"), tr("Group name:"), text=tr("Group"))
        if ok and name.strip():
            self.cfg["tabs"][ti]["groups"].append({"title": name.strip(), "items": []})
            self._fill_tree([ti + 1, len(self.cfg["tabs"][ti]["groups"]) - 1])

    def rename(self):
        it, d = self._cur()
        if d is None or d[0] not in ("tab", "group"):
            return
        cur = self.cfg["tabs"][d[1]]["title"] if d[0] == "tab" else self.cfg["tabs"][d[1]]["groups"][d[2]]["title"]
        name, ok = QInputDialog.getText(self, tr("Rename"), tr("Name:"), text=cur)
        if ok and name.strip():
            if d[0] == "tab":
                self.cfg["tabs"][d[1]]["title"] = name.strip()
            else:
                self.cfg["tabs"][d[1]]["groups"][d[2]]["title"] = name.strip()
            self._fill_tree(self._place(it))

    def reset(self):
        self.cfg = default()
        for cb in self.tab_boxes:
            cb.setChecked(True)
        self._fill_tree()

    def _ok(self):
        names = self.main._builtin_names
        self.cfg["hidden"] = [names[i] for i, cb in enumerate(self.tab_boxes) if not cb.isChecked()]
        if len(self.cfg["hidden"]) >= len(names) and not self.cfg["tabs"]:
            self.cfg["hidden"] = self.cfg["hidden"][1:]          # always keep one tab
        self.accept()
