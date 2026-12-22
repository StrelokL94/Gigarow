"""Look and feel: colour tokens for the light and dark themes, the application stylesheet, tinted SVG icons
(Lucide, ISC licence), the ribbon and small reusable widgets."""
from __future__ import annotations

import os

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QSizePolicy, QSlider,
                               QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

HERE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(HERE, "assets", "icons")

LIGHT = dict(
    name="light", accent="#2457c5", accent_hover="#1d4aa8", accent_soft="#e3ebfb", on_accent="#ffffff",
    window="#f5f6f8", surface="#ffffff", ribbon="#fbfbfc", border="#dcdfe4", border_soft="#e8eaee",
    text="#1f2328", text_muted="#5f6670", icon="#3b4048",
    grid="#e3e6ea", header="#f3f4f6", header_text="#555c66", header_sel="#dbe5f7", header_sel_text="#1d3f8f",
    sel_fill="#2457c5", sel_alpha=30, formula_cell="#f1f6ff", edited_cell="#fff6c7", error_text="#c62828",
    empty_area="#f7f8fa", hover="#eceef1", pressed="#e2e5ea", tab_active="#ffffff",
    ref_colors=["#2457c5", "#c0392b", "#7b3fb8", "#1e8449", "#b9770e", "#0e7490"],
)
DARK = dict(
    name="dark", accent="#5b8def", accent_hover="#7aa3f3", accent_soft="#24324d", on_accent="#ffffff",
    window="#1d1f23", surface="#232529", ribbon="#26292e", border="#3a3e45", border_soft="#30333a",
    text="#e6e8eb", text_muted="#9aa1ab", icon="#d6d9de",
    grid="#33363c", header="#2a2d32", header_text="#a9b0ba", header_sel="#2f3f5f", header_sel_text="#cfe0ff",
    sel_fill="#5b8def", sel_alpha=45, formula_cell="#1f2a3d", edited_cell="#4a3f14", error_text="#ff7b72",
    empty_area="#1b1d20", hover="#30343a", pressed="#3a3f46", tab_active="#232529",
    ref_colors=["#7aa3f3", "#ff7b72", "#c39bff", "#5fd38d", "#f2c14e", "#4fd1e8"],
)
THEME = dict(LIGHT)


def set_theme(name: str):
    THEME.clear()
    THEME.update(DARK if name == "dark" else LIGHT)
    _ICONS.clear()


def color(key) -> QColor:
    return QColor(THEME[key])


# ------------------------------------------------------------------ icons
_ICONS: dict = {}


def icon(name: str, size: int = 20, tint: str | None = None) -> QIcon:
    """A Lucide icon drawn in the theme's icon colour (and a faded copy for the disabled state)."""
    key = (name, size, tint or THEME["icon"])
    if key in _ICONS:
        return _ICONS[key]
    path = os.path.join(ICON_DIR, name + ".svg")
    ic = QIcon()
    if os.path.exists(path):
        from PySide6.QtSvg import QSvgRenderer
        with open(path, encoding="utf-8") as f:
            svg = f.read()
        for mode, col in ((QIcon.Normal, tint or THEME["icon"]), (QIcon.Disabled, THEME["text_muted"] + "88"),
                          (QIcon.Active, tint or THEME["icon"])):
            data = svg.replace("currentColor", col[:7])
            r = QSvgRenderer(QByteArray(data.encode()))
            for scale in (1, 2):
                pm = QPixmap(size * scale, size * scale)
                pm.fill(Qt.transparent)
                p = QPainter(pm)
                if mode == QIcon.Disabled:
                    p.setOpacity(0.38)
                r.render(p, QRectF(0, 0, size * scale, size * scale))
                p.end()
                pm.setDevicePixelRatio(scale)
                ic.addPixmap(pm, mode)
    _ICONS[key] = ic
    return ic


