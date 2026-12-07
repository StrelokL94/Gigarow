"""Start-up splash screen, shown before the heavy modules (Polars, the engine) are imported."""
from __future__ import annotations

import os

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QSplashScreen

HERE = os.path.dirname(os.path.abspath(__file__))


def make_splash(app_name: str, version: str, tagline: str) -> QSplashScreen:
    w, h = 520, 300
    pm = QPixmap(w * 2, h * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, w, h)
    g.setColorAt(0, QColor("#1b3f94"))
    g.setColorAt(1, QColor("#2f6fdc"))
    p.setBrush(g)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(0, 0, w, h, 14, 14)
    # faint grid motif
    p.setPen(QColor(255, 255, 255, 22))
    for x in range(0, w, 34):
        p.drawLine(x, 0, x, h)
    for y in range(0, h, 22):
        p.drawLine(0, y, w, y)
    icon = os.path.join(HERE, "assets", "icon.png")
    if os.path.exists(icon):
        p.drawPixmap(QRect(36, 42, 64, 64), QPixmap(icon))
    p.setPen(QColor("#ffffff"))
    f = QFont("Segoe UI", 28)
    f.setWeight(QFont.DemiBold)
    p.setFont(f)
    p.drawText(QRect(116, 40, w - 140, 50), Qt.AlignVCenter | Qt.AlignLeft, app_name)
    f2 = QFont("Segoe UI", 10)
    p.setFont(f2)
    p.setPen(QColor(255, 255, 255, 215))
    p.drawText(QRect(118, 88, w - 150, 40), Qt.AlignTop | Qt.AlignLeft | Qt.TextWordWrap, tagline)
    p.setPen(QColor(255, 255, 255, 170))
    p.drawText(QRect(36, h - 44, w - 72, 24), Qt.AlignVCenter | Qt.AlignRight, f"v{version}")
    p.end()
    s = QSplashScreen(pm)
    s.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    return s


def message(s: QSplashScreen, text: str):
    s.showMessage(text, Qt.AlignBottom | Qt.AlignLeft, QColor(255, 255, 255, 200))