# ------------------------------------------------------------------ palette + stylesheet
def apply(app: QApplication, theme: str):
    set_theme(theme)
    app.setStyle("Fusion")
    t = THEME
    p = QPalette()
    for role, key in ((QPalette.Window, "window"), (QPalette.WindowText, "text"), (QPalette.Base, "surface"),
                      (QPalette.AlternateBase, "header"), (QPalette.ToolTipBase, "surface"),
                      (QPalette.ToolTipText, "text"), (QPalette.Text, "text"), (QPalette.Button, "surface"),
                      (QPalette.ButtonText, "text"), (QPalette.Highlight, "accent"),
                      (QPalette.HighlightedText, "on_accent"), (QPalette.Link, "accent"),
                      (QPalette.PlaceholderText, "text_muted"), (QPalette.Mid, "border"), (QPalette.Midlight, "border_soft")):
        p.setColor(role, QColor(t[key]))
    p.setColor(QPalette.BrightText, QColor(t["error_text"]))
    for role in (QPalette.Text, QPalette.ButtonText, QPalette.WindowText):
        p.setColor(QPalette.Disabled, role, QColor(t["text_muted"]))
    app.setPalette(p)
    f = QFont("Segoe UI", 9) if os.name == "nt" else app.font()
    if os.name == "nt":
        f.setPointSizeF(9.0)
    app.setFont(f)
    app.setStyleSheet(stylesheet())


def _qss_icon(name: str, col: str) -> str:
    """Write a tinted copy of an icon for use in style sheets. Returns "url(...)", or "none" without one. The path is
    in quotes: with a space or a bracket in it (the name of the user) no part of the style sheet would be used."""
    import tempfile
    d = os.path.join(tempfile.gettempdir(), "gigarow-icons")
    out = os.path.join(d, f"{name}-{col.strip('#')}.svg")
    try:
        if not os.path.exists(out) or not os.path.getsize(out):
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(ICON_DIR, name + ".svg"), encoding="utf-8") as f:
                svg = f.read().replace("currentColor", col)
            with open(out, "w", encoding="utf-8") as f:
                f.write(svg)
    except OSError:
        return "none"
    return 'url("' + out.replace("\\", "/").replace('"', '\\"') + '")'


def stylesheet() -> str:
    t = THEME
    close = _qss_icon("x", t["text_muted"])
    close_h = _qss_icon("x", t["text"])
    down = _qss_icon("chevron-down", t["text_muted"])
    return f"""
QTabBar::close-button {{ image: {close}; subcontrol-position: right; margin: 2px; border-radius: 3px; }}
QTabBar::close-button:hover {{ image: {close_h}; background: {t['pressed']}; }}
QComboBox::down-arrow {{ image: {down}; width: 12px; height: 12px; }}
QToolButton::menu-button {{ border: none; width: 14px; }}
QToolButton::menu-arrow, QToolButton::menu-indicator {{ image: {down}; width: 10px; height: 10px; }}
QMainWindow, QDialog {{ background: {t['window']}; }}
QToolTip {{ background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']}; padding: 4px 6px; }}
QLabel#FormulaTip {{ background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
                     border-radius: 4px; }}
QMenu {{ background: {t['surface']}; border: 1px solid {t['border']}; padding: 4px; }}
QMenu::item {{ padding: 6px 28px 6px 26px; border-radius: 4px; }}
QMenu::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}
QMenu::separator {{ height: 1px; background: {t['border_soft']}; margin: 4px 8px; }}
QMenu::icon {{ padding-left: 8px; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QComboBox {{
    background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 4px; padding: 4px 6px;
    selection-background-color: {t['accent']}; selection-color: {t['on_accent']}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 1px solid {t['accent']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QPushButton {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 4px; padding: 5px 14px; }}
QPushButton:hover {{ background: {t['hover']}; }}
QPushButton:pressed {{ background: {t['pressed']}; }}
QPushButton:default {{ background: {t['accent']}; color: {t['on_accent']}; border: 1px solid {t['accent']}; }}
QPushButton:default:hover {{ background: {t['accent_hover']}; }}
QPushButton:disabled {{ color: {t['text_muted']}; }}
QListWidget, QTableWidget, QTreeWidget {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 4px; }}
QListWidget::item {{ padding: 4px 6px; }}
QListWidget::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}
QHeaderView::section {{ background: {t['header']}; color: {t['header_text']}; border: none;
    border-right: 1px solid {t['grid']}; border-bottom: 1px solid {t['grid']}; padding: 4px; }}
QScrollBar:vertical {{ background: {t['window']}; width: 14px; margin: 0; border-left: 1px solid {t['border_soft']}; }}
QScrollBar:horizontal {{ background: {t['window']}; height: 14px; margin: 0; border-top: 1px solid {t['border_soft']}; }}
QScrollBar::handle {{ background: {t['border']}; border-radius: 4px; min-height: 28px; min-width: 28px; margin: 3px; }}
QScrollBar::handle:hover {{ background: {t['text_muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QStatusBar {{ background: {t['ribbon']}; border-top: 1px solid {t['border']}; color: {t['text_muted']}; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {t['text_muted']}; padding: 0 6px; }}
QStatusBar QToolButton {{ border: none; padding: 2px 6px; border-radius: 3px; }}
QStatusBar QToolButton:hover {{ background: {t['hover']}; }}
QProgressDialog {{ background: {t['surface']}; }}

/* ribbon */
#Ribbon {{ background: {t['ribbon']}; border-bottom: 1px solid {t['border']}; }}
#RibbonTabs {{ background: {t['window']}; }}
#RibbonTabs QTabBar::tab {{ background: transparent; border: none; padding: 7px 14px 6px 14px; margin: 0 1px;
    color: {t['text_muted']}; }}
#RibbonTabs QTabBar::tab:selected {{ color: {t['accent']}; border-bottom: 2px solid {t['accent']}; font-weight: 600; }}
#RibbonTabs QTabBar::tab:hover:!selected {{ color: {t['text']}; }}
#FileButton {{ background: {t['accent']}; color: {t['on_accent']}; border: none; border-radius: 4px;
    padding: 4px 14px; margin: 4px 6px 4px 6px; font-weight: 600; }}
#FileButton:hover {{ background: {t['accent_hover']}; }}
#FileButton::menu-indicator {{ image: none; width: 0; }}
#QuickAccess QToolButton {{ border: none; border-radius: 4px; padding: 3px; }}
#QuickAccess QToolButton:hover {{ background: {t['hover']}; }}
#RibbonPage, #RibbonScroll {{ background: {t['ribbon']}; }}
#RibbonScroll QScrollBar:horizontal {{ height: 6px; border: none; }}
#RibbonGroup QToolButton {{ border: 1px solid transparent; border-radius: 4px; padding: 2px 4px; color: {t['text']}; }}
#RibbonGroup QToolButton:hover {{ background: {t['hover']}; border-color: {t['border_soft']}; }}
#RibbonGroup QToolButton:pressed, #RibbonGroup QToolButton:checked {{ background: {t['pressed']}; }}
#RibbonGroup QToolButton::menu-indicator {{ subcontrol-origin: padding; subcontrol-position: bottom center; }}
#RibbonGroupLabel {{ color: {t['text_muted']}; font-size: 8pt; }}
#RibbonSep {{ background: {t['border_soft']}; }}
#CollapseButton {{ border: none; border-radius: 4px; padding: 2px; }}
#CollapseButton:hover {{ background: {t['hover']}; }}

/* filter menu */
#FilterPopup {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 6px; }}
#FilterRow {{ border: none; border-radius: 4px; padding: 4px 6px; text-align: left; }}
#FilterRow:hover {{ background: {t['hover']}; }}
#FilterRow:disabled {{ color: {t['text_muted']}; }}
#FilterRow::menu-indicator {{ subcontrol-position: right center; right: 6px; }}
#FilterSep {{ color: {t['border_soft']}; background: {t['border_soft']}; max-height: 1px; border: none; }}
#FilterList {{ border: 1px solid {t['border']}; }}
#FilterList::item {{ padding: 2px 4px; }}
#FilterInfo {{ color: {t['text_muted']}; }}
#PreviewTable {{ gridline-color: {t['grid']}; }}
/* in-cell editor */
#CellEditor {{ border: none; border-radius: 0; padding: 0 2px; background: {t['surface']}; }}
/* formula bar */
#FormulaBarHost {{ background: {t['surface']}; border-bottom: 1px solid {t['border']}; }}
#NameBox {{ border: 1px solid {t['border']}; border-radius: 3px; font-weight: 600; padding: 3px 6px; }}
#FormulaBar {{ border: 1px solid {t['border']}; border-radius: 3px; padding: 3px 6px; }}
#FxButton {{ border: none; border-radius: 3px; padding: 3px; }}
#FxButton:hover {{ background: {t['hover']}; }}
#FxButton:disabled {{ background: transparent; }}

/* sheet tabs */
#SheetTabs::pane {{ border: none; }}
#SheetTabs QTabBar {{ background: {t['window']}; }}
#SheetTabs QTabBar::tab {{ background: transparent; color: {t['text_muted']}; padding: 5px 12px; margin: 0 1px 2px 0;
    border: 1px solid transparent; border-top: none; border-bottom-left-radius: 4px; border-bottom-right-radius: 4px; }}
#SheetTabs QTabBar::tab:selected {{ background: {t['tab_active']}; color: {t['accent']}; font-weight: 600;
    border: 1px solid {t['border']}; border-top: 2px solid {t['accent']}; }}
#SheetTabs QTabBar::tab:hover:!selected {{ background: {t['hover']}; color: {t['text']}; }}
#SheetTabs QTabBar::close-button {{ subcontrol-position: right; }}
#AddSheet {{ border: none; border-radius: 4px; padding: 3px; margin: 2px 4px; }}
#AddSheet:hover {{ background: {t['hover']}; }}

/* welcome */
#Welcome {{ background: {t['window']}; }}
#WelcomeCard {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; }}
#WelcomeTitle {{ font-size: 22pt; font-weight: 600; color: {t['text']}; }}
#WelcomeSub {{ color: {t['text_muted']}; font-size: 10pt; }}
#WelcomeAction {{ text-align: left; padding: 10px 14px; border: 1px solid {t['border_soft']}; border-radius: 6px;
    background: {t['surface']}; font-size: 10pt; }}
#WelcomeAction:hover {{ background: {t['accent_soft']}; border-color: {t['accent']}; }}
#RecentList {{ border: none; background: transparent; }}
#RecentList::item {{ padding: 7px 8px; border-radius: 4px; }}
#RecentList::item:hover {{ background: {t['hover']}; }}
#SectionTitle {{ color: {t['text_muted']}; font-weight: 600; letter-spacing: 1px; font-size: 8pt; }}
#FunctionSyntax {{ font-size: 10pt; padding-top: 4px; }}
#ZoomLabel {{ min-width: 38px; }}
QSlider::groove:horizontal {{ height: 3px; background: {t['border']}; border-radius: 1px; }}
QSlider::handle:horizontal {{ width: 10px; height: 10px; margin: -4px 0; border-radius: 5px; background: {t['text_muted']}; }}
QSlider::handle:horizontal:hover {{ background: {t['accent']}; }}
"""


# ------------------------------------------------------------------ ribbon
class RibbonGroup(QWidget):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("RibbonGroup")
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 2, 4, 2)
        v.setSpacing(0)
        self.body = QHBoxLayout()
        self.body.setSpacing(2)
        self.body.setContentsMargins(0, 0, 0, 0)
        v.addLayout(self.body, 1)
        self.label = QLabel(title)
        self.label.setObjectName("RibbonGroupLabel")
        self.label.setAlignment(Qt.AlignHCenter)
        v.addWidget(self.label)
        self._col = None
        self._col_count = 0

    def _proxy(self, action, text):
        """A button with its own label for a shared action (setDefaultAction would overwrite the label)."""
        if not text:
            return action
        p = QAction(action.icon(), text, self)
        p.setStatusTip(action.statusTip())
        p.triggered.connect(action.trigger)

        def sync():
            if not isValid(p):                    # the user's own tab with this button was removed
                action.changed.disconnect(sync)
                return
            p.setIcon(action.icon())
            p.setEnabled(action.isEnabled())
            p.setToolTip(action.toolTip())
            p.setCheckable(action.isCheckable())
            p.setChecked(action.isChecked())
        sync()
        action.changed.connect(sync)
        return p

    def large(self, action, menu: QMenu | None = None, text: str | None = None):
        b = QToolButton()
        action = self._proxy(action, text or _wrap(action.text()))
        b.setDefaultAction(action)
        b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        b.setIconSize(QSize(26, 26))
        b.setMinimumWidth(54)
        b.setMaximumWidth(120)
        if menu:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.InstantPopup)
        b.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Expanding)
        self._col = None
        self.body.addWidget(b)
        return b

    def small(self, action, menu: QMenu | None = None, text: str | None = None):
        if self._col is None or self._col_count >= 3:
            w = QWidget()
            self._col = QVBoxLayout(w)
            self._col.setContentsMargins(0, 0, 0, 0)
            self._col.setSpacing(0)
            self._col_count = 0
            self.body.addWidget(w)
        b = QToolButton()
        b.setDefaultAction(self._proxy(action, text))
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setIconSize(QSize(16, 16))
        b.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Fixed)
        if menu:
            b.setMenu(menu)
            b.setPopupMode(QToolButton.InstantPopup)
        self._col.addWidget(b)
        self._col_count += 1
        if self._col_count == 3:
            pass
        return b

    def widget(self, w):
        self._col = None
        self.body.addWidget(w)
        return w

    def end_column(self):
        if self._col is not None:
            while self._col_count < 3:
                self._col.addStretch(1)
                self._col_count = 3
        self._col = None


def _wrap(text: str) -> str:
    text = text.replace("&&", "&").replace("&", "").rstrip("…").rstrip(".")
    if len(text) <= 9 or " " not in text:
        return text
    words = text.split()
    best, bal = text, 99
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        if abs(len(a) - len(b)) < bal:
            best, bal = a + "\n" + b, abs(len(a) - len(b))
    return best


class Ribbon(QWidget):
    """Office-style ribbon: a File button, tabs and pages of grouped buttons. Double-click a tab to collapse."""
    collapsed_changed = Signal(bool)

    def __init__(self, file_menu: QMenu, quick_actions=()):
        super().__init__()
        self.setObjectName("Ribbon")
        self.setAttribute(Qt.WA_StyledBackground, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        top = QWidget()
        top.setObjectName("RibbonTabs")
        top.setAttribute(Qt.WA_StyledBackground, True)
        h = QHBoxLayout(top)
        h.setContentsMargins(0, 0, 6, 0)
        h.setSpacing(0)
        self.file_btn = QToolButton()
        self.file_btn.setObjectName("FileButton")
        self.file_btn.setText("File")
        self.file_btn.setMenu(file_menu)
        self.file_btn.setPopupMode(QToolButton.InstantPopup)
        h.addWidget(self.file_btn)
        self.bar = QTabBar()
        self.bar.setDrawBase(False)
        self.bar.setExpanding(False)
        self.bar.setUsesScrollButtons(False)
        self.bar.tabBarDoubleClicked.connect(lambda *_: self.set_collapsed(not self.collapsed))
        self.bar.tabBarClicked.connect(self._clicked)
        h.addWidget(self.bar)
        h.addStretch(1)
        qa = QWidget()
        qa.setObjectName("QuickAccess")
        self._ql = QHBoxLayout(qa)
        self._ql.setContentsMargins(0, 0, 0, 0)
        self._ql.setSpacing(1)
        self.set_quick_actions(quick_actions)
        h.addWidget(qa)
        self.collapse_btn = QToolButton()
        self.collapse_btn.setObjectName("CollapseButton")
        self.collapse_btn.setToolTip("Collapse the ribbon (double-click a tab)")
        self.collapse_btn.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        h.addWidget(self.collapse_btn)
        v.addWidget(top)
        self.pages = QStackedWidget()
        self.pages.setFixedHeight(102)
        v.addWidget(self.pages)
        self.bar.currentChanged.connect(self.pages.setCurrentIndex)
        self.collapsed = False
        self._update_collapse_icon()

    def set_quick_actions(self, actions):
        """The buttons of the Quick Access Toolbar (top right)."""
        while self._ql.count():
            it = self._ql.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for a in actions:
            b = QToolButton()
            b.setDefaultAction(a)
            b.setIconSize(QSize(16, 16))
            b.setAutoRaise(True)
            self._ql.addWidget(b)

    def remove_pages_from(self, first: int):
        """Remove the tabs from index `first` on (the user's own tabs are always the last ones)."""
        while self.bar.count() > first:
            i = self.bar.count() - 1
            w = self.pages.widget(i)
            self.bar.removeTab(i)
            self.pages.removeWidget(w)
            w.deleteLater()

    def set_tab_visible(self, i: int, visible: bool):
        self.bar.setTabVisible(i, visible)
        if not visible and self.bar.currentIndex() == i:
            for j in range(self.bar.count()):
                if self.bar.isTabVisible(j):
                    self.bar.setCurrentIndex(j)
                    break

    def _clicked(self, i):
        if self.collapsed and i == self.bar.currentIndex():
            self.set_collapsed(False)

    def set_collapsed(self, c: bool):
        self.collapsed = c
        self.pages.setVisible(not c)
        self._update_collapse_icon()
        self.collapsed_changed.emit(c)

    def _update_collapse_icon(self):
        self.collapse_btn.setIcon(icon("chevron-down" if self.collapsed else "chevron-left", 16))

    def add_page(self, title: str) -> "RibbonPage":
        from PySide6.QtWidgets import QScrollArea
        page = RibbonPage()
        sc = QScrollArea()
        sc.setWidget(page)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        sc.setObjectName("RibbonScroll")
        self.pages.addWidget(sc)
        self.bar.addTab(title)
        return page

    def refresh_icons(self, actions_icons):
        for a, name in actions_icons:
            a.setIcon(icon(name, 32))
        self._update_collapse_icon()


class RibbonPage(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("RibbonPage")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.h = QHBoxLayout(self)
        self.h.setContentsMargins(4, 4, 4, 2)
        self.h.setSpacing(2)
        self._groups = 0
        self.h.addStretch(1)

    def minimumSizeHint(self):
        return self.sizeHint()          # never squeeze the buttons: the ribbon scrolls instead

    def group(self, title: str) -> RibbonGroup:
        if self._groups:
            sep = QFrame()
            sep.setObjectName("RibbonSep")
            sep.setFixedWidth(1)
            sep.setAttribute(Qt.WA_StyledBackground, True)
            self.h.insertWidget(self.h.count() - 1, sep)
        g = RibbonGroup(title)
        self.h.insertWidget(self.h.count() - 1, g)
        self._groups += 1
        return g


class ZoomControl(QWidget):
    """Status-bar zoom: −  slider  +  and a percentage label (click it to reset to 100 %)."""
    changed = Signal(float)
    STEPS = [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0]

    def __init__(self):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 4, 0)
        h.setSpacing(2)
        self.minus = QToolButton()
        self.minus.setText("−")
        self.minus.setAutoRaise(True)
        self.plus = QToolButton()
        self.plus.setText("+")
        self.plus.setAutoRaise(True)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(50, 200)
        self.slider.setValue(100)
        self.slider.setFixedWidth(110)
        self.label = QToolButton()
        self.label.setObjectName("ZoomLabel")
        self.label.setAutoRaise(True)
        self.label.setText("100%")
        for w in (self.minus, self.slider, self.plus, self.label):
            h.addWidget(w)
        self.slider.valueChanged.connect(self._slid)
        self.minus.clicked.connect(lambda: self.step(-1))
        self.plus.clicked.connect(lambda: self.step(1))
        self.label.clicked.connect(lambda: self.set_zoom(1.0, emit=True))

    def _slid(self, v):
        self.label.setText(f"{v}%")
        self.changed.emit(v / 100)

    def step(self, d):
        z = self.slider.value() / 100
        if d > 0:
            nxt = next((s for s in self.STEPS if s > z + 0.001), self.STEPS[-1])
        else:
            nxt = next((s for s in reversed(self.STEPS) if s < z - 0.001), self.STEPS[0])
        self.set_zoom(nxt, emit=True)

    def set_zoom(self, z, emit=False):
        self.slider.blockSignals(not emit)
        self.slider.setValue(int(round(z * 100)))
        self.slider.blockSignals(False)
        self.label.setText(f"{int(round(z * 100))}%")
